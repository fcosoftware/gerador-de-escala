"""Usuários, sessões, recuperação de senha e registro de eventos (PostgreSQL ou SQLite)."""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from .db import Banco
from .seguranca import (HASH_FALSO, formata_documento, hash_senha, hash_token, normaliza_documento, normaliza_email,
                        novo_token, problemas_senha, verifica_senha)

PAPEIS = {'admin': 'Administrador', 'editor': 'Edição', 'consulta': 'Consulta'}
MAX_FALHAS = 5                 # senhas erradas seguidas antes de bloquear a conta
BLOQUEIO = 15 * 60             # tempo de bloqueio da conta (s)
SESSAO_INATIVA = 2 * 3600      # sessão expira após 2 h sem uso
SESSAO_MAX = 12 * 3600         # e no máximo 12 h após o login
RECUPERACAO = 30 * 60          # validade do link de redefinição de senha
CONVITE = 24 * 3600            # validade do link para o novo usuário criar a senha

ERRO_LOGIN = 'CPF/CNPJ ou senha inválidos.'

# Usuário de teste: o administrador limita os dias (contados a partir do 1º acesso), os acessos (logins)
# e as escalas (planilhas) que a pessoa pode baixar. Campo vazio = sem limite.
LIMITES = (('dias', 'Dias de teste', 365), ('max_acessos', 'Acessos', 1000), ('max_downloads', 'Escalas baixadas', 1000))


def _colunas_teste(dialect: str) -> tuple[tuple[str, str], ...]:
    real = 'DOUBLE PRECISION' if dialect == 'postgres' else 'REAL'
    return (
        ('teste', 'INTEGER NOT NULL DEFAULT 0'), ('dias', 'INTEGER'), ('max_acessos', 'INTEGER'),
        ('max_downloads', 'INTEGER'), ('acessos', 'INTEGER NOT NULL DEFAULT 0'),
        ('downloads', 'INTEGER NOT NULL DEFAULT 0'), ('primeiro_acesso_em', real),
    )


class ErroCadastro(ValueError):
    def __init__(self, msgs):
        self.msgs = [msgs] if isinstance(msgs, str) else list(msgs)
        super().__init__('; '.join(self.msgs))


class ErroLogin(ValueError):
    pass


def limites_teste(dias=None, max_acessos=None, max_downloads=None) -> dict:
    """Valida os limites digitados (texto do formulário). Vazio = sem limite; pelo menos um é obrigatório."""
    campos = {'dias': dias, 'max_acessos': max_acessos, 'max_downloads': max_downloads}
    erros, r = [], {}
    for chave, rotulo, maximo in LIMITES:
        v = str(campos[chave] if campos[chave] is not None else '').strip()
        if not v:
            r[chave] = None
        elif v.isascii() and v.isdigit() and 1 <= int(v) <= maximo:
            r[chave] = int(v)
        else:
            erros.append(f'{rotulo}: informe um número de 1 a {maximo} (ou deixe vazio para não limitar).')
    if not erros and all(x is None for x in r.values()):
        erros.append('Usuário de teste: informe pelo menos um limite (dias, acessos ou escalas baixadas).')
    if erros:
        raise ErroCadastro(erros)
    return r


