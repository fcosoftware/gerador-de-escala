"""Servidor web do Gerador de Escala de Folga.

Uso local:  python app.py   (http://127.0.0.1:8000)
Hospedagem: uvicorn app:app --host 0.0.0.0 --port $PORT --workers 1 --proxy-headers

Variáveis de ambiente:
  ESCALA_DATABASE_URL / DATABASE_URL   PostgreSQL (obrigatório em produção)
  ESCALA_DB                            SQLite local se não houver URL (padrão: dados/escala.db)
  ESCALA_HOST / ESCALA_PORT / PORT     PORT é o padrão de Railway/Render/Fly
  ESCALA_URL                           URL pública (https://…); liga cookie Secure e HSTS
  ESCALA_PRIMEIRO_ACESSO_REMOTO=1      cria o 1º admin fora do localhost (necessário no host; DESLIGUE depois)
  ESCALA_PROXY=1                       confia em X-Forwarded-* (padrão se ESCALA_URL for https)
  ESCALA_PROXY_IPS                     IPs do reverse proxy (padrão 127.0.0.1,::1); use * só se o edge reescreve XFF
  SMTP_HOST, SMTP_PORT, SMTP_USUARIO, SMTP_SENHA, SMTP_REMETENTE
"""
from __future__ import annotations

import logging
import os
import re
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

from jinja2 import select_autoescape

from escala.ambiente import carrega_env, grava_env
from escala.armazenamento import Armazenamento
from escala.correio import Correio
from escala.db import eh_postgres
from escala.estado import Escala
from escala.planilha import gerar_planilha
from escala.protecao import ProtecaoHTTP, conferir_ambiente
from escala.seguranca import (formata_documento, iguais, limpa_documento, normaliza_documento, normaliza_email,
                              novo_token)
from escala.usuarios import (CONVITE, ERRO_LOGIN, PAPEIS, RECUPERACAO, SESSAO_MAX, ErroCadastro, ErroLogin,
                             Usuarios)

BASE = Path(__file__).resolve().parent
ENV_ARQ = Path(os.environ.get('ESCALA_ENV') or BASE / '.env')
ENV_CARREGADO = carrega_env(ENV_ARQ)  # configuração local (e-mail etc.); o ambiente do sistema tem prioridade
DADOS = BASE / 'dados'
DADOS.mkdir(parents=True, exist_ok=True)
DB_URL = (os.environ.get('ESCALA_DATABASE_URL') or os.environ.get('DATABASE_URL') or '').strip()
DB = DB_URL or str(Path(os.environ.get('ESCALA_DB', DADOS / 'escala.db')))
# PaaS (Railway/Render) injeta PORT; ESCALA_* vale localmente
PORT = int(os.environ.get('PORT') or os.environ.get('ESCALA_PORT') or '8000')
_host_padrao = '0.0.0.0' if os.environ.get('PORT') else '127.0.0.1'
HOST = os.environ.get('ESCALA_HOST') or _host_padrao
URL_BASE = (os.environ.get('ESCALA_URL') or f'http://{HOST}:{PORT}').rstrip('/')
SEGURO = URL_BASE.startswith('https://')
# Prefixo de caminho (ex.: /gerador_de_escala): o proxy remove-o antes do app; aqui só o devolvemos nas URLs geradas
PREFIXO = '/' + (os.environ.get('ESCALA_PREFIXO') or '').strip('/') if (os.environ.get('ESCALA_PREFIXO') or '').strip('/') else ''
COOKIE_SESSAO, COOKIE_CSRF = 'escala_sessao', 'escala_csrf'
LOCAIS = {'127.0.0.1', '::1', 'localhost'}

logging.basicConfig(level=logging.INFO, format='%(levelname)s:     %(name)s: %(message)s')
log = logging.getLogger('escala')

# docs/openapi desligados = sem superfície de debug em produção
app = FastAPI(title='Gerador de Escala de Folga', docs_url=None, redoc_url=None, openapi_url=None)


def _proxy_confiaveis():
    """Quem pode forjar X-Forwarded-*. '*' só com edge que reescreve o header; padrão = proxy local."""
    raw = (os.environ.get('ESCALA_PROXY_IPS') or '').strip()
    if raw == '*':
        return '*'
    if raw:
        return [p.strip() for p in raw.split(',') if p.strip()]
    return ['127.0.0.1', '::1', 'localhost']


