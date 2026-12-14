"""Teste de ponta a ponta do login, cadastro, recuperação de senha e permissões.

Uso:  python tests/testar_login.py   (usa um banco temporário; não mexe em dados/escala.db)
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from email import message_from_bytes
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['ESCALA_DB'] = str(TMP / 'teste.db')
os.environ['ESCALA_PRIMEIRO_ACESSO_REMOTO'] = '1'  # o cliente de teste não vem de 127.0.0.1
os.environ['ESCALA_ENV'] = str(TMP / 'sem.env')  # não ler o .env real (senão os testes enviariam e-mails de verdade)
for var in ('SMTP_HOST', 'ESCALA_URL'):
    os.environ.pop(var, None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

import app as servidor  # noqa: E402

ADMIN_DOC, ADMIN_SENHA = '529.982.247-25', 'Gerente2026'
USER_DOC = '12.ABC.345/01DE-35'  # CNPJ alfanumérico


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" (?:value|content)="([^"]+)"', html)[1]


def ultimo_link() -> str:
    eml = sorted((TMP / 'emails').glob('*.eml'))[-1]
    corpo = message_from_bytes(eml.read_bytes()).get_payload(decode=True).decode()
    return re.search(r'/redefinir\?token=([\w-]+)', corpo)[1]


def entrar(c: TestClient, doc: str, senha: str):
    r = c.get('/login')
    return c.post('/login', data={'csrf': csrf_de(r.text), 'documento': doc, 'senha': senha}, follow_redirects=False)


def csrf_meta(html: str) -> str:
    return re.search(r'<meta name="csrf" content="([^"]+)"', html)[1]


def baixa(cli: TestClient, csrf: str, ano: int = 2026, mes: int = 11):
    return cli.post('/api/planilha', json={'ano': ano, 'mes': mes}, headers={'X-CSRF-Token': csrf})


def passo(txt):
    print('ok -', txt)


c = TestClient(servidor.app)

# sem usuários: tudo leva ao primeiro acesso; API exige sessão
assert c.get('/', follow_redirects=False).headers['location'] == '/primeiro-acesso'
assert c.post('/api/acao', json={'tipo': 'ver'}).status_code == 401
r = c.get('/primeiro-acesso')
assert r.headers['x-frame-options'] == 'DENY' and 'frame-ancestors' in r.headers['content-security-policy']
token = csrf_de(r.text)
r = c.post('/primeiro-acesso', data={'csrf': 'errado', 'nome': 'Ana', 'documento': ADMIN_DOC, 'email': 'a@x.com',
                                     'senha': ADMIN_SENHA, 'confirma': ADMIN_SENHA})
assert r.status_code == 400 and 'expirou' in r.text
passo('CSRF recusado no primeiro acesso')
r = c.post('/primeiro-acesso', data={'csrf': token, 'nome': 'Ana', 'documento': '529.982.247-24', 'email': 'a@x',
                                     'senha': '123', 'confirma': '123'})
assert 'CPF inválido' in r.text and 'e-mail válido' in r.text and '10 caracteres' in r.text
passo('validação de CPF, e-mail e senha')
r = c.post('/primeiro-acesso', data={'csrf': token, 'nome': 'Ana Admin', 'documento': ADMIN_DOC,
                                     'email': 'ana@empresa.com', 'senha': ADMIN_SENHA, 'confirma': ADMIN_SENHA},
           follow_redirects=False)
assert r.status_code == 303 and 'httponly' in r.headers['set-cookie'].lower()
assert c.get('/primeiro-acesso', follow_redirects=False).status_code == 303
passo('administrador criado e logado; primeiro acesso fechado')

# a escala funciona logada, com o token CSRF da página
html = c.get('/').text
assert 'Ana Admin · Administrador' in html
api_csrf = re.search(r'<meta name="csrf" content="([^"]+)"', html)[1]
assert c.post('/api/acao', json={'tipo': 'init', 'ui': {'ano': 2026, 'mes': 11}}).status_code == 403
r = c.post('/api/acao', json={'tipo': 'init', 'ui': {'ano': 2026, 'mes': 11}}, headers={'X-CSRF-Token': api_csrf})
assert r.status_code == 200 and 'grade_html' in r.json()
passo('API da escala exige sessão e token CSRF')

# cadastro de usuário sem senha: recebe link por e-mail (gravado em dados/emails sem SMTP)
pag = c.get('/usuarios').text
r = c.post('/usuarios', data={'csrf': csrf_de(pag), 'nome': 'Loja Centro', 'documento': USER_DOC,
                              'email': 'loja@empresa.com', 'papel': 'consulta'})
assert 'cadastrado como Consulta' in r.text and 'Aguardando senha' in r.text
r = c.post('/usuarios', data={'csrf': csrf_de(pag), 'nome': 'Outro', 'documento': USER_DOC,
                              'email': 'o@empresa.com', 'papel': 'editor'})
assert 'Já existe um usuário com este CNPJ' in r.text
passo('cadastro com CNPJ alfanumérico e convite por e-mail; CNPJ duplicado recusado')

convite = ultimo_link()
u = TestClient(servidor.app)
assert entrar(u, USER_DOC, 'qualquer1').status_code == 401  # sem senha ainda
r = u.get(f'/redefinir?token={convite}')
assert 'Loja Centro' in r.text
r = u.post('/redefinir', data={'csrf': csrf_de(r.text), 'token': convite, 'senha': 'Centro2026x', 'confirma': 'Centro2026x'},
           follow_redirects=False)
assert r.status_code == 303
r = u.get(f'/redefinir?token={convite}')
assert 'Link inválido ou expirado' in r.text
passo('senha criada pelo link; o link não pode ser usado de novo')

assert entrar(u, '12abc34501de35', 'Centro2026x').status_code == 303
html = u.get('/').text
api_u = re.search(r'<meta name="csrf" content="([^"]+)"', html)[1]
assert 'data-papel="consulta"' in html
r = u.post('/api/acao', json={'tipo': 'passo', 'passos': [1, 2, 3], 'ui': {'ano': 2026, 'mes': 11}},
           headers={'X-CSRF-Token': api_u})
assert r.json()['status'] == 'Sem permissão para esta ação.'
assert u.get('/usuarios').status_code == 403
assert baixa(u, api_u).status_code == 200
assert u.get('/api/planilha?ano=2026&mes=11').status_code == 405  # só POST + CSRF
assert baixa(u, 'csrf-errado').status_code == 403
passo('usuário Consulta entra, vê e baixa a planilha, mas não altera a escala nem os usuários')

# recuperação: resposta igual para CPF existente e inexistente; link expira após o uso
anon = TestClient(servidor.app)
p = anon.get('/recuperar')
r1 = anon.post('/recuperar', data={'csrf': csrf_de(p.text), 'documento': '111.444.777-35'})
antes = len(list((TMP / 'emails').glob('*.eml')))
r2 = anon.post('/recuperar', data={'csrf': csrf_de(p.text), 'documento': USER_DOC})
assert r1.text == r2.text and len(list((TMP / 'emails').glob('*.eml'))) == antes + 1
link = ultimo_link()
r = anon.get(f'/redefinir?token={link}')
r = anon.post('/redefinir', data={'csrf': csrf_de(r.text), 'token': link, 'senha': 'Nova2026abc', 'confirma': 'Nova2026abc'},
              follow_redirects=False)
assert r.status_code == 303
assert u.get('/api/versao').status_code == 401  # a sessão antiga caiu com a troca de senha
assert entrar(anon, USER_DOC, 'Nova2026abc').status_code == 303
passo('recuperação de senha não revela se o CPF/CNPJ existe e encerra as sessões antigas')

# bloqueio após 5 senhas erradas
b = TestClient(servidor.app)
for _ in range(5):
    assert entrar(b, ADMIN_DOC, 'errada123').status_code == 401
r = entrar(b, ADMIN_DOC, ADMIN_SENHA)
assert r.status_code == 401 and 'Muitas tentativas' in r.text
servidor.usuarios._exec('UPDATE usuarios SET bloqueado_ate = 0')
passo('conta bloqueada após 5 senhas erradas')

# ---------- usuário de teste: limites de acessos, escalas e dias ----------
TESTE_DOC, TESTE_SENHA = '390.533.447-05', 'Prova2026ab'
pag = c.get('/usuarios').text
base = {'csrf': csrf_de(pag), 'nome': 'Visita Teste', 'documento': TESTE_DOC, 'email': 'visita@empresa.com',
        'papel': 'editor', 'senha': TESTE_SENHA, 'confirma': TESTE_SENHA}
r = c.post('/usuarios', data={**base, 'teste': '1'})
assert r.status_code == 400 and 'pelo menos um limite' in r.text
r = c.post('/usuarios', data={**base, 'teste': '1', 'max_acessos': '0', 'dias': 'abc'})
assert r.status_code == 400 and 'Acessos: informe' in r.text and 'Dias de teste: informe' in r.text
r = c.post('/usuarios', data={**base, 'teste': '1', 'max_acessos': '2', 'papel': 'admin'})
assert r.status_code == 400 and 'não pode ser administrador' in r.text
r = c.post('/usuarios', data={**base, 'teste': '1', 'dias': '3', 'max_acessos': '2', 'max_downloads': '2'})
assert r.status_code == 200 and '3 dia(s)' in r.text and '2 acesso(s)' in r.text and 'Aguardando 1º acesso' in r.text
passo('cadastro de usuário de teste valida os limites (e não aceita administrador)')

t1 = TestClient(servidor.app)
assert entrar(t1, TESTE_DOC, TESTE_SENHA).status_code == 303          # acesso 1 de 2
html = t1.get('/').text
assert 'id="t-escalas">2<' in html and '1 acesso(s) restante(s)' in html
csrf_t1 = csrf_meta(t1.get('/').text)
r = baixa(t1, csrf_t1)
assert r.status_code == 200 and r.headers['x-escalas-restantes'] == '1'
r = baixa(t1, csrf_t1)
assert r.status_code == 200 and r.headers['x-escalas-restantes'] == '0'
r = baixa(t1, csrf_t1)
assert r.status_code == 403 and 'todas as escalas' in r.json()['erro']
assert t1.get('/api/versao').status_code == 200                       # ainda vê a escala
passo('escalas baixadas limitadas: a 3ª planilha é recusada')

t1.post('/sair', data={'csrf': csrf_de(t1.get('/conta').text)})
assert entrar(t1, TESTE_DOC, TESTE_SENHA).status_code == 303          # acesso 2 de 2
t1.post('/sair', data={'csrf': csrf_de(t1.get('/conta').text)})
r = entrar(t1, TESTE_DOC, TESTE_SENHA)
assert r.status_code == 401 and 'limite de acessos' in r.text
assert 'Acessos esgotados' in c.get('/usuarios').text
r = entrar(t1, TESTE_DOC, 'senhaerrada1')
assert 'CPF/CNPJ ou senha inválidos' in r.text                       # sem senha certa, nada é revelado
passo('acessos limitados: o 3º login é recusado')

uid_teste = servidor.usuarios._um('SELECT id FROM usuarios WHERE documento = ?', ('39053344705',))['id']
pag = c.get('/usuarios').text
r = c.post(f'/usuarios/{uid_teste}/teste', data={'csrf': csrf_de(pag), 'acao': 'zerar'})
assert 'Uso de Visita Teste zerado' in r.text
assert entrar(t1, TESTE_DOC, TESTE_SENHA).status_code == 303
assert baixa(t1, csrf_meta(t1.get('/').text)).status_code == 200
passo('administrador zera o uso e a pessoa volta a ter acessos e escalas')

# renovar acesso: grava limites e reabre o teste depois de esgotar
t1.post('/sair', data={'csrf': csrf_de(t1.get('/conta').text)})
assert entrar(t1, TESTE_DOC, TESTE_SENHA).status_code == 303
t1.post('/sair', data={'csrf': csrf_de(t1.get('/conta').text)})
assert 'limite de acessos' in entrar(t1, TESTE_DOC, TESTE_SENHA).text
pag = c.get('/usuarios').text
r = c.post(f'/usuarios/{uid_teste}/teste', data={'csrf': csrf_de(pag), 'acao': 'renovar',
                                                  'dias': '5', 'max_acessos': '3', 'max_downloads': '2'})
assert 'Acesso de Visita Teste renovado' in r.text and 'Aguardando 1º acesso' in r.text
assert entrar(t1, TESTE_DOC, TESTE_SENHA).status_code == 303
passo('administrador renova o acesso expirado e a pessoa volta a entrar')

# prazo em dias: vale a partir do 1º acesso e derruba até a sessão aberta
servidor.usuarios._exec('UPDATE usuarios SET primeiro_acesso_em = primeiro_acesso_em - 6 * 86400 WHERE id = ?', (uid_teste,))
assert t1.get('/api/versao').status_code == 401
t2 = TestClient(servidor.app)
r = entrar(t2, TESTE_DOC, TESTE_SENHA)
assert r.status_code == 401 and 'período de teste terminou' in r.text
assert 'Período encerrado' in c.get('/usuarios').text
passo('prazo em dias expirado: sessão aberta cai e novo login é recusado')

pag = c.get('/usuarios').text
r = c.post(f'/usuarios/{uid_teste}/teste', data={'csrf': csrf_de(pag), 'acao': 'renovar', 'dias': '10',
                                                  'max_acessos': '', 'max_downloads': '1'})
assert 'Acesso de Visita Teste renovado' in r.text
assert entrar(t2, TESTE_DOC, TESTE_SENHA).status_code == 303          # renovou: prazo recomeça
r = c.post(f'/usuarios/{uid_teste}/teste', data={'csrf': csrf_de(pag), 'acao': 'remover'})
assert 'agora é um usuário comum' in r.text
csrf_t2 = csrf_meta(t2.get('/').text)
for _ in range(3):
    assert baixa(t2, csrf_t2).status_code == 200
assert 'Teste' not in t2.get('/').text.split('<main')[0]
assert t2.post(f'/usuarios/{uid_teste}/teste', data={'csrf': 'x', 'acao': 'remover'}).status_code == 403  # só admin
passo('limites editáveis; renovar reabre o período; "Tornar comum" tira os limites')

# ---------- link "Testar" da tela de login: cadastro público de teste, uma vez só ----------
def gera_cpf(base: str) -> str:
    d = [int(x) for x in base]
    for n in (9, 10):
        d.append(sum(v * (n + 1 - i) for i, v in enumerate(d)) * 10 % 11 % 10)
    return ''.join(map(str, d))


def config_teste(**campos):
    pag = c.get('/usuarios').text
    return c.post('/configuracao/teste', data={'csrf': csrf_de(pag), **campos})


vis = TestClient(servidor.app)
assert '/testar' not in vis.get('/login').text and vis.get('/testar').status_code == 404
r = config_teste(ativo='1', papel='consulta')
assert r.status_code == 400 and 'pelo menos um limite' in r.text
r = config_teste(ativo='1', dias='2', max_acessos='2', max_downloads='1', papel='admin')
assert r.status_code == 400 and 'Edição ou Consulta' in r.text
r = config_teste(ativo='1', dias='2', max_acessos='2', max_downloads='1', papel='consulta')
assert 'ligado: 2 dia(s)' in r.text and 'checked' in r.text
assert t2.post('/configuracao/teste', data={'csrf': 'x', 'ativo': '1'}).status_code == 403  # só o administrador
passo('administrador liga o cadastro de teste e define os limites')

login_html = vis.get('/login').text
assert re.search(r'Esqueci minha senha</a><a href="/testar">Testar</a>', login_html)
pag = vis.get('/testar')
assert pag.status_code == 200 and '2 dia(s)' in pag.text and 'não é possível testar de novo' in pag.text
tok = csrf_de(pag.text)
dados = {'csrf': tok, 'nome': 'Maria Visitante', 'documento': gera_cpf('123456789'), 'email': 'maria@empresa.com',
         'senha': 'Prova2026ab', 'confirma': 'Prova2026ab'}
assert vis.post('/testar', data={**dados, 'csrf': 'errado'}).status_code == 400
assert 'confirmação' in vis.post('/testar', data={**dados, 'confirma': 'outra2026xy'}).text
assert 'CPF inválido' in vis.post('/testar', data={**dados, 'documento': '123.456.789-00'}).text
r = vis.post('/testar', data=dados, follow_redirects=False)
assert r.status_code == 303 and r.headers['location'] == '/'
html = vis.get('/').text
assert 'Maria Visitante · Consulta' in html and 'id="t-escalas">1<' in html and '1 acesso(s) restante(s)' in html
csrf_vis = csrf_meta(html)
assert baixa(vis, csrf_vis).status_code == 200
assert baixa(vis, csrf_vis).status_code == 403
passo('cadastro de teste entra direto, com os limites do administrador (o cadastro conta como 1º acesso)')

vis.post('/sair', data={'csrf': csrf_de(vis.get('/conta').text)})
assert entrar(vis, dados['documento'], 'Prova2026ab').status_code == 303        # acesso 2 de 2
vis.post('/sair', data={'csrf': csrf_de(vis.get('/conta').text)})
assert 'limite de acessos' in entrar(vis, dados['documento'], 'Prova2026ab').text
pag = vis.get('/testar')
r = vis.post('/testar', data={**dados, 'csrf': csrf_de(pag.text)})
assert r.status_code == 400 and 'Já existe um cadastro com este CPF' in r.text
r = vis.post('/testar', data={**dados, 'csrf': csrf_de(pag.text), 'documento': gera_cpf('987654321')})
assert r.status_code == 400 and 'Já existe um cadastro com este e-mail' in r.text
passo('depois que o teste acaba, o mesmo CPF/CNPJ ou e-mail não testa de novo')

for i, base in enumerate(('111222333', '444555666')):  # 2º e 3º cadastros do mesmo computador no dia
    outro = TestClient(servidor.app)
    p = outro.get('/testar')
    r = outro.post('/testar', data={**dados, 'csrf': csrf_de(p.text), 'documento': gera_cpf(base),
                                    'email': f'pessoa{i}@empresa.com'}, follow_redirects=False)
    assert r.status_code == 303
p = vis.get('/testar')
r = vis.post('/testar', data={**dados, 'csrf': csrf_de(p.text), 'documento': gera_cpf('777888999'),
                              'email': 'quarta@empresa.com'})
assert r.status_code == 429 and 'Muitos cadastros' in r.text
passo('limite de 3 cadastros de teste por computador a cada 24 h')

assert 'Teste · 2 dia' not in c.get('/usuarios').text
assert 'cadastro de teste' in c.get('/usuarios').text   # registro de acessos
config_teste(dias='2', max_acessos='2', max_downloads='1', papel='consulta')   # sem "ativo": desliga
assert vis.get('/testar').status_code == 404 and '/testar' not in vis.get('/login').text
assert vis.post('/testar', data={**dados, 'csrf': tok}).status_code == 404
passo('desligado, o link some e o cadastro de teste fecha')

# e-mail: tela do administrador, botão de teste e mensagem de erro útil
from unittest import mock  # noqa: E402

pag = c.get('/usuarios').text
assert 'não chegam' in pag and ('NÃO saem' in pag or 'ainda não foi configurado' in pag)
r = c.post('/configuracao/email-teste', data={'csrf': csrf_de(pag), 'para': 'nao-e-email'})
assert r.status_code == 400 and 'e-mail válido' in r.text
antes = len(list((TMP / 'emails').glob('*.eml')))
r = c.post('/configuracao/email-teste', data={'csrf': csrf_de(pag), 'para': 'ana@empresa.com'})
assert r.status_code == 502 and 'falta SMTP_HOST' in r.text                      # sem SMTP: avisa, não finge
assert len(list((TMP / 'emails').glob('*.eml'))) == antes + 1

import smtplib  # noqa: E402

# o .eml de reserva precisa ter o link inteiro, numa linha só (quoted-printable quebrava o token com '=3D' e '=')
corpo_eml = [t for t in (p.read_text(encoding='utf-8') for p in sorted((TMP / 'emails').glob('*.eml')))
             if '/redefinir?token=' in t][-1]
assert '=3D' not in corpo_eml and 'quoted-printable' not in corpo_eml and re.search(r'^http://127\.0\.0\.1:8000/redefinir\?token=[\w-]+$', corpo_eml, re.M)

# configuração pela tela: valida, grava no .env, vale na hora e a senha não volta para a página
pag = c.get('/usuarios').text
for ruim in ({'host': 'sem espaço', 'porta': '587'}, {'host': 'smtp.gmail.com', 'porta': 'abc'},
             {'host': 'smtp.gmail.com', 'porta': '70000'}, {'host': 'smtp.gmail.com', 'porta': '587', 'senha': 'x'},
             {'host': 'smtp.gmail.com', 'porta': '587', 'usuario': 'envio@gmail.com'}):  # falta senha de app
    r = c.post('/configuracao/email', data={'csrf': csrf_de(pag), **ruim})
    assert r.status_code == 400
assert c.post('/configuracao/email', data={'csrf': 'errado', 'host': 'smtp.gmail.com', 'porta': '587'}).status_code == 400
assert not servidor.ENV_ARQ.exists() and not servidor.correio.configurado
r = c.post('/configuracao/email', data={'csrf': csrf_de(pag), 'host': 'smtp.gmail.com', 'porta': '587',
                                         'usuario': 'envio@gmail.com', 'senha': 'abcd efgh ijkl mnop', 'remetente': ''})
assert r.status_code == 200 and 'já em uso' in r.text and 'abcd efgh' not in r.text
env_txt = servidor.ENV_ARQ.read_text(encoding='utf-8')
assert 'SMTP_HOST=smtp.gmail.com' in env_txt and 'SMTP_USUARIO=envio@gmail.com' in env_txt
assert servidor.correio.configurado and servidor.correio.senha == 'abcdefghijklmnop'
pag = c.get('/usuarios').text
assert 'Enviando por <b>smtp.gmail.com:587</b>' in pag and 'Enviar e-mail de teste' in pag and 'abcd' not in pag
assert 'guardada' in pag
# salvar de novo com a senha em branco mantém a senha
c.post('/configuracao/email', data={'csrf': csrf_de(pag), 'host': 'smtp.gmail.com', 'porta': '465',
                                     'usuario': 'envio@gmail.com', 'senha': ''})
assert servidor.correio.porta == 465 and servidor.correio.senha == 'abcdefghijklmnop'
c.post('/configuracao/email', data={'csrf': csrf_de(pag), 'host': 'smtp.gmail.com', 'porta': '587',
                                     'usuario': 'envio@gmail.com', 'senha': ''})
assert servidor.correio.porta == 587
servidor.correio.senha = 'senha-de-app'
with mock.patch('smtplib.SMTP') as smtp:
    s = smtp.return_value.__enter__.return_value
    r = c.post('/configuracao/email-teste', data={'csrf': csrf_de(pag), 'para': 'ana@empresa.com'})
    assert r.status_code == 200 and 'E-mail de teste enviado para ana@empresa.com' in r.text
    s.login.assert_called_with('envio@gmail.com', 'senha-de-app')
    s.starttls.assert_called_once()
    s.login.side_effect = smtplib.SMTPAuthenticationError(535, b'recusado')
    r = c.post('/configuracao/email-teste', data={'csrf': csrf_de(pag), 'para': ''})   # vazio: usa o e-mail do admin
    assert r.status_code == 502 and 'senha de app' in r.text
    assert 'Último envio com problema' in c.get('/usuarios').text
r = c.post('/configuracao/email', data={'csrf': csrf_de(c.get('/usuarios').text), 'acao': 'remover'})
assert r.status_code == 200 and not servidor.correio.configurado and 'SMTP_HOST' not in servidor.ENV_ARQ.read_text()
assert not any(k in os.environ for k in servidor.CHAVES_SMTP)
passo('e-mail: botão de teste, envio por SMTP e erro explicado ao administrador')

# banco criado antes do usuário de teste ganha as colunas novas, sem perder usuários
import sqlite3  # noqa: E402

antigo = TMP / 'antigo.db'
con = sqlite3.connect(antigo)
con.executescript('''CREATE TABLE usuarios (id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL,
    documento TEXT NOT NULL UNIQUE, tipo TEXT NOT NULL, email TEXT NOT NULL, senha TEXT NOT NULL, papel TEXT NOT NULL,
    ativo INTEGER NOT NULL DEFAULT 1, falhas INTEGER NOT NULL DEFAULT 0, bloqueado_ate REAL NOT NULL DEFAULT 0,
    criado_em REAL NOT NULL, senha_em REAL NOT NULL);
    INSERT INTO usuarios (nome, documento, tipo, email, senha, papel, criado_em, senha_em)
    VALUES ('Antigo', '52998224725', 'CPF', 'a@x.com', '!', 'admin', 1, 1);''')
con.commit()
con.close()
velho = servidor.Usuarios(antigo)
a = velho.listar()[0]
assert a['nome'] == 'Antigo' and a['teste'] is False and a['acessos'] == 0
passo('banco antigo migrado para as colunas do usuário de teste')

# remover usuário (não a si mesmo); escala do removido some
pag = c.get('/usuarios').text
r = c.post('/usuarios/1/remover', data={'csrf': csrf_de(pag)})
assert 'não pode remover a sua própria conta' in r.text
uid_loja = servidor.usuarios._um('SELECT id FROM usuarios WHERE documento = ?', ('12ABC34501DE35',))['id']
servidor.store.set(f'u{uid_loja}:escala-emps', '[]')
r = c.post(f'/usuarios/{uid_loja}/remover', data={'csrf': csrf_de(pag)})
assert 'removido' in r.text and servidor.usuarios.obter(uid_loja) is None
assert servidor.store.get(f'u{uid_loja}:escala-emps') is None
passo('admin remove outro usuário e a escala dele')

# admin não pode se rebaixar; sair encerra a sessão
pag = c.get('/usuarios').text
r = c.post('/usuarios/1', data={'csrf': csrf_de(pag), 'nome': 'Ana Admin', 'email': 'ana@empresa.com',
                                'papel': 'consulta', 'ativo': '1'})
assert 'Você não pode desativar' in r.text
r = c.post('/sair', data={'csrf': csrf_de(c.get('/conta').text)}, follow_redirects=False)
assert r.headers['location'] == '/login?msg=saiu' and c.get('/api/versao').status_code == 401
passo('proteção do último administrador e logout')

senha_no_banco = servidor.usuarios._um('SELECT senha FROM usuarios WHERE id = 1')['senha']
assert senha_no_banco.startswith('scrypt$') and ADMIN_SENHA not in senha_no_banco
passo('senha guardada só como hash scrypt')
print('\nTodos os testes passaram.')
