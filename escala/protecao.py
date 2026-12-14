"""Camadas extras de proteção HTTP (HTTPS, paths, tamanho, rate limit global)."""
from __future__ import annotations

import logging
import re
from collections import defaultdict, deque
from time import time
from threading import Lock

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response

log = logging.getLogger('escala.protecao')

# caminhos que nunca devem ser servidos pelo app
_PATH_BLOQUEADO = re.compile(
    r'(?i)^/('
    r'\.env|\.env\..*|env\.|'
    r'\.git(/|$)|'
    r'dados(/|$)|'
    r'.*\.(?:db|db-journal|pem|key|p12|pfx|eml)|'
    r'cloudflared\.exe|'
    r'requirements\.txt|'
    r'Dockerfile|'
    r'docker-compose\.ya?ml'
    r')$'
)

# POST/PUT/PATCH: ~1 MiB basta para formulários; planilha é download (POST autenticado)
TAMANHO_MAX_CORPO = 1_048_576
# limite geral por IP (protege API e scraping)
REQ_POR_MINUTO = 300  # por IP; sobe com ESCALA_RATE_LIMIT se precisar


class LimitadorGlobal:
    def __init__(self, maximo: int | None = None, janela: int = 60):
        import os
        self.maximo = maximo if maximo is not None else int(os.environ.get('ESCALA_RATE_LIMIT', REQ_POR_MINUTO))
        self.janela = janela
        self._reg: dict[str, deque] = defaultdict(deque)
        self._lock = Lock()

    def excedeu(self, chave: str) -> bool:
        agora = time()
        with self._lock:
            fila = self._reg[chave]
            while fila and fila[0] < agora - self.janela:
                fila.popleft()
            if len(fila) >= self.maximo:
                return True
            fila.append(agora)
            return False


_limite_global = LimitadorGlobal()


class ProtecaoHTTP(BaseHTTPMiddleware):
    """HTTPS obrigatório (quando configurado), paths sensíveis, tamanho e rate limit."""

    def __init__(self, app, *, forcar_https: bool = False, on_suspeita=None):
        super().__init__(app)
        self.forcar_https = forcar_https
        self.on_suspeita = on_suspeita  # callable(tipo, detalhe, ip)

    def _suspeita(self, tipo: str, detalhe: str, ip: str) -> None:
        log.warning('%s ip=%s %s', tipo, ip, detalhe)
        if self.on_suspeita:
            try:
                self.on_suspeita(tipo, detalhe, ip)
            except Exception:
                log.exception('falha ao registrar suspeita')

    async def dispatch(self, request: Request, call_next) -> Response:
        ip = request.client.host if request.client else ''
        path = request.url.path

        if _PATH_BLOQUEADO.search(path):
            self._suspeita('path_bloqueado', path, ip)
            return PlainTextResponse('Não encontrado.', status_code=404)

        if self.forcar_https:
            proto = (request.headers.get('x-forwarded-proto') or request.url.scheme or '').lower()
            if proto != 'https':
                https_url = request.url.replace(scheme='https')
                return RedirectResponse(str(https_url), status_code=308)

        if _limite_global.excedeu(ip or '?'):
            self._suspeita('rate_limit', path, ip)
            return JSONResponse({'erro': 'Muitas requisições. Aguarde um minuto.'}, status_code=429)

        if request.method in ('POST', 'PUT', 'PATCH'):
            cl = request.headers.get('content-length')
            te = (request.headers.get('transfer-encoding') or '').lower()
            # chunked sem tamanho → bypass do teto de 1 MiB; formulários sempre mandam Content-Length
            if 'chunked' in te:
                self._suspeita('corpo_chunked', path, ip)
                return JSONResponse({'erro': 'Requisição inválida.'}, status_code=411)
            if cl is not None:
                if not cl.isdigit() or int(cl) > TAMANHO_MAX_CORPO:
                    self._suspeita('corpo_grande', f'{path} {cl}b', ip)
                    return JSONResponse({'erro': 'Requisição grande demais.'}, status_code=413)

        return await call_next(request)


def conferir_ambiente(*, seguro: bool, host: str, db_postgres: bool, smtp: bool,
                      primeiro_remoto: bool) -> list[str]:
    """Avisos de configuração insegura para o log na subida."""
    avisos = []
    publico = host in ('0.0.0.0', '::', '[::]')
    if publico and not seguro:
        avisos.append('Host público sem HTTPS: defina ESCALA_URL=https://seu-dominio')
    if publico and not db_postgres:
        avisos.append('SQLite em host público: use PostgreSQL (ESCALA_DATABASE_URL) em produção')
    if seguro and not smtp:
        avisos.append('HTTPS ligado, mas SMTP não configurado (recuperação de senha não envia e-mail)')
    if publico and primeiro_remoto:
        avisos.append('ESCALA_PRIMEIRO_ACESSO_REMOTO=1: desligue depois de criar o administrador')
    if not seguro and not publico:
        avisos.append('Ambiente local (HTTP): ok para desenvolvimento')
    return avisos