# atrás de HTTPS do provedor: usa X-Forwarded-Proto/For para cookies Secure e IP real
_usar_proxy = os.environ.get('ESCALA_PROXY', '1' if SEGURO else '0') == '1'
if _usar_proxy:
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    _hosts = _proxy_confiaveis()
    if _hosts == '*':
        log.warning('ESCALA_PROXY_IPS=*: qualquer cliente pode forjar X-Forwarded-For. '
                    'Use só atrás de um proxy que reescreva o header.')
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=_hosts)
# CORS: não adicionamos CORSMiddleware — APIs só same-origin (browser → este host)
app.mount('/static', StaticFiles(directory=BASE / 'static'), name='static')
templates = Jinja2Templates(directory=BASE / 'templates')
templates.env.globals['P'] = PREFIXO
templates.env.autoescape = select_autoescape(enabled_extensions=('html', 'htm', 'xml'), default_for_string=True)

store = Armazenamento(DB)
usuarios = Usuarios(DB)
# escala antiga (chave global) passa para o 1º usuário; cada conta nova tem a própria equipe
_primeiro = usuarios._um('SELECT id FROM usuarios ORDER BY id LIMIT 1')
if _primeiro and store.migrar_escala_para(_primeiro['id']):
    log.info('Escala legada migrada para o usuário id=%s', _primeiro['id'])
_estados: dict[int, Escala] = {}  # uma Escala por usuário (equipe própria)


def estado_de(sess) -> Escala:
    """Cada usuário acessa a própria escala, vazia no 1º uso, pronta para cadastrar a equipe."""
    uid = sess[0]['id']
    esc = _estados.get(uid)
    if esc is None:
        esc = Escala(store.com_prefixo(f'u{uid}:'), iniciar_vazio=True)
        _estados[uid] = esc
    return esc


# com SQLite, e-mails ficam ao lado do .db (testes usam pasta temp); com Postgres, em dados/emails
EMAILS_DIR = (DADOS if eh_postgres(DB) else Path(DB).parent) / 'emails'
correio = Correio(EMAILS_DIR)
if eh_postgres(DB):
    log.info('Banco: PostgreSQL')
else:
    log.info('Banco: SQLite (%s)', DB)
if correio.configurado:
    log.info('E-mail: enviando por %s:%s como %s', correio.host, correio.porta, correio.remetente)
else:
    log.warning('E-mail NÃO configurado: os e-mails não saem, ficam em dados/emails. '
                'Copie .env.example para .env, preencha o SMTP e reinicie.')
_travas: dict[int, threading.Lock] = {}
_travas_gate = threading.Lock()


def trava_de(uid: int) -> threading.Lock:
    """Uma ação por vez por usuário (não bloqueia os outros)."""
    with _travas_gate:
        lock = _travas.get(uid)
        if lock is None:
            lock = threading.Lock()
            _travas[uid] = lock
        return lock


def _registrar_suspeita(tipo: str, detalhe: str, ip: str) -> None:
    usuarios.registrar(tipo, None, detalhe[:200], ip)


app.add_middleware(ProtecaoHTTP, forcar_https=SEGURO, on_suspeita=_registrar_suspeita)

for _aviso in conferir_ambiente(seguro=SEGURO, host=HOST, db_postgres=eh_postgres(DB),
                                smtp=correio.configurado,
                                primeiro_remoto=os.environ.get('ESCALA_PRIMEIRO_ACESSO_REMOTO') == '1'):
    if _aviso.startswith('Ambiente local'):
        log.info('Config: %s', _aviso)
    else:
        log.warning('Config: %s', _aviso)

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; connect-src 'self'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")