class Usuarios:
    def __init__(self, destino: str | Path):
        self._db = Banco(destino)
        self._lock = self._db.lock
        real = 'DOUBLE PRECISION' if self._db.postgres else 'REAL'
        pk = 'SERIAL PRIMARY KEY' if self._db.postgres else 'INTEGER PRIMARY KEY AUTOINCREMENT'
        self._db.executa_varios([
            f'''CREATE TABLE IF NOT EXISTS usuarios (
                id {pk}, nome TEXT NOT NULL, documento TEXT NOT NULL UNIQUE,
                tipo TEXT NOT NULL, email TEXT NOT NULL, senha TEXT NOT NULL, papel TEXT NOT NULL,
                ativo INTEGER NOT NULL DEFAULT 1, falhas INTEGER NOT NULL DEFAULT 0,
                bloqueado_ate {real} NOT NULL DEFAULT 0,
                criado_em {real} NOT NULL, senha_em {real} NOT NULL)''',
            f'''CREATE TABLE IF NOT EXISTS sessoes (
                token_hash TEXT PRIMARY KEY,
                usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
                csrf TEXT NOT NULL, criada_em {real} NOT NULL, ultimo_uso {real} NOT NULL, ip TEXT)''',
            f'''CREATE TABLE IF NOT EXISTS recuperacoes (
                token_hash TEXT PRIMARY KEY,
                usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
                expira_em {real} NOT NULL, usado INTEGER NOT NULL DEFAULT 0)''',
            '''CREATE TABLE IF NOT EXISTS configuracoes (chave TEXT PRIMARY KEY, valor TEXT NOT NULL)''',
            f'''CREATE TABLE IF NOT EXISTS eventos (
                id {pk}, quando {real} NOT NULL, usuario_id INTEGER, tipo TEXT NOT NULL,
                detalhe TEXT, ip TEXT)''',
        ])
        # bancos criados antes do usuário de teste ganham as colunas novas
        existentes = self._colunas_tabela('usuarios')
        for nome, ddl in _colunas_teste(self._db.dialect):
            if nome not in existentes:
                with self._lock:
                    self._db.execute(f'ALTER TABLE usuarios ADD COLUMN {nome} {ddl}')
                    self._db.commit()
        self.limpa_expirados()

    def _colunas_tabela(self, tabela: str) -> set[str]:
        with self._lock:
            if self._db.postgres:
                rows = self._db.execute(
                    'SELECT column_name AS name FROM information_schema.columns '
                    'WHERE table_schema = current_schema() AND table_name = ?',
                    (tabela,)).fetchall()
            else:
                rows = self._db.execute(f'PRAGMA table_info({tabela})').fetchall()
        return {r['name'] for r in rows}

    # ---------- utilitários ----------
    def _exec(self, sql, args=()):
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def _um(self, sql, args=()):
        with self._lock:
            r = self._db.execute(sql, args).fetchone()
        return self._db.as_dict(r)

    def registrar(self, tipo: str, usuario_id=None, detalhe: str = '', ip: str = '') -> None:
        self._exec('INSERT INTO eventos (quando, usuario_id, tipo, detalhe, ip) VALUES (?, ?, ?, ?, ?)',
                   (time.time(), usuario_id, tipo, detalhe, ip))

    def eventos(self, limite: int = 30) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                'SELECT e.*, u.nome FROM eventos e LEFT JOIN usuarios u ON u.id = e.usuario_id '
                'ORDER BY e.id DESC LIMIT ?', (limite,)).fetchall()
        return [dict(r) for r in rows]

    def limpa_expirados(self) -> None:
        agora = time.time()
        self._exec('DELETE FROM sessoes WHERE ultimo_uso < ? OR criada_em < ?',
                   (agora - SESSAO_INATIVA, agora - SESSAO_MAX))
        self._exec('DELETE FROM recuperacoes WHERE expira_em < ? OR usado = 1', (agora,))

    @staticmethod
    def publico(u: dict | None) -> dict | None:
        """Dados do usuário sem o hash da senha."""
        if not u:
            return None
        r = {k: v for k, v in u.items() if k != 'senha'}
        r['sem_senha'] = u['senha'] == '!'
        r['documento_fmt'] = formata_documento(u['documento'])
        r['papel_txt'] = PAPEIS.get(u['papel'], u['papel'])
        r['teste'] = bool(u.get('teste'))
        if r['teste']:
            agora, exp = time.time(), Usuarios._expira_em(u)
            r['expira_em'] = exp
            r['expira_fmt'] = datetime.fromtimestamp(exp).strftime('%d/%m/%Y %H:%M') if exp else ''
            r['acessos_restantes'] = None if u['max_acessos'] is None else max(0, u['max_acessos'] - u['acessos'])
            r['downloads_restantes'] = (None if u['max_downloads'] is None
                                        else max(0, u['max_downloads'] - u['downloads']))
            if exp and exp <= agora:
                r['teste_situacao'] = ('Período encerrado', 'off')
            elif r['acessos_restantes'] == 0:
                r['teste_situacao'] = ('Acessos esgotados', 'off')
            elif r['downloads_restantes'] == 0:
                r['teste_situacao'] = ('Escalas esgotadas', 'warn')
            elif not u['acessos']:
                r['teste_situacao'] = ('Aguardando 1º acesso', 'warn')
            else:
                r['teste_situacao'] = ('Em teste', 'on')
        return r

    @staticmethod
    def _expira_em(u: dict) -> float | None:
        """Quando o teste por dias acaba (conta a partir do 1º acesso); None se não há limite de dias ou ainda não começou."""
        if u.get('teste') and u.get('dias') and u.get('primeiro_acesso_em'):
            return u['primeiro_acesso_em'] + u['dias'] * 86400
        return None

    # ---------- cadastro ----------
    def existe_algum(self) -> bool:
        return self._um('SELECT 1 AS x FROM usuarios LIMIT 1') is not None

    def obter(self, uid: int) -> dict | None:
        return self.publico(self._um('SELECT * FROM usuarios WHERE id = ?', (uid,)))

    def listar(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute('SELECT * FROM usuarios ORDER BY LOWER(nome)').fetchall()
        return [self.publico(dict(r)) for r in rows]

    def criar(self, nome: str, documento: str, email: str, senha: str | None, papel: str,
              primeiro: bool = False, teste: dict | None = None, email_unico: bool = False) -> dict:
        """Cria o usuário. Sem senha (convite), a conta fica sem senha utilizável até o link ser usado.
        `teste` = {'dias', 'max_acessos', 'max_downloads'} (texto do formulário) cria um usuário de teste."""
        erros = []
        lim = None
        if teste is not None:
            if papel == 'admin':
                erros.append('Usuário de teste não pode ser administrador.')
            try:
                lim = limites_teste(**teste)
            except ErroCadastro as e:
                erros += e.msgs
        nome = ' '.join(str(nome or '').split())
        if not 2 <= len(nome) <= 120:
            erros.append('Informe o nome (de 2 a 120 caracteres).')
        try:
            tipo, doc = normaliza_documento(documento)
        except ValueError as e:
            erros.append(str(e))
            tipo, doc = '', ''
        try:
            email = normaliza_email(email)
        except ValueError as e:
            erros.append(str(e))
        if papel not in PAPEIS:
            erros.append('Papel inválido.')
        if senha is not None:
            erros += problemas_senha(senha, doc, email)
        if erros:
            raise ErroCadastro(erros)
        guardada = hash_senha(senha) if senha is not None else '!'  # '!' nunca confere com nenhuma senha
        agora = time.time()
        with self._lock:
            if primeiro and self._db.execute('SELECT 1 AS x FROM usuarios LIMIT 1').fetchone():
                raise ErroCadastro('O primeiro acesso já foi configurado.')
            if self._db.execute('SELECT 1 AS x FROM usuarios WHERE documento = ?', (doc,)).fetchone():
                raise ErroCadastro(f'Já existe um cadastro com este {tipo}.' if email_unico
                                   else f'Já existe um usuário com este {tipo}.')
            if email_unico and self._db.execute(
                    'SELECT 1 AS x FROM usuarios WHERE lower(email) = ?', (email,)).fetchone():
                raise ErroCadastro('Já existe um cadastro com este e-mail.')
            cur = self._db.execute(
                'INSERT INTO usuarios (nome, documento, tipo, email, senha, papel, criado_em, senha_em, '
                'teste, dias, max_acessos, max_downloads) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) '
                'RETURNING id',
                (nome, doc, tipo, email, guardada, papel, agora, agora, int(lim is not None),
                 *(lim[k] if lim else None for k in ('dias', 'max_acessos', 'max_downloads'))))
            uid = dict(cur.fetchone())['id']
            self._db.commit()
        return self.obter(uid)

    def _admins_ativos(self) -> int:
        return self._um("SELECT COUNT(*) AS n FROM usuarios WHERE papel = 'admin' AND ativo = 1")['n']

    def atualizar(self, uid: int, *, nome: str, email: str, papel: str, ativo: bool, por: int) -> dict:
        u = self._um('SELECT * FROM usuarios WHERE id = ?', (uid,))
        if not u:
            raise ErroCadastro('Usuário não encontrado.')
        erros = []
        nome = ' '.join(str(nome or '').split())
        if not 2 <= len(nome) <= 120:
            erros.append('Informe o nome (de 2 a 120 caracteres).')
        try:
            email = normaliza_email(email)
        except ValueError as e:
            erros.append(str(e))
        if papel not in PAPEIS:
            erros.append('Papel inválido.')
        if u['teste'] and papel == 'admin':
            erros.append('Usuário de teste não pode ser administrador.')
        if uid == por and (not ativo or papel != 'admin'):
            erros.append('Você não pode desativar nem tirar o papel de administrador da sua própria conta.')
        if u['papel'] == 'admin' and u['ativo'] and (papel != 'admin' or not ativo) and self._admins_ativos() <= 1:
            erros.append('É preciso manter pelo menos um administrador ativo.')
        if erros:
            raise ErroCadastro(erros)
        self._exec('UPDATE usuarios SET nome = ?, email = ?, papel = ?, ativo = ? WHERE id = ?',
                   (nome, email, papel, int(ativo), uid))
        if not ativo or papel != u['papel']:
            self.encerra_sessoes(uid)  # mudou o acesso: a pessoa entra de novo
        return self.obter(uid)

    def remover(self, uid: int, *, por: int) -> dict:
        """Apaga o usuário de vez (sessões e links caem com ON DELETE CASCADE). Não remove o último admin."""
        u = self._um('SELECT * FROM usuarios WHERE id = ?', (uid,))
        if not u:
            raise ErroCadastro('Usuário não encontrado.')
        if uid == por:
            raise ErroCadastro('Você não pode remover a sua própria conta.')
        if u['papel'] == 'admin' and u['ativo'] and self._admins_ativos() <= 1:
            raise ErroCadastro('É preciso manter pelo menos um administrador ativo.')
        publico = self.publico(u)
        self.encerra_sessoes(uid)
        self._exec('DELETE FROM recuperacoes WHERE usuario_id = ?', (uid,))
        self._exec('DELETE FROM usuarios WHERE id = ?', (uid,))
        return publico

    # ---------- cadastro de teste aberto na tela de login ----------
    def teste_publico(self) -> dict:
        """Configuração do botão "Testar" do login: {ativo, dias, max_acessos, max_downloads, papel}."""
        r = self._um("SELECT valor FROM configuracoes WHERE chave = 'teste_publico'")
        cfg = json.loads(r['valor']) if r else {}
        return {'ativo': bool(cfg.get('ativo')), 'dias': cfg.get('dias'), 'max_acessos': cfg.get('max_acessos'),
                'max_downloads': cfg.get('max_downloads'), 'papel': cfg.get('papel') if cfg.get('papel') in
                ('editor', 'consulta') else 'editor'}

    def definir_teste_publico(self, ativo: bool, dias, max_acessos, max_downloads, papel: str) -> dict:
        """Guarda os limites que todo cadastro de teste da tela de login recebe. Ligado, exige pelo menos um limite."""
        erros = []
        if papel not in ('editor', 'consulta'):
            erros.append('O usuário de teste pode ser Edição ou Consulta.')
        lim = {'dias': None, 'max_acessos': None, 'max_downloads': None}
        if ativo or any(str(v or '').strip() for v in (dias, max_acessos, max_downloads)):
            try:
                lim = limites_teste(dias, max_acessos, max_downloads)
            except ErroCadastro as e:
                erros += e.msgs
        if erros:
            raise ErroCadastro(erros)
        self._exec("INSERT INTO configuracoes (chave, valor) VALUES ('teste_publico', ?) "
                   "ON CONFLICT(chave) DO UPDATE SET valor = excluded.valor",
                   (json.dumps({'ativo': ativo, 'papel': papel, **lim}),))
        return self.teste_publico()

    def cadastrar_teste(self, nome: str, documento: str, email: str, senha: str, confirma: str) -> dict:
        """Cadastro feito pela própria pessoa. Cada CPF/CNPJ e cada e-mail só testam uma vez: a conta continua
        existindo depois que o teste acaba, então o mesmo CPF/CNPJ ou e-mail não consegue um novo teste."""
        cfg = self.teste_publico()
        if not cfg['ativo']:
            raise ErroCadastro('O cadastro de teste não está disponível.')
        if senha != confirma:
            raise ErroCadastro('A confirmação não confere com a senha.')
        return self.criar(nome, documento, email, senha, cfg['papel'], email_unico=True,
                          teste={k: cfg[k] for k in ('dias', 'max_acessos', 'max_downloads')})

    # ---------- usuário de teste ----------
    def definir_teste(self, uid: int, acao: str, campos: dict | None = None) -> dict:
        """acao: 'salvar' (novos limites), 'zerar'/'renovar' (reabre o teste) ou 'remover' (vira usuário comum).

        renovar: grava os limites do formulário e zera uso/prazo — para quando o período ou os acessos expiraram.
        """
        u = self._um('SELECT * FROM usuarios WHERE id = ?', (uid,))
        if not u:
            raise ErroCadastro('Usuário não encontrado.')
        if acao in ('salvar', 'renovar'):
            if u['papel'] == 'admin':
                raise ErroCadastro('Usuário de teste não pode ser administrador.')
            lim = limites_teste(**(campos or {}))
            if acao == 'renovar':
                self._exec(
                    'UPDATE usuarios SET teste = 1, dias = ?, max_acessos = ?, max_downloads = ?, '
                    'acessos = 0, downloads = 0, primeiro_acesso_em = NULL WHERE id = ?',
                    (lim['dias'], lim['max_acessos'], lim['max_downloads'], uid))
            else:
                self._exec('UPDATE usuarios SET teste = 1, dias = ?, max_acessos = ?, max_downloads = ? WHERE id = ?',
                           (lim['dias'], lim['max_acessos'], lim['max_downloads'], uid))
        elif acao in ('zerar', 'remover') and u['teste']:
            self._exec('UPDATE usuarios SET acessos = 0, downloads = 0, primeiro_acesso_em = NULL WHERE id = ?', (uid,))
            if acao == 'remover':
                self._exec('UPDATE usuarios SET teste = 0, dias = NULL, max_acessos = NULL, max_downloads = NULL '
                           'WHERE id = ?', (uid,))
        else:
            raise ErroCadastro('Ação inválida.')
        return self.obter(uid)

    def consome_download(self, uid: int) -> bool:
        """Conta uma escala baixada; False se o usuário de teste já usou todas as que podia."""
        cur = self._exec('UPDATE usuarios SET downloads = downloads + 1 '
                         'WHERE id = ? AND (max_downloads IS NULL OR downloads < max_downloads)', (uid,))
        return cur.rowcount == 1

    def devolve_download(self, uid: int) -> None:
        """Desfaz a contagem quando a planilha não chegou a ser gerada."""
        # SQLite: MAX(a,b); PostgreSQL: GREATEST(a,b)
        expr = 'GREATEST(0, downloads - 1)' if self._db.postgres else 'MAX(0, downloads - 1)'
        self._exec(f'UPDATE usuarios SET downloads = {expr} WHERE id = ?', (uid,))

    def atualizar_email(self, uid: int, senha_atual: str, email: str) -> dict:
        u = self._um('SELECT * FROM usuarios WHERE id = ?', (uid,))
        if not u or not verifica_senha(senha_atual, u['senha']):
            raise ErroCadastro('Senha atual incorreta.')
        try:
            email = normaliza_email(email)
        except ValueError as e:
            raise ErroCadastro(str(e)) from None
        self._exec('UPDATE usuarios SET email = ? WHERE id = ?', (email, uid))
        return self.obter(uid)

    def _grava_senha(self, uid: int, nova: str) -> None:
        self._exec('UPDATE usuarios SET senha = ?, senha_em = ?, falhas = 0, bloqueado_ate = 0 WHERE id = ?',
                   (hash_senha(nova), time.time(), uid))

    def trocar_senha(self, uid: int, atual: str, nova: str, confirma: str, manter_token: str | None = None) -> None:
        u = self._um('SELECT * FROM usuarios WHERE id = ?', (uid,))
        if not u or not verifica_senha(atual, u['senha']):
            raise ErroCadastro('Senha atual incorreta.')
        erros = problemas_senha(nova, u['documento'], u['email'])
        if nova != confirma:
            erros.append('A confirmação não confere com a nova senha.')
        if nova == atual:
            erros.append('A nova senha precisa ser diferente da atual.')
        if erros:
            raise ErroCadastro(erros)
        self._grava_senha(uid, nova)
        self.encerra_sessoes(uid, exceto=manter_token)  # encerra a conta aberta em outros lugares

    # ---------- login e sessões ----------
    def autenticar(self, documento: str, senha: str) -> dict:
        try:
            _, doc = normaliza_documento(documento)
        except ValueError:
            doc = ''
        u = self._um('SELECT * FROM usuarios WHERE documento = ?', (doc,)) if doc else None
        if not u:
            verifica_senha(senha, HASH_FALSO)  # mesmo tempo de resposta de uma senha errada
            raise ErroLogin(ERRO_LOGIN)
        agora = time.time()
        if u['bloqueado_ate'] > agora:
            minutos = int((u['bloqueado_ate'] - agora) // 60) + 1
            raise ErroLogin(f'Muitas tentativas erradas. Tente de novo em {minutos} min ou recupere a senha.')
        if not verifica_senha(senha, u['senha']):
            falhas = u['falhas'] + 1
            if falhas >= MAX_FALHAS:
                self._exec('UPDATE usuarios SET falhas = 0, bloqueado_ate = ? WHERE id = ?', (agora + BLOQUEIO, u['id']))
                self.registrar('conta_bloqueada', u['id'])
            else:
                self._exec('UPDATE usuarios SET falhas = ? WHERE id = ?', (falhas, u['id']))
            raise ErroLogin(ERRO_LOGIN)
        if not u['ativo']:
            raise ErroLogin('Usuário desativado. Fale com o administrador.')
        if u['teste']:
            exp = self._expira_em(u)
            if exp and exp <= agora:
                raise ErroLogin('O período de teste terminou. Fale com o administrador.')
            # confere e conta o acesso numa só operação: dois logins ao mesmo tempo não passam do limite
            cur = self._exec(
                'UPDATE usuarios SET acessos = acessos + 1, falhas = 0, bloqueado_ate = 0, '
                'primeiro_acesso_em = COALESCE(primeiro_acesso_em, ?) '
                'WHERE id = ? AND (max_acessos IS NULL OR acessos < max_acessos)', (agora, u['id']))
            if cur.rowcount != 1:
                raise ErroLogin('O limite de acessos do teste foi atingido. Fale com o administrador.')
        else:
            self._exec('UPDATE usuarios SET falhas = 0, bloqueado_ate = 0 WHERE id = ?', (u['id'],))
        return self.publico(self._um('SELECT * FROM usuarios WHERE id = ?', (u['id'],)))

    def criar_sessao(self, uid: int, ip: str = '') -> str:
        """Cria sessão nova e encerra as anteriores: cookie roubado de login antigo deixa de valer."""
        self.encerra_sessoes(uid)
        token, agora = novo_token(), time.time()
        self._exec('INSERT INTO sessoes (token_hash, usuario_id, csrf, criada_em, ultimo_uso, ip) VALUES (?, ?, ?, ?, ?, ?)',
                   (hash_token(token), uid, novo_token(), agora, agora, ip))
        return token

    def sessao(self, token: str | None) -> tuple[dict, str] | None:
        """(usuário, token CSRF) da sessão válida, ou None."""
        if not token or len(token) > 100:
            return None
        th, agora = hash_token(token), time.time()
        s = self._um('SELECT * FROM sessoes WHERE token_hash = ?', (th,))
        if not s:
            return None
        if s['ultimo_uso'] < agora - SESSAO_INATIVA or s['criada_em'] < agora - SESSAO_MAX:
            self._exec('DELETE FROM sessoes WHERE token_hash = ?', (th,))
            return None
        u = self._um('SELECT * FROM usuarios WHERE id = ?', (s['usuario_id'],))
        if not u or not u['ativo']:
            return None
        exp = self._expira_em(u)
        if exp and exp <= agora:  # o teste por dias acabou: derruba também a sessão que já estava aberta
            self.encerra_sessoes(u['id'])
            return None
        if agora - s['ultimo_uso'] > 60:
            self._exec('UPDATE sessoes SET ultimo_uso = ? WHERE token_hash = ?', (agora, th))
        return self.publico(u), s['csrf']

    def encerra_sessao(self, token: str | None) -> None:
        if token:
            self._exec('DELETE FROM sessoes WHERE token_hash = ?', (hash_token(token),))

    def encerra_sessoes(self, uid: int, exceto: str | None = None) -> None:
        if exceto:
            self._exec('DELETE FROM sessoes WHERE usuario_id = ? AND token_hash <> ?', (uid, hash_token(exceto)))
        else:
            self._exec('DELETE FROM sessoes WHERE usuario_id = ?', (uid,))

    # ---------- recuperação de senha ----------
    def criar_link(self, uid: int, validade: int = RECUPERACAO) -> str:
        """Token de uso único para definir uma nova senha; invalida os anteriores do mesmo usuário."""
        token = novo_token()
        self._exec('DELETE FROM recuperacoes WHERE usuario_id = ?', (uid,))
        self._exec('INSERT INTO recuperacoes (token_hash, usuario_id, expira_em) VALUES (?, ?, ?)',
                   (hash_token(token), uid, time.time() + validade))
        return token

    def pedir_recuperacao(self, documento: str) -> tuple[dict, str] | None:
        """(usuário, token) se o CPF/CNPJ for de um usuário ativo; None caso contrário (a tela não diferencia)."""
        try:
            _, doc = normaliza_documento(documento)
        except ValueError:
            return None
        u = self._um('SELECT * FROM usuarios WHERE documento = ? AND ativo = 1', (doc,))
        if not u:
            return None
        return self.publico(u), self.criar_link(u['id'])

    def usuario_do_link(self, token: str | None) -> dict | None:
        if not token or len(token) > 100:
            return None
        r = self._um('SELECT * FROM recuperacoes WHERE token_hash = ? AND usado = 0 AND expira_em > ?',
                     (hash_token(token), time.time()))
        if not r:
            return None
        u = self._um('SELECT * FROM usuarios WHERE id = ? AND ativo = 1', (r['usuario_id'],))
        return self.publico(u)

    def redefinir_senha(self, token: str, nova: str, confirma: str) -> dict:
        u = self.usuario_do_link(token)
        if not u:
            raise ErroCadastro('Link inválido ou expirado. Peça um novo.')
        erros = problemas_senha(nova, u['documento'], u['email'])
        if nova != confirma:
            erros.append('A confirmação não confere com a nova senha.')
        if erros:
            raise ErroCadastro(erros)
        cur = self._exec('UPDATE recuperacoes SET usado = 1 WHERE token_hash = ? AND usado = 0', (hash_token(token),))
        if cur.rowcount != 1:  # o mesmo link usado duas vezes ao mesmo tempo
            raise ErroCadastro('Link inválido ou expirado. Peça um novo.')
        self._grava_senha(u['id'], nova)
        self.encerra_sessoes(u['id'])
        return u
