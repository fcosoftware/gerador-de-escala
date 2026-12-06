"""Servidor web do Gerador de Escala de Folga.

Uso:  python app.py   (abre em http://127.0.0.1:8000)
Variáveis de ambiente opcionais:
  ESCALA_DB          caminho do banco SQLite (padrão: dados/escala.db)
  ESCALA_HOST / ESCALA_PORT
  ESCALA_URL         endereço público usado nos links enviados por e-mail (padrão: http://ESCALA_HOST:ESCALA_PORT);
                     com https://, o cookie de sessão passa a exigir HTTPS
  ESCALA_PRIMEIRO_ACESSO_REMOTO=1   permite criar o 1º administrador fora do próprio computador do servidor
  SMTP_HOST, SMTP_PORT, SMTP_USUARIO, SMTP_SENHA, SMTP_REMETENTE   envio dos e-mails de recuperação de senha
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import BackgroundTasks, Body, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from escala.armazenamento import Armazenamento
from escala.correio import Correio
from escala.estado import Escala
from escala.planilha import gerar_planilha
from escala.seguranca import formata_documento, iguais, limpa_documento, normaliza_documento, novo_token
from escala.usuarios import CONVITE, PAPEIS, RECUPERACAO, SESSAO_MAX, ErroCadastro, ErroLogin, Usuarios

BASE = Path(__file__).resolve().parent
DB = Path(os.environ.get('ESCALA_DB', BASE / 'dados' / 'escala.db'))
HOST = os.environ.get('ESCALA_HOST', '127.0.0.1')
PORT = int(os.environ.get('ESCALA_PORT', '8000'))
URL_BASE = (os.environ.get('ESCALA_URL') or f'http://{HOST}:{PORT}').rstrip('/')
SEGURO = URL_BASE.startswith('https://')
COOKIE_SESSAO, COOKIE_CSRF = 'escala_sessao', 'escala_csrf'
LOCAIS = {'127.0.0.1', '::1', 'localhost'}

logging.basicConfig(level=logging.INFO, format='%(levelname)s:     %(name)s: %(message)s')
log = logging.getLogger('escala')

app = FastAPI(title='Gerador de Escala de Folga', docs_url=None, redoc_url=None, openapi_url=None)
app.mount('/static', StaticFiles(directory=BASE / 'static'), name='static')
templates = Jinja2Templates(directory=BASE / 'templates')

estado = Escala(Armazenamento(DB))
usuarios = Usuarios(DB)
correio = Correio(DB.parent / 'emails')
trava = threading.Lock()  # uma ação por vez: o estado da escala é compartilhado entre as abas abertas

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; connect-src 'self'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")


@app.middleware('http')
async def cabecalhos_seguranca(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('X-Frame-Options', 'DENY')
    resp.headers.setdefault('Referrer-Policy', 'same-origin')
    resp.headers.setdefault('Content-Security-Policy', CSP)
    if not request.url.path.startswith('/static/'):
        resp.headers.setdefault('Cache-Control', 'no-store')
    if SEGURO:
        resp.headers.setdefault('Strict-Transport-Security', 'max-age=31536000')
    return resp


# ---------- limite de tentativas por IP / documento ----------
class Limitador:
    def __init__(self, maximo: int, janela: int):
        self.maximo, self.janela = maximo, janela
        self._reg: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _poda(self, chave):
        fila, limite = self._reg[chave], time.time() - self.janela
        while fila and fila[0] < limite:
            fila.popleft()
        return fila

    def excedido(self, chave: str) -> bool:
        with self._lock:
            return len(self._poda(chave)) >= self.maximo

    def conta(self, chave: str) -> None:
        with self._lock:
            self._poda(chave).append(time.time())


falhas_ip = Limitador(20, 15 * 60)     # senhas erradas por IP
recuperacao_ip = Limitador(5, 3600)     # pedidos de recuperação por IP
recuperacao_doc = Limitador(3, 3600)    # e-mails de recuperação por CPF/CNPJ
teste_tentativas_ip = Limitador(15, 3600)   # envios do formulário "Testar" por IP
teste_criados_ip = Limitador(3, 24 * 3600)  # cadastros de teste concluídos por IP


# ---------- sessão, CSRF e páginas ----------
def ip_de(request: Request) -> str:
    return request.client.host if request.client else ''


def sessao_de(request: Request):
    """(usuário, csrf, token) da sessão do cookie, ou None."""
    token = request.cookies.get(COOKIE_SESSAO)
    r = usuarios.sessao(token)
    return (r[0], r[1], token) if r else None


def pagina(request: Request, nome: str, ctx: dict | None = None, sess=None, status: int = 200) -> Response:
    """Renderiza uma página. Com sessão, o token CSRF é o da sessão; sem sessão, vai num cookie (double submit)."""
    novo = None
    if sess:
        csrf = sess[1]
    else:
        csrf = request.cookies.get(COOKIE_CSRF) or ''
        if len(csrf) < 32:
            csrf = novo = novo_token()
    extra = {'teste_ativo': usuarios.teste_publico()['ativo']} if nome == 'login.html' else {}
    resp = templates.TemplateResponse(request, nome, {'csrf': csrf, 'usuario': sess[0] if sess else None,
                                                      **extra, **(ctx or {})}, status_code=status)
    if novo:
        resp.set_cookie(COOKIE_CSRF, novo, httponly=True, samesite='strict', secure=SEGURO, path='/')
    return resp


def csrf_ok(request: Request, enviado: str, sess=None) -> bool:
    return iguais(enviado, sess[1] if sess else request.cookies.get(COOKIE_CSRF, ''))


def ir(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def entra(u: dict, ip: str) -> RedirectResponse:
    token = usuarios.criar_sessao(u['id'], ip)
    usuarios.registrar('login', u['id'], ip=ip)
    resp = ir('/')
    resp.set_cookie(COOKIE_SESSAO, token, max_age=SESSAO_MAX, httponly=True, samesite='lax', secure=SEGURO, path='/')
    return resp


ERRO_FORM = 'O formulário expirou. Tente de novo.'
MSGS = {'saiu': 'Você saiu do sistema.', 'senha_redefinida': 'Senha definida. Entre com a nova senha.',
        'expirou': 'Sua sessão expirou. Entre de novo.'}


def enviar_link(u: dict, token: str, convite: bool) -> bool:
    link = f'{URL_BASE}/redefinir?token={token}'
    if convite:
        assunto = 'Crie sua senha – Gerador de Escala de Folga'
        texto = (f'Olá, {u["nome"]}.\n\nFoi criado um acesso para você no Gerador de Escala de Folga.\n'
                 f'Usuário (CPF/CNPJ): {u["documento_fmt"]}\n\nCrie sua senha neste link (válido por 24 horas):\n{link}\n')
    else:
        assunto = 'Recuperação de senha – Gerador de Escala de Folga'
        texto = (f'Olá, {u["nome"]}.\n\nRecebemos um pedido para redefinir a senha do usuário {u["documento_fmt"]}.\n'
                 f'Para criar uma nova senha, use este link (válido por {RECUPERACAO // 60} minutos e uma única vez):\n'
                 f'{link}\n\nSe não foi você, ignore este e-mail: a senha atual continua valendo.\n')
    if not correio.configurado:
        log.warning('Link de senha para %s: %s', u['documento_fmt'], link)
    return correio.enviar(u['email'], assunto, texto)


def avisa_troca(u: dict, o_que: str, para: str | None = None) -> None:
    correio.enviar(para or u['email'], 'Alteração na sua conta – Gerador de Escala de Folga',
                   f'Olá, {u["nome"]}.\n\n{o_que} em {datetime.now():%d/%m/%Y %H:%M}.\n'
                   f'Se não foi você, use "Esqueci minha senha" em {URL_BASE}/recuperar e avise o administrador.\n')


# ---------- primeiro acesso, login e saída ----------
@app.get('/', response_class=HTMLResponse)
def index(request: Request):
    if not usuarios.existe_algum():
        return ir('/primeiro-acesso')
    sess = sessao_de(request)
    if not sess:
        return ir('/login')
    return pagina(request, 'index.html', sess=sess)


def _primeiro_acesso_liberado(request: Request) -> bool:
    return ip_de(request) in LOCAIS or os.environ.get('ESCALA_PRIMEIRO_ACESSO_REMOTO') == '1'


@app.get('/primeiro-acesso', response_class=HTMLResponse)
def primeiro_acesso(request: Request):
    if usuarios.existe_algum():
        return ir('/login')
    if not _primeiro_acesso_liberado(request):
        return pagina(request, 'erro.html', {'mensagem': 'O primeiro administrador só pode ser criado no próprio '
                                                         'computador do servidor.'}, status=403)
    return pagina(request, 'primeiro_acesso.html', {'f': {}})


@app.post('/primeiro-acesso', response_class=HTMLResponse)
def primeiro_acesso_post(request: Request, csrf: str = Form(''), nome: str = Form(''), documento: str = Form(''),
                         email: str = Form(''), senha: str = Form(''), confirma: str = Form('')):
    if usuarios.existe_algum():
        return ir('/login')
    if not _primeiro_acesso_liberado(request):
        return pagina(request, 'erro.html', {'mensagem': 'Acesso negado.'}, status=403)
    f = {'nome': nome, 'documento': documento, 'email': email}
    if not csrf_ok(request, csrf):
        return pagina(request, 'primeiro_acesso.html', {'f': f, 'erros': [ERRO_FORM]}, status=400)
    try:
        if senha != confirma:
            raise ErroCadastro('A confirmação não confere com a senha.')
        u = usuarios.criar(nome, documento, email, senha, 'admin', primeiro=True)
    except ErroCadastro as e:
        return pagina(request, 'primeiro_acesso.html', {'f': f, 'erros': e.msgs}, status=400)
    usuarios.registrar('usuario_criado', u['id'], 'primeiro administrador', ip_de(request))
    return entra(u, ip_de(request))


@app.get('/login', response_class=HTMLResponse)
def login(request: Request, msg: str = ''):
    if not usuarios.existe_algum():
        return ir('/primeiro-acesso')
    if sessao_de(request):
        return ir('/')
    return pagina(request, 'login.html', {'ok': MSGS.get(msg)})


@app.post('/login', response_class=HTMLResponse)
def login_post(request: Request, csrf: str = Form(''), documento: str = Form(''), senha: str = Form('')):
    ip = ip_de(request)
    ctx = {'documento': documento[:20]}
    if not csrf_ok(request, csrf):
        return pagina(request, 'login.html', {**ctx, 'erros': [ERRO_FORM]}, status=400)
    if falhas_ip.excedido(ip):
        return pagina(request, 'login.html', {**ctx, 'erros': ['Muitas tentativas a partir deste computador. '
                                                               'Aguarde alguns minutos.']}, status=429)
    try:
        u = usuarios.autenticar(documento, senha[:256])
    except ErroLogin as e:
        falhas_ip.conta(ip)
        try:
            detalhe = formata_documento(normaliza_documento(documento)[1])
        except ValueError:
            detalhe = 'CPF/CNPJ inválido'
        usuarios.registrar('login_falhou', None, detalhe, ip)
        return pagina(request, 'login.html', {**ctx, 'erros': [str(e)]}, status=401)
    return entra(u, ip)


# ---------- cadastro de teste (link "Testar" da tela de login) ----------
def _txt_limites_cfg(cfg: dict) -> str:
    return _txt_limites({'dias': cfg['dias'], 'max_acessos': cfg['max_acessos'], 'max_downloads': cfg['max_downloads']})


def _tela_testar(request: Request, cfg: dict, status: int = 200, **ctx):
    return pagina(request, 'testar.html', {'f': {}, 'limites': _txt_limites_cfg(cfg), **ctx}, status=status)


@app.get('/testar', response_class=HTMLResponse)
def testar(request: Request):
    if not usuarios.existe_algum():
        return ir('/primeiro-acesso')
    if sessao_de(request):
        return ir('/')
    cfg = usuarios.teste_publico()
    if not cfg['ativo']:
        return pagina(request, 'erro.html', {'mensagem': 'O cadastro de teste não está disponível no momento.'},
                      status=404)
    return _tela_testar(request, cfg)


@app.post('/testar', response_class=HTMLResponse)
def testar_post(request: Request, csrf: str = Form(''), nome: str = Form(''), documento: str = Form(''),
                email: str = Form(''), senha: str = Form(''), confirma: str = Form('')):
    ip = ip_de(request)
    cfg = usuarios.teste_publico()
    if not usuarios.existe_algum() or not cfg['ativo']:
        return pagina(request, 'erro.html', {'mensagem': 'O cadastro de teste não está disponível no momento.'},
                      status=404)
    f = {'nome': nome, 'documento': documento, 'email': email}
    if not csrf_ok(request, csrf):
        return _tela_testar(request, cfg, 400, f=f, erros=[ERRO_FORM])
    if teste_tentativas_ip.excedido(ip) or teste_criados_ip.excedido(ip):
        return _tela_testar(request, cfg, 429, f=f, erros=['Muitos cadastros a partir deste computador. '
                                                          'Tente mais tarde ou fale com o administrador.'])
    teste_tentativas_ip.conta(ip)
    try:
        novo = usuarios.cadastrar_teste(nome, documento, email, senha[:256], confirma[:256])
        u = usuarios.autenticar(documento, senha[:256])  # conta o 1º acesso e começa a contar os dias
    except (ErroCadastro, ErroLogin) as e:
        return _tela_testar(request, cfg, 400, f=f, erros=getattr(e, 'msgs', None) or [str(e)])
    teste_criados_ip.conta(ip)
    usuarios.registrar('usuario_criado', novo['id'], 'cadastro de teste', ip)
    return entra(u, ip)


@app.post('/sair')
def sair(request: Request, csrf: str = Form('')):
    sess = sessao_de(request)
    if sess and csrf_ok(request, csrf, sess):
        usuarios.encerra_sessao(sess[2])
        usuarios.registrar('logout', sess[0]['id'], ip=ip_de(request))
    resp = ir('/login?msg=saiu')
    resp.delete_cookie(COOKIE_SESSAO, path='/')
    return resp


# ---------- recuperação de senha ----------
MSG_RECUPERACAO = ('Se o CPF/CNPJ estiver cadastrado, enviamos um link para o e-mail de recuperação. '
                   'Ele vale por 30 minutos. Confira também a caixa de spam.')


@app.get('/recuperar', response_class=HTMLResponse)
def recuperar(request: Request):
    return pagina(request, 'recuperar.html')


@app.post('/recuperar', response_class=HTMLResponse)
def recuperar_post(request: Request, tarefas: BackgroundTasks, csrf: str = Form(''), documento: str = Form('')):
    ip = ip_de(request)
    if not csrf_ok(request, csrf):
        return pagina(request, 'recuperar.html', {'erros': [ERRO_FORM]}, status=400)
    if recuperacao_ip.excedido(ip):
        return pagina(request, 'recuperar.html', {'erros': ['Muitos pedidos a partir deste computador. '
                                                            'Aguarde e tente mais tarde.']}, status=429)
    recuperacao_ip.conta(ip)
    doc = limpa_documento(documento)[:20]
    if doc and not recuperacao_doc.excedido(doc):
        recuperacao_doc.conta(doc)
        r = usuarios.pedir_recuperacao(documento)
        if r:
            u, token = r
            usuarios.registrar('recuperacao_pedida', u['id'], ip=ip)
            tarefas.add_task(enviar_link, u, token, False)  # envia depois da resposta: o tempo não revela se existe
    # a resposta é sempre a mesma, exista ou não o cadastro
    return pagina(request, 'recuperar.html', {'ok': MSG_RECUPERACAO})


@app.get('/redefinir', response_class=HTMLResponse)
def redefinir(request: Request, token: str = ''):
    return pagina(request, 'redefinir.html', {'alvo': usuarios.usuario_do_link(token), 'token': token})


@app.post('/redefinir', response_class=HTMLResponse)
def redefinir_post(request: Request, tarefas: BackgroundTasks, csrf: str = Form(''), token: str = Form(''),
                   senha: str = Form(''), confirma: str = Form('')):
    alvo = usuarios.usuario_do_link(token)
    if not csrf_ok(request, csrf):
        return pagina(request, 'redefinir.html', {'alvo': alvo, 'token': token, 'erros': [ERRO_FORM]}, status=400)
    try:
        u = usuarios.redefinir_senha(token, senha, confirma)
    except ErroCadastro as e:
        return pagina(request, 'redefinir.html', {'alvo': alvo, 'token': token, 'erros': e.msgs}, status=400)
    usuarios.registrar('senha_redefinida', u['id'], ip=ip_de(request))
    tarefas.add_task(avisa_troca, u, 'A senha da sua conta foi definida')
    resp = ir('/login?msg=senha_redefinida')
    resp.delete_cookie(COOKIE_SESSAO, path='/')
    return resp


# ---------- minha conta ----------
@app.get('/conta', response_class=HTMLResponse)
def conta(request: Request):
    sess = sessao_de(request)
    if not sess:
        return ir('/login')
    return pagina(request, 'conta.html', sess=sess)


@app.post('/conta', response_class=HTMLResponse)
def conta_post(request: Request, tarefas: BackgroundTasks, csrf: str = Form(''), acao: str = Form(''),
               atual: str = Form(''), senha: str = Form(''), confirma: str = Form(''), email: str = Form('')):
    sess = sessao_de(request)
    if not sess:
        return ir('/login')
    if not csrf_ok(request, csrf, sess):
        return pagina(request, 'conta.html', {'erros': [ERRO_FORM]}, sess=sess, status=400)
    u = sess[0]
    try:
        if acao == 'senha':
            usuarios.trocar_senha(u['id'], atual, senha, confirma, manter_token=sess[2])
            usuarios.registrar('senha_trocada', u['id'], ip=ip_de(request))
            tarefas.add_task(avisa_troca, u, 'A senha da sua conta foi trocada')
            ok = 'Senha trocada. A conta foi encerrada nos outros computadores.'
        elif acao == 'email':
            novo = usuarios.atualizar_email(u['id'], atual, email)
            usuarios.registrar('email_trocado', u['id'], ip=ip_de(request))
            if novo['email'] != u['email']:
                tarefas.add_task(avisa_troca, u, f'O e-mail de recuperação foi trocado para {novo["email"]}', u['email'])
            ok = 'E-mail de recuperação atualizado.'
        else:
            raise ErroCadastro('Ação inválida.')
    except ErroCadastro as e:
        return pagina(request, 'conta.html', {'erros': e.msgs}, sess=sess, status=400)
    return pagina(request, 'conta.html', {'ok': ok}, sess=sessao_de(request))


# ---------- usuários (administrador) ----------
EVENTOS = {'login': 'Entrou', 'logout': 'Saiu', 'login_falhou': 'Senha errada', 'conta_bloqueada': 'Conta bloqueada',
           'recuperacao_pedida': 'Pediu recuperação', 'senha_redefinida': 'Definiu senha pelo link',
           'senha_trocada': 'Trocou a senha', 'email_trocado': 'Trocou o e-mail', 'usuario_criado': 'Usuário criado',
           'usuario_alterado': 'Usuário alterado', 'link_enviado': 'Link de senha enviado',
           'planilha': 'Baixou a escala', 'teste_alterado': 'Limites de teste alterados'}


def _admin(request: Request):
    sess = sessao_de(request)
    if not sess:
        return None, ir('/login')
    if sess[0]['papel'] != 'admin':
        return None, pagina(request, 'erro.html', {'mensagem': 'Só o administrador gerencia usuários.'}, sess=sess,
                            status=403)
    return sess, None


def _tela_usuarios(request, sess, status=200, **ctx):
    eventos = usuarios.eventos(40)
    for e in eventos:
        e['quando_fmt'] = datetime.fromtimestamp(e['quando']).strftime('%d/%m/%Y %H:%M')
        e['tipo_txt'] = EVENTOS.get(e['tipo'], e['tipo'])
    return pagina(request, 'usuarios.html', {'f': {}, 'lista': usuarios.listar(), 'papeis': PAPEIS, 'agora': time.time(),
                                             'eventos': eventos, 'smtp': correio.configurado,
                                             'cfg': usuarios.teste_publico(), **ctx},
                  sess=sess, status=status)


def _msg_envio(enviado: bool, email: str) -> str:
    return (f'Link enviado para {email}.' if enviado else
            f'O e-mail para {email} não foi enviado (SMTP não configurado ou com erro): '
            f'a mensagem com o link foi gravada em dados/emails no servidor.')


@app.get('/usuarios', response_class=HTMLResponse)
def usuarios_pag(request: Request):
    sess, desvio = _admin(request)
    return desvio or _tela_usuarios(request, sess)


@app.post('/usuarios', response_class=HTMLResponse)
def usuarios_criar(request: Request, csrf: str = Form(''), nome: str = Form(''), documento: str = Form(''),
                   email: str = Form(''), papel: str = Form('consulta'), senha: str = Form(''),
                   confirma: str = Form(''), teste: str = Form(''), dias: str = Form(''),
                   max_acessos: str = Form(''), max_downloads: str = Form('')):
    sess, desvio = _admin(request)
    if desvio:
        return desvio
    f = {'nome': nome, 'documento': documento, 'email': email, 'papel': papel, 'teste': teste == '1',
         'dias': dias, 'max_acessos': max_acessos, 'max_downloads': max_downloads}
    if not csrf_ok(request, csrf, sess):
        return _tela_usuarios(request, sess, 400, f=f, erros=[ERRO_FORM])
    try:
        if senha and senha != confirma:
            raise ErroCadastro('A confirmação não confere com a senha.')
        limites = {'dias': dias, 'max_acessos': max_acessos, 'max_downloads': max_downloads} if teste == '1' else None
        u = usuarios.criar(nome, documento, email, senha or None, papel, teste=limites)
    except ErroCadastro as e:
        return _tela_usuarios(request, sess, 400, f=f, erros=e.msgs)
    usuarios.registrar('usuario_criado', u['id'], f'por {sess[0]["nome"]}' + (' (teste)' if u['teste'] else ''),
                       ip_de(request))
    ok = f'Usuário {u["nome"]} ({u["documento_fmt"]}) cadastrado como {u["papel_txt"]}.'
    if u['teste']:
        ok += ' Teste: ' + _txt_limites(u) + '.'
    if not senha:
        ok += ' ' + _msg_envio(enviar_link(u, usuarios.criar_link(u['id'], CONVITE), True), u['email'])
    return _tela_usuarios(request, sess, ok=ok)


@app.post('/usuarios/{uid}', response_class=HTMLResponse)
def usuarios_alterar(request: Request, uid: int, csrf: str = Form(''), nome: str = Form(''), email: str = Form(''),
                     papel: str = Form(''), ativo: str = Form('')):
    sess, desvio = _admin(request)
    if desvio:
        return desvio
    if not csrf_ok(request, csrf, sess):
        return _tela_usuarios(request, sess, 400, erros=[ERRO_FORM])
    try:
        u = usuarios.atualizar(uid, nome=nome, email=email, papel=papel, ativo=ativo == '1', por=sess[0]['id'])
    except ErroCadastro as e:
        return _tela_usuarios(request, sess, 400, erros=e.msgs)
    usuarios.registrar('usuario_alterado', uid, f'por {sess[0]["nome"]}: {u["papel_txt"]}, '
                                                f'{"ativo" if u["ativo"] else "desativado"}', ip_de(request))
    return _tela_usuarios(request, sess, ok=f'Usuário {u["nome"]} atualizado.')


def _txt_limites(u: dict) -> str:
    partes = []
    if u['dias']:
        partes.append(f'{u["dias"]} dia(s) a partir do 1º acesso')
    if u['max_acessos']:
        partes.append(f'{u["max_acessos"]} acesso(s)')
    if u['max_downloads']:
        partes.append(f'{u["max_downloads"]} escala(s) baixada(s)')
    return ', '.join(partes)


@app.post('/configuracao/teste', response_class=HTMLResponse)
def configuracao_teste(request: Request, csrf: str = Form(''), ativo: str = Form(''), dias: str = Form(''),
                       max_acessos: str = Form(''), max_downloads: str = Form(''), papel: str = Form('editor')):
    sess, desvio = _admin(request)
    if desvio:
        return desvio
    if not csrf_ok(request, csrf, sess):
        return _tela_usuarios(request, sess, 400, erros=[ERRO_FORM])
    try:
        cfg = usuarios.definir_teste_publico(ativo == '1', dias, max_acessos, max_downloads, papel)
    except ErroCadastro as e:
        form = {'ativo': ativo == '1', 'dias': dias, 'max_acessos': max_acessos, 'max_downloads': max_downloads,
                'papel': papel}
        return _tela_usuarios(request, sess, 400, erros=e.msgs, cfg=form)
    usuarios.registrar('teste_alterado', None, f'por {sess[0]["nome"]}: cadastro de teste '
                                               f'{"ligado" if cfg["ativo"] else "desligado"}', ip_de(request))
    return _tela_usuarios(request, sess, ok='Cadastro de teste da tela de login ' +
                          (f'ligado: {_txt_limites_cfg(cfg)}.' if cfg['ativo'] else 'desligado.'))


@app.post('/usuarios/{uid}/teste', response_class=HTMLResponse)
def usuarios_teste(request: Request, uid: int, csrf: str = Form(''), acao: str = Form('salvar'),
                   dias: str = Form(''), max_acessos: str = Form(''), max_downloads: str = Form('')):
    sess, desvio = _admin(request)
    if desvio:
        return desvio
    if not csrf_ok(request, csrf, sess):
        return _tela_usuarios(request, sess, 400, erros=[ERRO_FORM])
    try:
        u = usuarios.definir_teste(uid, acao, {'dias': dias, 'max_acessos': max_acessos, 'max_downloads': max_downloads})
    except ErroCadastro as e:
        return _tela_usuarios(request, sess, 400, erros=e.msgs)
    if acao == 'remover':
        ok = f'{u["nome"]} agora é um usuário comum, sem limites.'
    elif acao == 'zerar':
        ok = f'Uso de {u["nome"]} zerado: os acessos, as escalas e os dias começam de novo.'
    else:
        ok = f'Limites de {u["nome"]} atualizados: {_txt_limites(u)}.'
    usuarios.registrar('teste_alterado', uid, f'por {sess[0]["nome"]}: {acao}', ip_de(request))
    return _tela_usuarios(request, sess, ok=ok)


@app.post('/usuarios/{uid}/link', response_class=HTMLResponse)
def usuarios_link(request: Request, uid: int, csrf: str = Form('')):
    sess, desvio = _admin(request)
    if desvio:
        return desvio
    u = usuarios.obter(uid)
    if not csrf_ok(request, csrf, sess) or not u:
        return _tela_usuarios(request, sess, 400, erros=[ERRO_FORM if u else 'Usuário não encontrado.'])
    if not u['ativo']:
        return _tela_usuarios(request, sess, 400, erros=['Ative o usuário antes de enviar o link.'])
    enviado = enviar_link(u, usuarios.criar_link(uid, CONVITE), False)
    usuarios.registrar('link_enviado', uid, f'por {sess[0]["nome"]}', ip_de(request))
    return _tela_usuarios(request, sess, ok=_msg_envio(enviado, u['email']))


# ---------- API da escala ----------
def _sessao_api(request: Request):
    sess = sessao_de(request)
    return sess, (None if sess else JSONResponse({'erro': 'Sessão expirada.'}, status_code=401))


@app.post('/api/acao')
def acao(request: Request, corpo: dict = Body(...)):
    sess, erro = _sessao_api(request)
    if erro:
        return erro
    if not iguais(request.headers.get('X-CSRF-Token', ''), sess[1]):
        return JSONResponse({'erro': 'Token de segurança inválido. Recarregue a página.'}, status_code=403)
    with trava:
        try:
            return _renderiza(estado.executar(corpo, papel=sess[0]['papel']))
        except (KeyError, ValueError, IndexError, TypeError) as e:
            return JSONResponse({'erro': f'Ação inválida: {e}'}, status_code=400)


@app.get('/api/versao')
def versao(request: Request):
    _, erro = _sessao_api(request)
    return erro or {'versao': estado.versao}


@app.get('/api/planilha')
def planilha(request: Request, ano: int, mes: int):
    sess, erro = _sessao_api(request)
    if erro:
        return erro
    if not (1900 <= ano <= 2200 and 0 <= mes <= 11):
        return JSONResponse({'erro': 'Mês inválido.'}, status_code=400)
    uid = sess[0]['id']
    if not usuarios.consome_download(uid):  # limite de escalas do usuário de teste
        return JSONResponse({'erro': 'Você já baixou todas as escalas permitidas no seu teste. '
                                     'Fale com o administrador.'}, status_code=403)
    try:
        with trava:
            if (ano, mes) != (estado.ano, estado.mes):
                estado.ano, estado.mes = ano, mes
                estado.novo_mes()
            nome, dados = gerar_planilha(estado)
    except Exception:
        usuarios.devolve_download(uid)
        raise
    usuarios.registrar('planilha', uid, f'{mes + 1:02d}/{ano}', ip_de(request))
    headers = {'Content-Disposition': f"attachment; filename*=UTF-8''{quote(nome)}"}
    atual = usuarios.obter(uid)
    if atual and atual['teste'] and atual['downloads_restantes'] is not None:
        headers['X-Escalas-Restantes'] = str(atual['downloads_restantes'])
    return Response(dados, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers=headers)


def _html(nome: str, **ctx) -> str:
    return templates.get_template(nome).render(**ctx)


def _renderiza(r: dict) -> dict:
    """Troca os modelos de tela pelos trechos de HTML que o navegador coloca na página."""
    if 'emps' not in r:
        return r
    r['emps_html'] = _html('_funcionarios.html', emps=r.pop('emps'))
    r['grade_html'] = _html('_escala.html', grade=r.pop('grade'))
    r['avisos_html'] = _html('_avisos.html', avisos=r.pop('avisos'))
    hist = r.pop('hist')
    r['hist'] = None if hist is None else {'titulo': hist['titulo'], 'sub': hist['sub'],
                                           'html': _html('_historico.html', hist=hist)}
    return r


if __name__ == '__main__':
    import uvicorn

    uvicorn.run(app, host=HOST, port=PORT)