@app.middleware('http')
async def cabecalhos_seguranca(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('X-Frame-Options', 'DENY')
    resp.headers.setdefault('Referrer-Policy', 'same-origin')
    resp.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
    resp.headers.setdefault('Cross-Origin-Opener-Policy', 'same-origin')
    resp.headers.setdefault('X-Permitted-Cross-Domain-Policies', 'none')
    resp.headers.setdefault('Content-Security-Policy', CSP)
    if request.url.path.startswith('/static/js/') or request.url.path.startswith('/static/css/'):
        resp.headers['Cache-Control'] = 'no-store'  # JS/CSS mudam com frequência: evita botão Salvar “morto” por cache
    elif not request.url.path.startswith('/static/'):
        resp.headers.setdefault('Cache-Control', 'no-store')
    if SEGURO:
        resp.headers.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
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


falhas_ip = Limitador(10, 15 * 60)      # senhas erradas por IP (força bruta)
falhas_doc = Limitador(8, 15 * 60)      # senhas erradas por CPF/CNPJ (credential stuffing)
recuperacao_ip = Limitador(5, 3600)     # pedidos de recuperação por IP
recuperacao_doc = Limitador(3, 3600)    # e-mails de recuperação por CPF/CNPJ
teste_tentativas_ip = Limitador(15, 3600)   # envios do formulário "Testar" por IP
teste_criados_ip = Limitador(3, 24 * 3600)  # cadastros de teste concluídos por IP


# ---------- sessão, CSRF e páginas ----------
def ip_de(request: Request) -> str:
    return request.client.host if request.client else ''


def _cookie_flags(**extra):
    """Flags dos cookies de autenticação: HttpOnly, SameSite, Secure em HTTPS."""
    return {'httponly': True, 'samesite': 'lax', 'secure': SEGURO, 'path': '/', **extra}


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
    # versão do JS/CSS pela data do arquivo: força o navegador a pegar o app.js novo (Salvar escala etc.)
    try:
        js_ver = int((BASE / 'static' / 'js' / 'app.js').stat().st_mtime)
    except OSError:
        js_ver = 1
    resp = templates.TemplateResponse(request, nome, {'csrf': csrf, 'usuario': sess[0] if sess else None,
                                                      'js_ver': js_ver, **extra, **(ctx or {})}, status_code=status)
    if novo:
        resp.set_cookie(COOKIE_CSRF, novo, httponly=True, samesite='strict', secure=SEGURO, path='/')
    return resp


def csrf_ok(request: Request, enviado: str, sess=None) -> bool:
    ok = iguais(enviado, sess[1] if sess else request.cookies.get(COOKIE_CSRF, ''))
    if not ok:
        _registrar_suspeita('csrf_falhou', request.url.path, ip_de(request))
    return ok


def ir(url: str) -> RedirectResponse:
    return RedirectResponse(PREFIXO + url, status_code=303)


def entra(u: dict, ip: str) -> RedirectResponse:
    """Login: sessão nova (única), cookie HttpOnly e remove CSRF anônimo (evita fixação)."""
    token = usuarios.criar_sessao(u['id'], ip)
    usuarios.registrar('login', u['id'], ip=ip)
    resp = ir('/')
    resp.set_cookie(COOKIE_SESSAO, token, max_age=SESSAO_MAX, **_cookie_flags())
    resp.delete_cookie(COOKIE_CSRF, path='/', secure=SEGURO, httponly=True, samesite='strict')
    return resp


ERRO_FORM = 'O formulário expirou. Tente de novo.'
MSGS = {'saiu': 'Você saiu do sistema.', 'senha_redefinida': 'Senha definida. Entre com a nova senha.',
        'expirou': 'Sua sessão expirou. Entre de novo.'}


def enviar_link(u: dict, token: str, convite: bool) -> tuple[bool, str]:
    """Envia o link de senha. Devolve (enviado, link) — se o e-mail falhar, o link ainda serve para o admin copiar."""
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
    enviado = correio.enviar(u['email'], assunto, texto)
    if not enviado:  # sem SMTP: o admin vê o link na tela; NUNCA logar o token
        log.warning('Link de senha para %s não enviado por e-mail (SMTP ausente/falhou: %s). '
                    'Configure em Usuários → E-mail (envio).',
                    u['documento_fmt'], correio.ultimo_erro or 'desconhecido')
    return enviado, link


def _enviar_recuperacao_bg(u: dict, token: str, ip: str) -> None:
    """Background: envia recuperação e registra se o SMTP entregou ou falhou (sem expor o token)."""
    try:
        enviado, _ = enviar_link(u, token, False)
        detalhe = 'e-mail enviado' if enviado else f'e-mail NÃO enviado: {correio.ultimo_erro or "SMTP"}'
        usuarios.registrar('recuperacao_email', u['id'], detalhe[:200], ip)
    except Exception:
        log.exception('Falha ao enviar recuperação para uid=%s', u.get('id'))
        try:
            usuarios.registrar('recuperacao_email', u.get('id'), 'erro interno no envio', ip)
        except Exception:
            pass


def avisa_troca(u: dict, o_que: str, para: str | None = None) -> None:
    correio.enviar(para or u['email'], 'Alteração na sua conta – Gerador de Escala de Folga',
                   f'Olá, {u["nome"]}.\n\n{o_que} em {datetime.now():%d/%m/%Y %H:%M}.\n'
                   f'Se não foi você, use "Esqueci minha senha" em {URL_BASE}/recuperar e avise o administrador.\n')


@app.get('/health')
@app.get('/saude')
def health():
    """Sonda de hospedagem (Docker/Railway/Render): processo no ar e banco alcançável."""
    try:
        usuarios._um('SELECT 1 AS x')
        return {'ok': True, 'banco': 'postgres' if eh_postgres(DB) else 'sqlite'}
    except Exception:
        log.exception('health falhou')
        return JSONResponse({'ok': False, 'erro': 'banco'}, status_code=503)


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
    doc_chave = limpa_documento(documento)[:20] or ip
    if not csrf_ok(request, csrf):
        return pagina(request, 'login.html', {**ctx, 'erros': [ERRO_FORM]}, status=400)
    if falhas_ip.excedido(ip) or falhas_doc.excedido(doc_chave):
        return pagina(request, 'login.html', {**ctx, 'erros': ['Muitas tentativas de login. '
                                                               'Aguarde alguns minutos ou use "Esqueci minha senha".']},
                      status=429)
    try:
        u = usuarios.autenticar(documento, senha[:256])
    except ErroLogin as e:
        # só força bruta (senha/documento) conta no rate limit — não o fim do teste
        if str(e) == ERRO_LOGIN or str(e).startswith('Muitas tentativas erradas'):
            falhas_ip.conta(ip)
            falhas_doc.conta(doc_chave)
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
    resp.delete_cookie(COOKIE_SESSAO, **_cookie_flags())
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
            # depois da resposta: tempo igual exista ou não o cadastro; registra sucesso/falha do SMTP
            tarefas.add_task(_enviar_recuperacao_bg, u, token, ip)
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
    resp.delete_cookie(COOKIE_SESSAO, **_cookie_flags())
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
           'recuperacao_pedida': 'Pediu recuperação', 'recuperacao_email': 'E-mail de recuperação',
           'senha_redefinida': 'Definiu senha pelo link',
           'senha_trocada': 'Trocou a senha', 'email_trocado': 'Trocou o e-mail', 'usuario_criado': 'Usuário criado',
           'usuario_alterado': 'Usuário alterado', 'usuario_removido': 'Usuário removido',
           'link_enviado': 'Link de senha enviado',
           'planilha': 'Baixou a escala', 'teste_alterado': 'Limites de teste alterados',
           'email_teste': 'E-mail de teste', 'email_config': 'Configuração de e-mail',
           'acesso_negado': 'Acesso admin negado', 'csrf_falhou': 'CSRF inválido',
           'rate_limit': 'Rate limit', 'path_bloqueado': 'Path bloqueado', 'corpo_grande': 'Corpo grande'}


