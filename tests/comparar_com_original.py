"""Compara a versão Python com o app original (JavaScript) executando os mesmos roteiros de ações.

Requer Node.js. Uso:  python tests/comparar_com_original.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from escala.armazenamento import Armazenamento  # noqa: E402
from escala.estado import Escala  # noqa: E402
from escala.motor import ndias  # noqa: E402

S = {'op': 'snap'}
ROTEIROS = {
    'padrao': [S, {'op': 'outra', 'dir': 1}, S, {'op': 'outra', 'dir': -1}, S],
    'mistos_seg_dom': [
        {'op': 'change', 'i': 0, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 1, 'k': 'escala', 'v': '2'},
        {'op': 'change', 'i': 1, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 2, 'k': 'escala', 'v': '2'},
        {'op': 'change', 'i': 3, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 3, 'k': 'mulher', 'v': True},
        {'op': 'change', 'i': 4, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 4, 'k': 'ult', 'v': True},
        {'op': 'change', 'i': 5, 'k': 'escala', 'v': '2'},
        {'op': 'change', 'i': 5, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 6, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 7, 'k': 'escala', 'v': '2'},
        {'op': 'change', 'i': 7, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 7, 'k': 'fixa', 'v': '6'},
        {'op': 'change', 'i': 8, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 8, 'k': 'rod', 'v': '2'},
        {'op': 'change', 'i': 9, 'k': 'ent', 'v': '08:30'},
        {'op': 'change', 'i': 10, 'k': 'fi', 'v': '2026-12-10'},
        {'op': 'change', 'i': 10, 'k': 'ff', 'v': '2027-01-05'},
        S,
        {'op': 'passo', 'passos': [1, 2, 3]}, S,
        {'op': 'celula', 'i': 0, 'd': 9}, {'op': 'celula', 'i': 1, 'd': 15}, S,
        {'op': 'seguintes', 'n': 4}, S,
        {'op': 'mes', 'ano': 2027, 'mes': 1}, S,
        {'op': 'outra', 'dir': 1}, S,
        {'op': 'mes', 'ano': 2027, 'mes': 2}, S,
        {'op': 'mes', 'ano': 2027, 'mes': 0}, S,
        {'op': 'change', 'i': 4, 'k': 'ult', 'v': False}, S,
    ],
    'semana_domingo': [
        {'op': 'cfg', 'campo': 'semana', 'v': '0'},
        {'op': 'todos', 'v': '2'},
        {'op': 'change', 'i': 0, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 2, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 4, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 6, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 6, 'k': 'fixa', 'v': '1'},
        {'op': 'change', 'i': 8, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 9, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 11, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'todosrod', 'v': '2'},
        {'op': 'alvo', 'v': '3'}, {'op': 'passo', 'passos': [1]}, {'op': 'passo', 'passos': [2]}, S,
        {'op': 'alvo', 'v': 'all'}, {'op': 'passo', 'passos': [1]}, {'op': 'passo', 'passos': [2]},
        {'op': 'passo', 'passos': [3]}, S,
        {'op': 'passo', 'passos': [1, 2, 3]}, S,
        {'op': 'seguintes', 'n': 3}, S,
        {'op': 'mes', 'ano': 2027, 'mes': 2}, S,
        {'op': 'cfg', 'campo': 'horas', 'v': '40'}, S,
        {'op': 'limpar'}, S,
        {'op': 'passo', 'passos': [1, 2, 3]}, S,
    ],
    'nomes_e_avisos': [
        {'op': 'outra', 'dir': -1}, S,
        {'op': 'change', 'i': 2, 'k': 'nome', 'v': 'MARIA APARECIDA'},
        {'op': 'change', 'i': 2, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 5, 'k': 'escala', 'v': '2'},
        {'op': 'change', 'i': 5, 'k': 'domingo', 'v': 'trabalha'},
        {'op': 'change', 'i': 5, 'k': 'fixa', 'v': '3'},
        {'op': 'change', 'i': 5, 'k': 'extra', 'v': '4'}, S,
        {'op': 'passo', 'passos': [1, 2, 3]}, S,
        {'op': 'celula', 'i': 5, 'd': 1}, {'op': 'celula', 'i': 5, 'd': 2}, {'op': 'celula', 'i': 5, 'd': 3}, S,
        {'op': 'alvo', 'v': '5'}, {'op': 'limpar'}, {'op': 'alvo', 'v': 'all'}, {'op': 'seguintes', 'n': 2}, S,
        {'op': 'passo', 'passos': [1, 2, 3]}, {'op': 'seguintes', 'n': 12}, S,
        {'op': 'mes', 'ano': 2027, 'mes': 11}, {'op': 'outra', 'dir': 1}, {'op': 'outra', 'dir': 1}, S,
        {'op': 'cfg', 'campo': 'intgeral', 'v': '01:10'}, S,
    ],
}


def roda_js(roteiro):
    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf8') as f:
        json.dump(roteiro, f)
    r = subprocess.run(['node', str(RAIZ / 'tests' / 'harness_original.js'), f.name], capture_output=True,
                       text=True, encoding='utf8', check=True)
    return json.loads(r.stdout)


def snap_py(app: Escala, status):
    a, m, lista = app.ctx()
    nd = ndias(a, m)
    offs = [app.final_off(e, a, m) for e in lista]
    r = {
        'ano': a, 'mes': m, 'semente': app.SEMENTE, 'ini': app.INI,
        'grade': [e['nome'] + ':' + ','.join(app.layer(e, a, m, d) or '-' for d in range(1, nd + 1)) for e in lista],
        'fx': [[e['s']['fixa'], e['s']['extra']] for e in lista],
        'bad': app.validar(lista, offs, a, m),
        'avisos': list(app.vm_avisos['msgs']),
        'status': status,
    }
    r['emps'] = [[e['nome'], e['escala'], e['domingo'], e['rod'], bool(e.get('mulher')), bool(e.get('ult')), e['sai'],
                  app.ult_mostra(e)] for e in app.emps]
    return r


def roda_py(roteiro, inicio):
    app = Escala(Armazenamento(Path(tempfile.mkdtemp()) / 't.db'))
    ui = {'ano': inicio['ano'], 'mes': inicio['mes'], 'alvo': 'all'}
    status = ''
    snaps = []

    def ex(tipo, **d):
        nonlocal status
        r = app.executar({'tipo': tipo, **d, 'ui': dict(ui)})
        if r.get('status') is not None:
            status = r['status']

    ex('init')
    for p in roteiro:
        op = p['op']
        if op == 'change':
            ex('change', i=p['i'], k=p['k'], valor=p['v'])
        elif op == 'passo':
            ex('passo', passos=p['passos'])
        elif op == 'seguintes':
            ex('seguintes', n=p['n'])
        elif op == 'mes':
            ui.update(ano=p['ano'], mes=p['mes'])
            ex('mes')
        elif op == 'cfg':
            ex('cfg', campo=p['campo'], valor=p['v'])
        elif op == 'celula':
            ex('celula', i=p['i'], d=p['d'])
        elif op == 'outra':
            ex('outra', dir=p['dir'])
        elif op in ('todos', 'todosrod'):
            ex(op, valor=p['v'])
        elif op == 'alvo':
            ui['alvo'] = p['v']
        elif op == 'limpar':
            ex('limpar')
        elif op == 'snap':
            snaps.append(snap_py(app, status))
    return {'snaps': snaps, 'final': {'hist': app.ler_hist(), 'fx': app.ler_fx()}}


def compara(nome, roteiro) -> bool:
    js = roda_js(roteiro)
    py = roda_py(roteiro, js['inicio'])
    ok = True
    for n, (a, b) in enumerate(zip(js['snaps'], py['snaps']), start=1):
        for chave in a:
            if a[chave] != b[chave]:
                ok = False
                print(f'[{nome}] instantâneo {n}: diferença em "{chave}"')
                print('   JS:', json.dumps(a[chave], ensure_ascii=False)[:600])
                print('   PY:', json.dumps(b[chave], ensure_ascii=False)[:600])
    if len(js['snaps']) != len(py['snaps']):
        ok = False
        print(f'[{nome}] número de instantâneos diferente')
    norm = lambda h: {k: {n: sorted(v) if isinstance(v, list) and k != 'fx' else v for n, v in d.items()}
                      for k, d in h.items()}
    if norm(js['final']['hist']) != norm(py['final']['hist']):
        ok = False
        print(f'[{nome}] histórico de folgas diferente')
    if js['final']['fx'] != py['final']['fx']:
        ok = False
        print(f'[{nome}] histórico de fixa/extra diferente')
    print(f"[{nome}] {'OK' if ok else 'DIFERENTE'} ({len(js['snaps'])} instantâneos, "
          f"{len(js['final']['hist'])} meses no histórico)")
    return ok


if __name__ == '__main__':
    resultados = [compara(n, r) for n, r in ROTEIROS.items()]
    sys.exit(0 if all(resultados) else 1)
