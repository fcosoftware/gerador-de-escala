"""Testes das proteções de segurança (paths, headers, XFF, CSRF, limites).

Uso:  python tests/testar_protecoes.py
"""
from __future__ import annotations

import io
import logging
import os
import re
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['ESCALA_DB'] = str(TMP / 'prot.db')
os.environ['ESCALA_ENV'] = str(TMP / 'sem.env')
os.environ.pop('SMTP_HOST', None)
os.environ.pop('ESCALA_URL', None)
# sem acesso remoto: X-Forwarded-For NÃO deve liberar o 1º admin
os.environ['ESCALA_PRIMEIRO_ACESSO_REMOTO'] = '0'
os.environ['ESCALA_PROXY'] = '1'  # middleware ativo; só confia em 127.0.0.1 por padrão
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

import app as servidor  # noqa: E402
from escala.estado import MAX_EMPS  # noqa: E402

ADMIN_DOC, ADMIN_SENHA = '529.982.247-25', 'Gerente2026x'


def csrf_de(html: str) -> str:
    return re.search(r'name="csrf" (?:value|content)="([^"]+)"', html)[1]


def csrf_meta(html: str) -> str:
    return re.search(r'<meta name="csrf" content="([^"]+)"', html)[1]


def passo(txt):
    print('ok -', txt)


c = TestClient(servidor.app)

# --- cabeçalhos de segurança ---
r = c.get('/primeiro-acesso')
h = {k.lower(): v for k, v in r.headers.items()}
assert h.get('x-frame-options') == 'DENY'
assert 'frame-ancestors' in h.get('content-security-policy', '')
assert h.get('x-content-type-options') == 'nosniff'
assert h.get('referrer-policy') == 'same-origin'
assert 'no-store' in h.get('cache-control', '')
passo('cabeçalhos de segurança presentes')

# --- paths sensíveis ---
for path in ('/.env', '/dados', '/dados/escala.db', '/app.db', '/secrets.pem', '/docker-compose.yml',
             '/requirements.txt', '/.git/config'):
    assert c.get(path).status_code == 404, path
passo('paths sensíveis bloqueados')

# --- OpenAPI / docs desligados ---
assert c.get('/docs').status_code == 404
assert c.get('/openapi.json').status_code == 404
passo('docs/openapi desligados')

# --- spoof X-Forwarded-For NÃO libera primeiro acesso (peer TestClient ≠ proxy confiável) ---
r = c.post('/primeiro-acesso',
           headers={'X-Forwarded-For': '127.0.0.1'},
           data={'csrf': 'x', 'nome': 'Hack', 'documento': ADMIN_DOC, 'email': 'h@x.com',
                 'senha': ADMIN_SENHA, 'confirma': ADMIN_SENHA})
# peer "testclient" + remoto=0 → 403; se peer for 127.0.0.1 local, CSRF ainda barra (400)
assert r.status_code in (403, 400), r.status_code
passo('X-Forwarded-For forjado não cria o 1º admin sem bootstrap remoto')

# cria admin de forma legítima
os.environ['ESCALA_PRIMEIRO_ACESSO_REMOTO'] = '1'
r = c.get('/primeiro-acesso')
tok = csrf_de(r.text)
r = c.post('/primeiro-acesso', data={'csrf': tok, 'nome': 'Ana Admin', 'documento': ADMIN_DOC,
                                     'email': 'ana@empresa.com', 'senha': ADMIN_SENHA, 'confirma': ADMIN_SENHA},
           follow_redirects=False)
assert r.status_code == 303
passo('administrador criado com CSRF válido')

# --- token de senha NÃO aparece no log ---
buf = io.StringIO()
handler = logging.StreamHandler(buf)
handler.setLevel(logging.WARNING)
for nome in ('escala', 'escala.correio'):
    logging.getLogger(nome).addHandler(handler)
pag = c.get('/usuarios').text
c.post('/usuarios', data={'csrf': csrf_de(pag), 'nome': 'Loja', 'documento': '12.ABC.345/01DE-35',
                          'email': 'loja@empresa.com', 'papel': 'consulta'})
log_txt = buf.getvalue()
for nome in ('escala', 'escala.correio'):
    logging.getLogger(nome).removeHandler(handler)
assert '/redefinir?token=' not in log_txt
assert not re.search(r'token=[\w-]{8,}', log_txt)
passo('token de senha omitido do log')

# --- CSRF na API e planilha ---
html = c.get('/').text
csrf = csrf_meta(html)
assert c.post('/api/acao', json={'tipo': 'ver'}).status_code == 403
assert c.post('/api/planilha', json={'ano': 2026, 'mes': 11}).status_code == 403
assert c.get('/api/planilha?ano=2026&mes=11').status_code == 405
r = c.post('/api/planilha', json={'ano': 2026, 'mes': 11}, headers={'X-CSRF-Token': csrf})
assert r.status_code == 200
passo('API e planilha exigem CSRF; GET da planilha recusado')

# --- corpo grande (header Content-Length) ---
r = c.post('/api/acao', headers={'X-CSRF-Token': csrf, 'Content-Type': 'application/json',
                                 'Content-Length': '2000000'}, content=b'{}')
assert r.status_code == 413, r.status_code
passo('corpo acima de 1 MiB rejeitado')

# --- admin trancado (antes do limite de equipe, que gera muitas reqs) ---
outro = TestClient(servidor.app)
pag = c.get('/usuarios')
assert pag.status_code == 200, pag.status_code
r = c.post('/usuarios', data={'csrf': csrf_de(pag.text), 'nome': 'Bruno Editor', 'documento': '390.533.447-05',
                              'email': 'bruno@empresa.com', 'papel': 'editor', 'senha': 'TrocaSegura26',
                              'confirma': 'TrocaSegura26'})
assert r.status_code == 200 and 'Bruno Editor' in r.text, re.findall(r'class="msg[^"]*"[^>]*>([^<]+)', r.text) or r.text[:400]
r = outro.get('/login')
lr = outro.post('/login', data={'csrf': csrf_de(r.text), 'documento': '390.533.447-05',
                                'senha': 'TrocaSegura26'}, follow_redirects=False)
assert lr.status_code == 303, (lr.status_code, lr.text[:300])
ur = outro.get('/usuarios', follow_redirects=False)
assert ur.status_code == 403, (ur.status_code, ur.text[:200])
passo('rota /usuarios trancada para não-admin')

# --- limite de colaboradores (sobe o rate limit só neste trecho) ---
from escala import protecao as prot  # noqa: E402

prot._limite_global.maximo = 10_000
html = c.get('/').text
csrf = csrf_meta(html)
for _ in range(MAX_EMPS + 2):
    ultimo = c.post('/api/acao', json={'tipo': 'add'}, headers={'X-CSRF-Token': csrf})
    assert ultimo.status_code == 200, ultimo.status_code
    if 'Limite' in (ultimo.json().get('status') or ''):
        break
else:
    raise AssertionError('limite de colaboradores não foi aplicado')
passo(f'limite de {MAX_EMPS} colaboradores aplicado')

print('\nTodas as proteções testadas passaram.')