def _admin(request: Request):
    sess = sessao_de(request)
    if not sess:
        return None, ir('/login')
    if sess[0]['papel'] != 'admin':
        _registrar_suspeita('acesso_negado', f'{request.url.path} por {sess[0]["documento_fmt"]}', ip_de(request))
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
                                             'smtp_info': {'host': correio.host, 'porta': correio.porta,
                                                           'remetente': correio.remetente,
                                                           'erro': correio.ultimo_erro, 'url': URL_BASE},
                                             'smtp_form': {'host': correio.host, 'porta': correio.porta,
                                                           'usuario': correio.usuario,
                                                           'remetente': os.environ.get('SMTP_REMETENTE', ''),
                                                           'tem_senha': bool(correio.senha)},
                                             'cfg': usuarios.teste_publico(), **ctx},
                  sess=sess, status=status)


def _msg_envio(enviado: bool, email: str, link: str = '') -> str:
    if enviado:
        return f'Link enviado para {email}.'
    motivo = correio.ultimo_erro or 'envio de e-mail não configurado'
    msg = (f'O e-mail para {email} não foi enviado ({motivo}). '
           f'Configure o SMTP em Usuários → E-mail (envio).')
    if link:
        msg += f' Enquanto isso, copie e envie este link: {link}'
    return msg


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
        enviado, link = enviar_link(u, usuarios.criar_link(u['id'], CONVITE), True)
        ok += ' ' + _msg_envio(enviado, u['email'], link)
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


@app.post('/usuarios/{uid}/remover', response_class=HTMLResponse)
def usuarios_remover(request: Request, uid: int, csrf: str = Form('')):
    sess, desvio = _admin(request)
    if desvio:
        return desvio
    if not csrf_ok(request, csrf, sess):
        return _tela_usuarios(request, sess, 400, erros=[ERRO_FORM])
    try:
        u = usuarios.remover(uid, por=sess[0]['id'])
    except ErroCadastro as e:
        return _tela_usuarios(request, sess, 400, erros=e.msgs)
    # escala e cache desse usuário
    store.apaga_prefixo(f'u{uid}:')
    _estados.pop(uid, None)
    usuarios.registrar('usuario_removido', None, f'{u["nome"]} ({u["documento_fmt"]}) por {sess[0]["nome"]}',
                       ip_de(request))
    return _tela_usuarios(request, sess, ok=f'Usuário {u["nome"]} ({u["documento_fmt"]}) removido.')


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


CHAVES_SMTP = ('SMTP_HOST', 'SMTP_PORT', 'SMTP_USUARIO', 'SMTP_SENHA', 'SMTP_REMETENTE')
HOST_OK = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$')


@app.post('/configuracao/email', response_class=HTMLResponse)
def configuracao_email(request: Request, csrf: str = Form(''), acao: str = Form('salvar'), host: str = Form(''),
                       porta: str = Form('587'), usuario: str = Form(''), senha: str = Form(''),
                       remetente: str = Form('')):
    global correio
    sess, desvio = _admin(request)
    if desvio:
        return desvio
    if not csrf_ok(request, csrf, sess):
        return _tela_usuarios(request, sess, 400, erros=[ERRO_FORM])
    host, usuario, remetente, porta = host.strip(), usuario.strip(), remetente.strip(), porta.strip()
    if acao == 'remover':
        novos = dict.fromkeys(CHAVES_SMTP, '')
    else:
        form = {'host': host, 'porta': porta, 'usuario': usuario, 'remetente': remetente,
                'tem_senha': bool(senha or correio.senha)}
        erros = []
        if not HOST_OK.match(host):
            erros.append('Informe o servidor de e-mail (SMTP), por exemplo smtp.gmail.com.')
        if not (porta.isdigit() and 1 <= int(porta) <= 65535):
            erros.append('A porta deve ser um número, normalmente 587 (STARTTLS) ou 465 (SSL).')
        if not usuario or len(usuario) > 254:
            erros.append('Informe o usuário (e-mail de envio), por exemplo seu Gmail.')
        if len(senha) > 200:
            erros.append('A senha do e-mail é longa demais.')
        if not senha and not correio.senha:
            erros.append('Informe a senha de app do e-mail (no Gmail não use a senha normal da conta).')
        if not usuario and senha:
            erros.append('Informe o usuário (e-mail de envio) junto com a senha.')
        if remetente:
            try:
                remetente = normaliza_email(remetente)
            except ValueError:
                erros.append('O remetente precisa ser um e-mail válido (ou deixe em branco).')
        if erros:
            return _tela_usuarios(request, sess, 400, erros=erros, smtp_form=form)
        novos = {'SMTP_HOST': host, 'SMTP_PORT': porta, 'SMTP_USUARIO': usuario,
                 'SMTP_SENHA': senha or (correio.senha if usuario else ''), 'SMTP_REMETENTE': remetente}
    try:
        grava_env(ENV_ARQ, novos)
    except (OSError, ValueError):
        log.exception('Não foi possível gravar %s', ENV_ARQ)
        return _tela_usuarios(request, sess, 500, erros=['Não foi possível gravar o arquivo .env no servidor. '
                                                         'Confira a permissão da pasta do sistema.'])
    for k, v in novos.items():  # vale já, sem reiniciar
        if v:
            os.environ[k] = v
        else:
            os.environ.pop(k, None)
    correio = Correio(EMAILS_DIR)
    usuarios.registrar('email_config', sess[0]['id'], 'configuração de e-mail ' +
                       ('removida' if acao == 'remover' else f'salva ({host}:{porta})'), ip_de(request))
    if acao == 'remover':
        return _tela_usuarios(request, sess, ok='Configuração de e-mail removida.')
    return _tela_usuarios(request, sess, ok='Configuração de e-mail salva e já em uso. '
                                            'Clique em "Enviar e-mail de teste" para conferir.')


@app.post('/configuracao/email-teste', response_class=HTMLResponse)
def configuracao_email_teste(request: Request, csrf: str = Form(''), para: str = Form('')):
    sess, desvio = _admin(request)
    if desvio:
        return desvio
    if not csrf_ok(request, csrf, sess):
        return _tela_usuarios(request, sess, 400, erros=[ERRO_FORM])
    try:
        para = normaliza_email(para or sess[0]['email'])
    except ValueError:
        return _tela_usuarios(request, sess, 400, erros=['Informe um e-mail válido para o teste.'])
    enviado = correio.enviar(para, 'Teste de e-mail – Gerador de Escala de Folga',
                             f'Este é um e-mail de teste do Gerador de Escala de Folga, enviado em '
                             f'{datetime.now():%d/%m/%Y %H:%M}.\nSe você recebeu, o envio de e-mail está funcionando.\n')
    usuarios.registrar('email_teste', sess[0]['id'], f'para {para}: {"enviado" if enviado else "falhou"}', ip_de(request))
    if enviado:
        return _tela_usuarios(request, sess, ok=f'E-mail de teste enviado para {para}. Confira também a caixa de spam.')
    return _tela_usuarios(request, sess, 502, erros=[f'Não foi possível enviar o e-mail de teste para {para}: '
                                                     f'{correio.ultimo_erro}.'])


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
    elif acao == 'renovar':
        ok = (f'Acesso de {u["nome"]} renovado: {_txt_limites(u)}. '
              f'Os acessos, as escalas e os dias começam de novo — a pessoa já pode entrar.')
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
    enviado, link = enviar_link(u, usuarios.criar_link(uid, CONVITE), False)
    usuarios.registrar('link_enviado', uid, f'por {sess[0]["nome"]}', ip_de(request))
    return _tela_usuarios(request, sess, ok=_msg_envio(enviado, u['email'], link))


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
        _registrar_suspeita('csrf_falhou', '/api/acao', ip_de(request))
        return JSONResponse({'erro': 'Token de segurança inválido. Recarregue a página.'}, status_code=403)
    with trava_de(sess[0]['id']):
        try:
            return _renderiza(estado_de(sess).executar(corpo, papel=sess[0]['papel']))
        except (KeyError, ValueError, IndexError, TypeError) as e:
            log.warning('Ação inválida uid=%s: %s', sess[0]['id'], e)
            return JSONResponse({'erro': 'Ação inválida.'}, status_code=400)


@app.get('/api/versao')
def versao(request: Request):
    sess, erro = _sessao_api(request)
    return erro or {'versao': estado_de(sess).versao}


@app.post('/api/planilha')
def planilha(request: Request, ano: int = Body(...), mes: int = Body(...)):
    """Download via POST + CSRF (GET não altera cota / evita CSRF por navegação)."""
    sess, erro = _sessao_api(request)
    if erro:
        return erro
    if not iguais(request.headers.get('X-CSRF-Token', ''), sess[1]):
        _registrar_suspeita('csrf_falhou', '/api/planilha', ip_de(request))
        return JSONResponse({'erro': 'Token de segurança inválido. Recarregue a página.'}, status_code=403)
    if not (1900 <= ano <= 2200 and 0 <= mes <= 11):
        return JSONResponse({'erro': 'Mês inválido.'}, status_code=400)
    uid = sess[0]['id']
    if not usuarios.consome_download(uid):  # limite de escalas do usuário de teste
        return JSONResponse({'erro': 'Você já baixou todas as escalas permitidas no seu teste. '
                                     'Fale com o administrador.'}, status_code=403)
    try:
        with trava_de(uid):
            esc = estado_de(sess)
            # gera a planilha do mês pedido sem perder férias/equipe da tela (só troca o mês temporariamente)
            a0, m0 = esc.ano, esc.mes
            if (ano, mes) != (a0, m0):
                esc.ano, esc.mes = ano, mes
                esc.carry_chave = ''
                esc.novo_mes()
            nome, dados = gerar_planilha(esc)
            if (ano, mes) != (a0, m0):
                esc.ano, esc.mes = a0, m0
                esc.carry_chave = ''
                esc.novo_mes()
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
