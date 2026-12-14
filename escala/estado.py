"""Estado da aplicação: funcionários, parâmetros, histórico entre meses, busca de combinações e ações da tela."""
from __future__ import annotations

import copy
import json
import re
import time
from datetime import date, timedelta

from .armazenamento import Armazenamento
from .motor import (DOW, MESES, DomSet, Motor, dow_of, eh_mulher, embaralha, fer_dia, fmtm, ini, jornada_info,
                    mulberry32, ndias, rod_of)

_PADRAO = [
    ("FRANCISCO CUNHA CHAVES FILHO", "139107", "06:00", "14:50"), ("TAMIR TIANI MASSOCO", "231524", "07:00", "15:50"),
    ("EDIO BERNARDINO", "184720", "07:00", "15:50"), ("EDSON VIEIRA BARBOSA", "93380", "07:00", "15:50"),
    ("FERNANDO BRUSH", "60378", "07:00", "15:50"), ("FABIO CRISTIANO", "238629", "07:00", "15:50"),
    ("JOEL CESAR S. GOUDINHO", "36900", "06:00", "14:50"), ("JOHNNY JOSE VARGAS", "255525", "09:00", "17:50"),
    ("MAURICIO FONSECA", "35050", "13:00", "21:50"), ("ANDRE LUIZ FARIAS", "240129", "07:00", "15:50"),
    ("JEFERSON BRANDOLT", "252698", "06:00", "14:50"), ("OSCAR RAFAEL LUGO", "261351", "13:00", "21:50"),
    ("ROBERTO MIRANDA AVILA", "259318", "13:00", "21:50"), ("JEAN CARLOS OLIVEIRA", "225714", "07:00", "15:50"),
    ("RALPH SCHONAU", "240488", "07:00", "15:50"), ("JONAS BORGES", "263462", "07:00", "15:50"),
    ("JHONATA PLUCINSKI VIEIRA PINTO", "264268", "09:00", "17:50"),
]
_SEP = re.compile(r'^(FERNANDO|MAURICIO|ROBERTO)\b')
DEF = [{'nome': n, 'mat': mat, 'ent': ent, 'sai': sai, 'escala': 1, 'domingo': 'folga', 'int': '01:30', 'rod': 3,
        'ult': False, 'sep': bool(_SEP.match(n))} for n, mat, ent, sai in _PADRAO]

# horários de entrada disponíveis: de 05:00 a 22:00, de 30 em 30 minutos
HORAS = [fmtm(300 + i * 30) for i in range(35)]
INTERVALOS = ['01:10', '01:30', '01:50']
TENTATIVAS = 200
MAX_EMPS = 200          # teto de colaboradores por escala (DoS / memória)
MAX_NOME = 80
MAX_MAT = 32
PAPEIS = {'admin': 'Administrador', 'editor': 'Edição', 'consulta': 'Consulta'}
# admin: usuários + cadastrar/editar/consultar a escala
# editor (Edição): cadastrar equipe e parâmetros, editar folgas/gerar/salvar
# consulta: só consultar e baixar


class SemPermissao(Exception):
    pass


class Escala(Motor):
    def __init__(self, store: Armazenamento, *, iniciar_vazio: bool = False):
        super().__init__()
        self.store = store
        self.papel = 'admin'  # papel de quem fez a ação em andamento
        self.versao = 0
        salvos = store.get_json('escala-emps')
        if isinstance(salvos, list):
            # [] é válido: usuário novo entra pronto para cadastrar a equipe
            self.emps = copy.deepcopy(salvos)
        elif iniciar_vazio:
            self.emps = []
        else:
            self.emps = copy.deepcopy(DEF)
        for e in self.emps:
            self.norm(e)  # dados salvos com 7x0 passam para 6x1
        try:
            self.SEMENTE = max(0, int(store.get('escala-comb') or 0))
        except ValueError:
            self.SEMENTE = 0
        self.cfg = {'setor': 'DEPOSITO', 'horas': '44', 'int': '01:30', 'semana': '1'}
        self.aplica_cfg(store.get_json('escala-cfg', {}) or {})
        hoje = date.today()
        self.ano, self.mes = hoje.year, hoje.month - 1  # abre no mês e ano correntes
        self.alvo = 'all'
        self.carry_chave = ''
        self.FXANT: dict = {}
        self.status: str | None = None
        self.foco_novo = False
        self.vm_emps: list = []
        self.vm_grade: dict | None = None
        self.vm_avisos = {'msgs': [], 'bad': []}
        self.vm_hist: dict | None = None
        self.baixar_ok = False
        if iniciar_vazio and store.get('escala-emps') is None:
            self.save()  # marca o workspace do usuário (equipe vazia)

    # ---------- dados ----------
    @staticmethod
    def norm(e: dict) -> None:
        e.setdefault('nome', '')
        e.setdefault('mat', '')
        e.setdefault('ent', '07:00')
        e.setdefault('sai', '15:50')
        e.setdefault('domingo', 'folga')
        if not e.get('escala'):
            e['escala'] = 1
        e.pop('pdom', None)
        e['int'] = e.get('int') or '01:30'
        e['ult'] = bool(e.get('ult'))
        e['rod'] = 2 if e.get('rod') == 2 else 3
        if not e.get('mulherMan'):
            e['mulher'] = eh_mulher(e['nome'])
        if e.get('mulher'):
            e['rod'] = 2
        if 'sep' not in e:
            e['ult'] = False
            e['sep'] = bool(re.match(r'^(FERNANDO|MAURICIO|ROBERTO)\b', e['nome'].strip(), re.I))
        ini(e)

    def sig(self) -> str:
        return json.dumps([{k: v for k, v in e.items() if k != 's'} for e in self.emps],
                          ensure_ascii=False, separators=(',', ':'))

    def save(self) -> None:
        self.store.set('escala-emps', self.sig())

    def ferias_globais(self) -> dict[str, tuple[str, str]]:
        """Período de férias por nome (fonte da verdade na equipe atual)."""
        return {e['nome']: (e.get('fi') or '', e.get('ff') or '')
                for e in self.emps if (e.get('nome') or '').strip()}

    @staticmethod
    def meses_do_periodo(fi: str, ff: str) -> list[tuple[int, int]]:
        """Meses (ano, mês 0–11) cobertos pelo período de férias."""
        try:
            d0 = date.fromisoformat(fi)
            d1 = date.fromisoformat(ff or fi)
        except ValueError:
            return []
        if d1 < d0:
            d0, d1 = d1, d0
        out: list[tuple[int, int]] = []
        y, m = d0.year, d0.month - 1
        while (y, m) <= (d1.year, d1.month - 1):
            out.append((y, m))
            y, m = (y + 1, 0) if m == 11 else (y, m + 1)
        return out

    def propaga_ferias(self) -> list[tuple[int, int]]:
        """Espelha fi/ff em todos os snapshots de mês e devolve os meses cobertos por alguma férias.

        Assim, ao cadastrar/salvar férias, janeiro e fevereiro (etc.) passam a mostrar FÉ nos dias certos.
        """
        mapa = self.ferias_globais()
        cobertos: set[tuple[int, int]] = set()
        for fi, ff in mapa.values():
            if fi:
                cobertos.update(self.meses_do_periodo(fi, ff))
        pref, suf = 'escala-s-', f'-{self.INI}'
        for chave in self.store.chaves(pref):
            if not chave.endswith(suf):
                continue
            z = self.store.get_json(chave)
            if not isinstance(z, dict) or not isinstance(z.get('emps'), list):
                continue
            mudou = False
            for b in z['emps']:
                nome = b.get('nome') or ''
                if nome not in mapa:
                    continue
                fi, ff = mapa[nome]
                if b.get('fi') != fi or b.get('ff') != ff:
                    b['fi'], b['ff'] = fi, ff
                    mudou = True
            if mudou:
                self.store.set_json(chave, z)
        return sorted(cobertos)

    def cfg_obj(self) -> dict:
        return dict(self.cfg)

    def aplica_cfg(self, c: dict) -> None:
        if c.get('setor') is not None:
            self.cfg['setor'] = str(c['setor'])
        if c.get('horas') in ('44', '42', '40'):
            self.cfg['horas'] = c['horas']
        if c.get('int') in INTERVALOS:
            self.cfg['int'] = c['int']
        if c.get('semana') in ('0', '1'):
            self.cfg['semana'] = c['semana']
            self.INI = int(c['semana'])

    def save_cfg(self) -> None:
        self.store.set_json('escala-cfg', self.cfg_obj())

    @property
    def horas(self) -> int:
        return int(self.cfg['horas'])

    def ctx(self):
        a, m = self.ano, self.mes
        self.MESKEY = f'{a}-{m}'
        return a, m, [e for e in self.emps if e['nome'].strip()]

    def chave_mes(self) -> str:
        return f'{self.ano}-{self.mes}'

    def alvos(self) -> list[int]:
        return list(range(len(self.emps))) if self.alvo == 'all' else [int(self.alvo)]

    def idx_de(self, e) -> int:
        return next(j for j, x in enumerate(self.emps) if x is e)

    def ajusta_saida(self, e) -> None:
        """Saída = entrada + jornada/dia + intervalo."""
        j = jornada_info(e, self.horas)
        if j['esp']:
            e['sai'] = j['esp']

    # ---------- histórico entre meses ----------
    def ler_hist(self) -> dict:
        return self.store.get_json('escala-hist', {}) or {}

    def ler_fx(self) -> dict:
        return self.store.get_json('escala-fx', {}) or {}

    def guarda_hist(self) -> None:
        """Histórico das folgas de cada colaborador por mês (só escala completa entra)."""
        a, m, lista = self.ctx()
        if not lista or any(self.faltando(e) for e in lista):
            return
        h = dict(self.ler_hist())
        h[f'{a}-{m}'] = {e['nome']: sorted(self.final_off(e, a, m)) for e in lista}
        self.store.set_json('escala-hist', h)
        f = dict(self.ler_fx())
        f[f'{a}-{m}'] = {e['nome']: [e['s']['fixa'], e['s']['extra']] for e in lista}
        self.store.set_json('escala-fx', f)

    def ult_mostra(self, e) -> bool:
        """O que a caixa “Trabalhou último dom.” mostra: a marcação do mês (se houve) ou o que o mês anterior diz."""
        self.calc_carry()
        c = self.CARRY.get(e['nome'])
        if not c or e['escala'] == 0 or e.get('ultMes') == self.chave_mes():
            return bool(e.get('ult'))
        return e['domingo'] == 'trabalha' and not c['sf']

    @staticmethod
    def _dom_de(d):
        return None if not d else DomSet(d.get('v') or [], P=d.get('P'), p=d.get('p'), n=d.get('n'))

    def offs_anterior(self, pa, pm) -> dict:
        """Fim do mês anterior: só vale o que foi realmente feito (histórico ou escala salva do mês)."""
        mapa = {}
        chave = f'{pa}-{pm}'
        h = self.ler_hist().get(chave)
        self.FXANT = dict(self.ler_fx().get(chave) or {})
        if h:
            for n, dias in h.items():
                mapa[n] = set(dias)
        try:
            z = self.store.get_json(f'escala-s-{pa}-{pm}-{self.INI}')
            for o in (z or {}).get('l', []):
                s = o['s']
                if not self.FXANT.get(o['n']) and s.get('fixa'):
                    self.FXANT[o['n']] = [s['fixa'], s.get('extra')]
                if o['n'] in mapa:
                    continue
                t = {'nome': o['n'], 'escala': o['e'], 'domingo': o['d'], 'ult': o['u'],
                     's': {**s, 'man': s.get('man') or {'fixa': False, 'extra': False},
                           'dom': self._dom_de(s.get('dom')), 'ovr': {int(d): b for d, b in s.get('ovr') or []}}}
                if o['e'] > 0 and o['n']:
                    mapa[o['n']] = self.final_off(t, pa, pm)
        except (KeyError, TypeError, ValueError):
            pass
        return mapa

    def calc_carry(self) -> None:
        a, m, _ = self.ctx()
        pa, pm = (a if m else a - 1), (m + 11) % 12
        nd = ndias(pa, pm)
        chave = f'{pa}-{pm}'
        sv = ((self.store.get(f'escala-s-{pa}-{pm}-{self.INI}') or '')
              + json.dumps(self.ler_hist().get(chave) or '', ensure_ascii=False)
              + json.dumps(self.ler_fx().get(chave) or '', ensure_ascii=False))
        ch = '|'.join(map(str, [a, m, self.INI, self.SEMENTE, len(sv), sv[-200:], json.dumps(
            [[e['nome'], e['escala'], e['domingo'], e['rod'], e.get('mulher'), e['ult']] for e in self.emps],
            ensure_ascii=False)]))
        if ch == self.carry_chave:
            return
        self.carry_chave = ch
        self.CARRY = {}
        mapa = self.offs_anterior(pa, pm)
        dom = [d for d in range(1, nd + 1) if dow_of(pa, pm, d) == 0]
        for e in self.emps:
            off = mapa.get(e['nome'])
            if off is None or e['escala'] == 0:
                continue
            run, d = 0, nd
            while d >= 1 and d not in off:
                run += 1
                d -= 1
            w, k = 0, len(dom) - 1
            while k >= 0 and dom[k] not in off:
                w += 1
                k -= 1
            self.CARRY[e['nome']] = {'fx': self.FXANT.get(e['nome']) or None, 'run': run, 'w': w, 'd': sorted(off),
                                     'sf': dom[-1] in off, 't': [(nd - 6 + k) in off for k in range(7)]}

    # ---------- busca de combinações ----------
    def nota(self, a, m) -> float:
        """Cada regra quebrada pesa 1.000.000; depois soma o quanto as folgas por dia fogem da média
        (dias úteis e domingos em separado)."""
        lista = self.ctx()[2]
        offs = [self.final_off(e, a, m) for e in lista]
        nd = ndias(a, m)
        n = len(self.validar(lista, offs, a, m)) * 1e6
        for dom in (False, True):
            c = [sum(1 for o in offs if d in o) for d in range(1, nd + 1) if (dow_of(a, m, d) == 0) == dom]
            md = sum(c) / len(c)
            n += sum((x - md) ** 2 for x in c)
        return n

    def passo(self, n, i, a, m, msgs) -> None:
        e = self.emps[i]
        o = [x for x in self.emps if x is not e]
        s = e['s']
        if n == 1:
            s['dom'] = self.dist_domingos(e, o, a, m)
        if n == 2 and not s['man']['fixa']:
            s['fixa'] = self.dist_fixa(e, o, a, m)
        if n == 3 and self.precisa_extra(e) and not s['man']['extra']:
            if s['fixa'] is None:
                msgs.append(f"{e['nome'] or '(sem nome)'}: defina a folga fixa antes da extra")
            s['extra'] = self.dist_extra(e, o, a, m)
        s['ovr'].clear()

    def busca(self, idx, a, m, semente, msgs) -> None:
        """Cada tentativa sorteia a ordem das pessoas e o desempate dos dias, gera a escala inteira e recebe uma nota;
        fica a de menor nota. O sorteio usa semente fixa (nº da combinação): todos veem a mesma escala."""
        r = mulberry32(semente * 7919 + 1)
        melhor, mn = None, float('inf')
        for t in range(TENTATIVAS):
            padrao = semente == 0 and t == 0  # 1ª tentativa da combinação 1 = ordem da tabela
            self.TB = list(range(7)) if padrao else embaralha(range(7), r)
            ordem = idx if padrao else embaralha(idx, r)
            ms = []
            for i in idx:  # começa do zero (o que foi escolhido à mão fica)
                s = self.emps[i]['s']
                s['dom'] = None
                if not s['man']['fixa']:
                    s['fixa'] = None
                if not s['man']['extra']:
                    s['extra'] = None
            for n in (1, 2, 3):
                for i in ordem:
                    self.passo(n, i, a, m, ms)
            v = self.nota(a, m)
            if v < mn:
                mn = v
                melhor = {'ms': ms, 's': [{k: self.emps[i]['s'][k] for k in ('dom', 'fixa', 'extra')} for i in idx]}
        self.TB = list(range(7))
        for k, i in enumerate(idx):
            self.emps[i]['s'].update(melhor['s'][k])
        msgs.extend(melhor['ms'])

    def assinatura(self, a, m) -> str:
        return json.dumps([sorted(self.final_off(e, a, m)) for e in self.ctx()[2]])

    def set_semente(self, v: int) -> None:
        self.SEMENTE = v
        self.store.set('escala-comb', str(v))

    def outra_comb(self, direcao: int) -> None:
        """Procura a próxima combinação (1) ou a anterior (-1) que mude a escala."""
        a, m, _ = self.ctx()
        idx = list(range(len(self.emps)))
        antes = self.assinatura(a, m)
        v, achou = self.SEMENTE, False
        for _ in range(15):
            if v + direcao < 0:
                break
            v += direcao
            self.busca(idx, a, m, v, [])
            if self.assinatura(a, m) != antes:
                achou = True
                break
        if achou:
            self.set_semente(v)
        self.rodar([1, 2, 3], idx)
        if not achou:
            self.status = ('Não há outra combinação diferente com as regras atuais.' if direcao > 0
                           else 'Já está na primeira combinação.')

    def rodar(self, passos, idx=None) -> None:
        if idx is None:
            idx = self.alvos()
        self.calc_carry()
        a, m, _ = self.ctx()
        msgs: list[str] = []
        if len(passos) == 3:
            self.busca(idx, a, m, self.SEMENTE, msgs)  # Gerar tudo: testa várias combinações e fica com a melhor
        else:
            for n in passos:
                for i in idx:
                    self.passo(n, i, a, m, msgs)
        if any(n > 1 for n in passos):  # avisa quando a distribuição não fecha os dias trabalhados
            for i in idx:
                e = self.emps[i]
                r = self.div_dias(e, a, m) if e['nome'].strip() else []
                if r:
                    mais = f'; e mais {len(r) - 3}' if len(r) > 3 else ''
                    msgs.append(f"{e['nome']}: divergência nos dias trabalhados, {'; '.join(r[:3])}{mais}")
        self.render_emps()
        self.desenhar(msgs)

    # ---------- escala salva de cada mês ----------
    def chave_esc(self, a: int | None = None, m: int | None = None) -> str:
        if a is None or m is None:
            a, m, _ = self.ctx()
        return f'escala-s-{a}-{m}-{self.INI}'

    def sig_carry(self) -> str:
        """Assinatura do fim do mês anterior: se o mês anterior mudar, a escala salva deste mês fica velha."""
        return json.dumps([[n, c['run'], c['w'], c['sf'], ''.join('true' if x else 'false' for x in c['t']), c['fx']]
                           for n, c in sorted(self.CARRY.items())], ensure_ascii=False)

    def marca_salva(self, a: int | None = None, m: int | None = None) -> None:
        """Atualiza o índice de escalas salvas (para a lista “Abrir”)."""
        if a is None or m is None:
            a, m, _ = self.ctx()
        chave = f'{a}-{m}'
        lista = [x for x in (self.store.get_json('escala-salvas') or [])
                 if isinstance(x, dict) and x.get('k') != chave]
        lista.append({'k': chave, 'a': a, 'm': m, 't': time.time(),
                      'n': sum(1 for e in self.emps if (e.get('nome') or '').strip())})
        lista.sort(key=lambda x: (x['a'], x['m']), reverse=True)
        self.store.set_json('escala-salvas', lista[:72])

    def apaga_salva(self, a: int, m: int) -> bool:
        """Tira um mês de “Escalas salvas” e apaga o snapshot gravado (a tela atual não muda)."""
        chave = f'{a}-{m}'
        lista_antes = self.store.get_json('escala-salvas') or []
        tinha_idx = any(isinstance(x, dict) and x.get('k') == chave for x in lista_antes)
        self.store.set_json('escala-salvas', [x for x in lista_antes
                                             if isinstance(x, dict) and x.get('k') != chave])
        tinha_arq = bool(self.store.get(self.chave_esc(a, m)))
        self.store.apaga(self.chave_esc(a, m))
        return tinha_idx or tinha_arq

    def apaga_todas_salvas(self) -> int:
        """Remove todas as entradas de “Escalas salvas” e os snapshots correspondentes."""
        lista = [x for x in (self.store.get_json('escala-salvas') or []) if isinstance(x, dict)]
        n = 0
        for x in lista:
            try:
                a, m = int(x['a']), int(x['m'])
            except (KeyError, TypeError, ValueError):
                continue
            self.store.apaga(self.chave_esc(a, m))
            n += 1
        self.store.set_json('escala-salvas', [])
        return n

    def listar_salvas(self) -> list[dict]:
        """Só as escalas que o usuário gravou com “Salvar escala” (ou “Gerar próximos meses”)."""
        saida = []
        for x in self.store.get_json('escala-salvas') or []:
            if not isinstance(x, dict) or 'a' not in x or 'm' not in x:
                continue
            try:
                a, m = int(x['a']), int(x['m'])
            except (TypeError, ValueError):
                continue
            if not (1900 <= a <= 2200 and 0 <= m <= 11):
                continue
            if not self.store.get(self.chave_esc(a, m)):
                continue  # índice órfão
            n = int(x.get('n') or 0)
            extra = f' · {n} pessoa(s)' if n else ''
            saida.append({'a': a, 'm': m, 'rotulo': f'{MESES[m]} {a}{extra}',
                          'valor': f'{a}-{m}', 'atual': a == self.ano and m == self.mes})
        saida.sort(key=lambda i: (i['a'], i['m']), reverse=True)
        return saida

    @staticmethod
    def _s_json(s: dict) -> dict:
        dm = s.get('dom')
        return {'fixa': s.get('fixa'), 'extra': s.get('extra'),
                'man': dict(s.get('man') or {'fixa': False, 'extra': False}),
                'dom': None if dm is None else {'v': sorted(dm), 'P': getattr(dm, 'P', None),
                                                'p': getattr(dm, 'p', None), 'n': getattr(dm, 'n', None)},
                'ovr': [[d, b] for d, b in (s.get('ovr') or {}).items()]}

    def emp_serial(self, e: dict) -> dict:
        """Funcionário + folgas em JSON (para gravar a escala com a equipe da tela)."""
        return {**{k: copy.deepcopy(v) for k, v in e.items() if k != 's'}, 's': self._s_json(e['s'])}

    def emp_de(self, bruto: dict) -> dict:
        """Monta o funcionário a partir do JSON salvo, sem apagar as folgas (norm chamaria ini)."""
        e = {k: copy.deepcopy(v) for k, v in bruto.items() if k != 's'}
        e.setdefault('nome', '')
        e.setdefault('mat', '')
        e.setdefault('ent', '07:00')
        e.setdefault('sai', '15:50')
        e.setdefault('domingo', 'folga')
        if not e.get('escala'):
            e['escala'] = 1
        e.pop('pdom', None)
        e['int'] = e.get('int') or '01:30'
        e['ult'] = bool(e.get('ult'))
        e['rod'] = 2 if e.get('rod') == 2 else 3
        if not e.get('mulherMan'):
            e['mulher'] = eh_mulher(e['nome'])
        if e.get('mulher'):
            e['rod'] = 2
        e.setdefault('sep', False)
        s = bruto.get('s') or {}
        e['s'] = {'dom': self._dom_de(s.get('dom')), 'fixa': s.get('fixa'), 'extra': s.get('extra'),
                  'man': dict(s.get('man') or {'fixa': False, 'extra': False}),
                  'ovr': {int(d): b for d, b in s.get('ovr') or []}}
        return e

    def guarda_esc(self, *, na_lista: bool = False) -> None:
        """Persiste a escala do mês (para trocar de mês sem perder). Com na_lista=True, entra em “Escalas salvas”."""
        emps = [self.emp_serial(e) for e in self.emps]
        self.store.set_json(self.chave_esc(), {
            'c': self.SEMENTE, 'k': self.sig_carry(), 'cfg': self.cfg_obj(), 'emps': emps,
            # 'l' mantém o formato antigo (histórico entre meses / restaura parcial)
            'l': [{'n': e['nome'], 'e': e['escala'], 'd': e['domingo'], 'u': e['ult'], 'r': rod_of(e),
                   's': e['s']} for e in emps]})
        if na_lista:
            self.marca_salva()

    def aplica_esc_salva(self, z: dict) -> bool:
        """Coloca na tela a equipe e as folgas gravadas na escala (Funcionários + grade).

        As férias (fi/ff) da equipe atual têm prioridade sobre o snapshot, para refletirem em todo mês do período.
        """
        brutos = z.get('emps')
        if not isinstance(brutos, list) or not brutos:
            return False
        try:
            ferias = self.ferias_globais()  # período cadastrado agora (não perde ao abrir outro mês)
            self.emps = [self.emp_de(b) for b in brutos]
            for e in self.emps:
                if e['nome'] in ferias:
                    e['fi'], e['ff'] = ferias[e['nome']]
            self.save()
            if z.get('c') is not None:
                self.set_semente(int(z['c']))
            if isinstance(z.get('cfg'), dict):
                self.aplica_cfg(z['cfg'])
                self.save_cfg()
            self.carry_chave = ''
            self.render_emps()
            self.desenhar()
            return True
        except (KeyError, TypeError, ValueError):
            return False

    def _entradas_esc(self, z: dict) -> list[dict] | None:
        """Normaliza o snapshot do mês para a lista {n,e,d,u,r,s} (com ou sem bloco emps)."""
        if isinstance(z.get('l'), list) and z['l']:
            return z['l']
        if isinstance(z.get('emps'), list) and z['emps']:
            return [{'n': b.get('nome', ''), 'e': b.get('escala', 1), 'd': b.get('domingo', 'folga'),
                     'u': bool(b.get('ult')), 'r': rod_of(b), 's': b.get('s') or {}} for b in z['emps']]
        return None

    def restaura_esc(self) -> bool:
        """Restaura só as folgas do mês sobre a equipe atual (não apaga férias nem outros dados de Funcionários)."""
        try:
            z = self.store.get_json(self.chave_esc())
            if not z:
                return False
            entradas = self._entradas_esc(z)
            if not entradas or len(entradas) != len(self.emps):
                return False
            if not all(o['n'] == e['nome'] and o['e'] == e['escala'] and o['d'] == e['domingo'] and o['u'] == e['ult']
                       and o['r'] == rod_of(e) for o, e in zip(entradas, self.emps)):
                return False  # equipe ou regras mudaram: gera de novo
            for o, e in zip(entradas, self.emps):
                s = o['s'] or {}
                e['s'] = {'dom': self._dom_de(s.get('dom')), 'fixa': s.get('fixa'), 'extra': s.get('extra'),
                          'man': dict(s.get('man') or {'fixa': False, 'extra': False}),
                          'ovr': {int(d): b for d, b in s.get('ovr') or []}}
            # mescla férias do snapshot por nome só quando o funcionário atual ainda não tem período
            if isinstance(z.get('emps'), list):
                por_nome = {b.get('nome'): b for b in z['emps'] if b.get('nome')}
                for e in self.emps:
                    b = por_nome.get(e['nome'])
                    if b and not e.get('fi') and b.get('fi'):
                        e['fi'], e['ff'] = b.get('fi') or '', b.get('ff') or ''
            if z.get('c') is not None and int(z['c']) != self.SEMENTE:
                self.set_semente(int(z['c']))
            self.calc_carry()
            if (z.get('k') or '[]') != self.sig_carry():
                # o mês anterior mudou depois que esta escala foi salva: refaz, mantendo só as folgas escolhidas à mão
                for o, e in zip(entradas, self.emps):
                    man = (o.get('s') or {}).get('man') or {}
                    for k in ('fixa', 'extra'):
                        if man.get(k):
                            e['s'][k] = o['s'].get(k)
                            e['s']['man'][k] = True
                return False
            self.render_emps()
            self.desenhar()
            return True
        except (KeyError, TypeError, ValueError):
            return False

    def novo_mes(self) -> None:
        for e in self.emps:
            ini(e)
        if not self.restaura_esc():
            self.rodar([1, 2, 3], list(range(len(self.emps))))

    # ---------- modelos de tela ----------
    def render_emps(self) -> None:
        if self.emps:
            self.calc_carry()
        horas = self.horas

        def dias_opt(v):
            return [(i, t, v == i) for i, t in enumerate(DOW[1:], start=1)]

        def horas_opt(v):
            lista = HORAS if (v in HORAS or not v) else sorted(HORAS + [v])
            return [(h, h == v) for h in lista]

        linhas = []
        for i, e in enumerate(self.emps):
            md = self.modo(e)
            ult = self.ult_mostra(e)
            linhas.append({
                'i': i, 'mat': e.get('mat', ''), 'nome': e['nome'], 'fi': e.get('fi') or '', 'ff': e.get('ff') or '',
                'ent_opts': horas_opt(e.get('ent')), 'int_opts': [(v, e['int'] == v) for v in INTERVALOS],
                'sai': e.get('sai', ''), 'jornada': jornada_info(e, horas), 'escala': e['escala'],
                'dom_disabled': e['escala'] == 0 or self.ult_ef(e),
                'dom_folga': md == 'folga' and e['escala'] > 0, 'dom_trab': md == 'trabalha' or e['escala'] == 0,
                'mulher': bool(e.get('mulher')), 'rod_disabled': md == 'folga' or bool(e.get('mulher')),
                'rod2': rod_of(e) == 2, 'fixa_opts': dias_opt(e['s']['fixa']), 'extra_opts': dias_opt(e['s']['extra']),
                'extra_disabled': e['escala'] == 0 or md == 'folga', 'ult': ult,
                'ult_title': ('Preenchido pelo mês anterior (histórico). Mude só se for diferente neste mês.'
                              if e['nome'] in self.CARRY else 'Marque se trabalhou o último domingo do mês anterior.'),
                'sep': bool(e.get('sep')),
            })
        self.vm_emps = linhas
        if self.alvo != 'all' and not (self.alvo.isdigit() and int(self.alvo) < len(self.emps)):
            self.alvo = 'all'

    def sinc_todos(self) -> tuple[str, str]:
        """Os campos “para todos” mostram a opção escolhida enquanto todos a tiverem; senão “—”."""
        def um(xs):
            return str(xs[0]) if xs and all(x == xs[0] for x in xs) else ''
        return (um([e['escala'] for e in self.emps]),
                um([e['rod'] for e in self.emps if not e.get('mulher')]))  # mulher segue sempre 1 por 1

    def desenhar(self, msgs=None) -> None:
        msgs = msgs or []
        a, m, lista = self.ctx()
        if not lista:
            self.vm_grade = None
            self.vm_avisos = {'msgs': [], 'bad': []}
            self.baixar_ok = False
            return
        offs = [self.final_off(e, a, m) for e in lista]
        bad = self.validar(lista, offs, a, m)
        nd = ndias(a, m)
        self.vm_avisos = {'msgs': list(msgs), 'bad': bad}
        dias = range(1, nd + 1)

        def cls(d):
            x = dow_of(a, m, d)
            return ('sun' if x == 0 else '') + (' w' if x == self.INI else '')

        cnt_off = [sum(1 for o in offs if d in o) for d in dias]  # fora do trabalho (folga + férias)
        cnt_fer = [sum(1 for e in lista if fer_dia(e, a, m, d)) for d in dias]
        cnt = [x - y for x, y in zip(cnt_off, cnt_fer)]  # só folgas
        tem_fer = any(cnt_fer)
        ini_mes, fim_mes = f'{a}-{m + 1:02d}-01', f'{a}-{m + 1:02d}-{nd:02d}'

        def fer_txt(e):
            fi = e.get('fi')
            if not fi:
                return ''
            fim = e.get('ff') or fi

            def f(x):
                return '/'.join(x.split('-')[::-1][:2])
            return f' · férias {f(fi)} a {f(fim)}' if fi <= fim_mes and fim >= ini_mes else ''

        linhas = []
        for e, off in zip(lista, offs):
            md = self.modo(e)
            info = (f" · {['7x0', '6x1', '5x2'][e['escala']]}"
                    + (' · dom. folga' if e['escala'] and md == 'folga' else '')
                    + (' · trabalhou último dom.' if self.ult_ef(e) else '') + fer_txt(e))
            celulas = []
            for d in dias:
                lay = self.layer(e, a, m, d)
                x = dow_of(a, m, d)
                celulas.append({
                    'd': d, 'title': 'Férias' if lay == 'fer' else 'Clique para marcar ou tirar a folga',
                    'cls': ('f ' + lay if lay else ('sun' if x == 0 else '')) + (' w' if x == self.INI else ''),
                    'txt': 'FÉ' if lay == 'fer' else 'FE' if lay == 'extra' else 'F' if lay else ''})
            linhas.append({'idx': self.idx_de(e), 'nome': e['nome'], 'info': info, 'falta': self.faltando(e),
                           'ent': e.get('ent', ''), 'int': e.get('int') or '01:30', 'sai': e.get('sai', ''),
                           'celulas': celulas, 'folgas': sum(1 for d in dias if d in off and not fer_dia(e, a, m, d)),
                           'sep': bool(e.get('sep'))})
        rodape = [('Em folga no dia', cnt), ('Trabalhando', [len(lista) - c for c in cnt_off])]
        if tem_fer:
            rodape.append(('Em férias', [c or '' for c in cnt_fer]))
        self.vm_grade = {
            'cab': [{'cls': cls(d), 'letra': DOW[dow_of(a, m, d)][0], 'd': d} for d in dias],
            'cls': [cls(d) for d in dias], 'linhas': linhas, 'rodape': rodape}
        self.baixar_ok = True
        self.guarda_esc()
        self.guarda_hist()
        self.render_hist()

    def render_hist(self) -> None:
        self.calc_carry()
        a, m, lista = self.ctx()
        pa, pm = (a if m else a - 1), (m + 11) % 12
        ls = ndias(pa, pm)
        while dow_of(pa, pm, ls) != 0:
            ls -= 1
        data = f'{ls:02d}/{pm + 1:02d}'
        com = [e for e in lista if e['nome'] in self.CARRY]
        trab = [e['nome'] for e in com if not self.CARRY[e['nome']]['sf']]
        if com:
            sub = (f"Último domingo: {data}. Trabalharam: {', '.join(trab) if trab else 'ninguém'}. O rodízio de domingo "
                   f"e o limite de dias seguidos de {MESES[m]} partem daqui; a coluna “Trabalhou último dom.” da tabela "
                   f"de funcionários já vem preenchida com esta informação; mude só se for diferente "
                   f"(vale apenas para este mês).")
        else:
            sub = (f"Sem escala de {MESES[pm]} no histórico: marque na tabela de funcionários, em “Trabalhou último "
                   f"dom.”, quem trabalhou o último domingo de {MESES[pm]} ({data}). Os meses seguintes passam a "
                   f"seguir a escala deste.")
        linhas = []
        for e in lista:
            c = self.CARRY.get(e['nome'])
            if not c:
                linhas.append({'nome': e['nome'],
                               'vazio': '7x0, sem folga' if e['escala'] == 0 else 'sem escala do mês anterior'})
            else:
                linhas.append({'nome': e['nome'], 'data': data, 'sf': c['sf'], 'manual': self.ult_ef(e), 'w': c['w'],
                               'run': c['run'], 'dias': ' '.join(f'{d:02d}' for d in c['d']) or '—'})
        self.vm_hist = {'titulo': f'Fim de {MESES[pm]} {pa}: ponto de partida de {MESES[m]} {a}', 'sub': sub,
                        'linhas': linhas}

    def resposta(self) -> dict:
        todos, todosrod = self.sinc_todos()
        return {
            'versao': self.versao, 'ano': self.ano, 'mes': self.mes, 'cfg': self.cfg_obj(), 'papel': self.papel,
            'emps': self.vm_emps, 'nome_ch': max([12] + [len(e['nome'] or '') for e in self.emps]),
            'alvo_opcoes': [('all', 'Todos')] + [(str(i), e['nome'] or '(sem nome)') for i, e in enumerate(self.emps)],
            'alvo': self.alvo, 'todos': todos, 'todosrod': todosrod, 'comb': f'Combinação {self.SEMENTE + 1}',
            'grade': self.vm_grade, 'avisos': self.vm_avisos, 'hist': self.vm_hist, 'baixar': self.baixar_ok,
            'salvas': self.listar_salvas(), 'salva_atual': bool(self.store.get(self.chave_esc())),
            'status': self.status, 'foco_novo': self.foco_novo,
        }

    # ---------- ações da tela ----------
    def _checa_papel(self, tipo: str, dados: dict) -> None:
        if self.papel in ('admin', 'editor') or tipo in ('init', 'ver'):
            return  # Administrador e Edição: cadastrar e editar a escala
        if self.papel == 'consulta':
            raise SemPermissao  # Consulta: só ver (init/ver) e baixar

    def _aplica_ui(self, tipo: str, ui: dict) -> None:
        alvo = str(ui.get('alvo') or 'all')
        self.alvo = alvo if alvo == 'all' or (alvo.isdigit() and int(alvo) < len(self.emps)) else 'all'
        try:
            ano, mes = int(ui['ano']), int(ui['mes'])
        except (KeyError, TypeError, ValueError):
            return
        if not (1900 <= ano <= 2200 and 0 <= mes <= 11):
            return
        if tipo in ('init', 'mes'):
            self.ano, self.mes = ano, mes
        elif (ano, mes) != (self.ano, self.mes):  # outra aba mudou o mês: volta para o mês desta tela
            self.ano, self.mes = ano, mes
            self.novo_mes()

    def executar(self, corpo: dict, papel: str = 'admin') -> dict:
        tipo = corpo.get('tipo', 'ver')
        self.papel = papel if papel in PAPEIS else 'consulta'
        self.status = None
        self.foco_novo = False
        try:
            self._checa_papel(tipo, corpo)
        except SemPermissao:
            self.status = 'Sem permissão para esta ação.'
            self.render_emps()
            return self.resposta()
        self._aplica_ui(tipo, corpo.get('ui') or {})
        self.ctx()
        if tipo == 'input':  # grava já ao digitar (nome e matrícula), sem redesenhar a tela
            i, k = int(corpo['i']), corpo['k']
            if k in ('nome', 'mat') and 0 <= i < len(self.emps):
                lim = MAX_NOME if k == 'nome' else MAX_MAT
                self.emps[i][k] = str(corpo.get('valor', ''))[:lim]
                self.save()
                self.versao += 1
            return {'versao': self.versao}
        acao = getattr(self, f'acao_{tipo}', None)
        if acao is None:
            raise ValueError(f'ação desconhecida: {tipo}')
        acao(corpo)
        if tipo not in ('init', 'ver'):
            self.versao += 1
        self.render_emps()
        return self.resposta()

    def acao_init(self, _):
        for e in self.emps:
            ini(e)
        self.render_emps()
        if not self.ctx()[2]:
            self.desenhar()  # sem colaboradores: tela pronta para o cadastro da equipe
            return
        if not self.restaura_esc():
            self.rodar([1, 2, 3])

    def acao_ver(self, _):
        if self.vm_grade is None and self.ctx()[2]:
            self.desenhar()

    def acao_mes(self, _):
        self.novo_mes()

    def acao_change(self, c):
        i, k, valor = int(c['i']), c['k'], c.get('valor')
        e = self.emps[i]
        if k in ('fi', 'ff'):
            e[k] = valor or ''
            if k == 'fi':
                if not e['fi']:
                    e['ff'] = ''  # limpou o início: limpa o fim também
                else:
                    # 30 dias corridos de férias (início + 29 = 30 dias inclusive), padrão da CLT
                    try:
                        e['ff'] = (date.fromisoformat(e['fi']) + timedelta(days=29)).isoformat()
                    except ValueError:
                        e['ff'] = e['fi']
            elif e.get('fi') and e.get('ff') and e['ff'] < e['fi']:
                e['fi'] = e['ff']  # o fim não pode vir antes do início
            self.save()
            cobertos = self.propaga_ferias()  # espelha nos meses do período (ex.: jan e fev)
            self.render_emps()
            self.desenhar()
            if e.get('fi') and cobertos:
                meses = ', '.join(f'{MESES[m]} {a}' for a, m in cobertos)
                self.status = f'Férias de {e["nome"] or "colaborador"}: {e["fi"]} a {e.get("ff") or e["fi"]} (reflete em {meses}).'
            elif not e.get('fi'):
                self.status = 'Período de férias removido e atualizado nos meses salvos.'
            return
        if k in ('fixa', 'extra'):  # escolha manual é mantida pelas etapas
            e['s'][k] = None if valor in ('', None) else int(valor)
            e['s']['man'][k] = valor not in ('', None)
            e['s']['ovr'].clear()
        elif k in ('escala', 'domingo'):
            # só o campo pedido: não zera folgas já geradas (dom/fixa/extra/ovr)
            e[k] = int(valor) if k == 'escala' else valor
            if e['escala'] == 0:
                e['domingo'] = 'trabalha'
            if k == 'escala':
                self.ajusta_saida(e)  # dias de trabalho mudaram: a jornada/dia e a saída mudam
            self.render_emps()
        elif k == 'rod':
            e['rod'] = int(valor)
            self.save()
            if e['s']['dom'] is not None:
                self.rodar([1], [i])  # refaz só os domingos dessa pessoa
                return
        elif k == 'mulher':
            e['mulher'] = bool(valor)
            e['mulherMan'] = True
            if e['mulher']:
                e['rod'] = 2  # mulher puxa 1 por 1 automaticamente
            self.save()
            if e['s']['dom'] is not None:
                self.rodar([1], [i])
                return
            self.render_emps()
        elif k in ('ult', 'sep'):
            e[k] = bool(valor)
            if k == 'ult':
                e['ultMes'] = self.chave_mes()
            self.save()
            if k == 'ult':
                tinha = e['s']['dom'] is not None
                # não chama ini(): mantém fixa/extra manuais; só redistribui o que a regra de domingo exige
                outros = [j for j, o in enumerate(self.emps) if j != i and o['s']['dom'] is not None
                          and o['escala'] > 0 and o['domingo'] == 'trabalha' and not self.ult_ef(o)]
                if outros:
                    self.rodar([1], outros)
                if tinha:
                    self.rodar([1, 2, 3], [i])
                    return
                self.render_emps()
            self.desenhar()
            return
        else:
            txt = '' if valor is None else str(valor)
            if k == 'nome':
                txt = txt[:MAX_NOME]
            elif k == 'mat':
                txt = txt[:MAX_MAT]
            e[k] = txt
            if k in ('ent', 'int'):
                self.ajusta_saida(e)  # saída acompanha entrada e intervalo
            if k == 'nome':
                if not e.get('mulherMan'):  # nome feminino puxa 1 por 1 automaticamente
                    mu = eh_mulher(e['nome'])
                    if mu != bool(e.get('mulher')):
                        e['mulher'] = mu
                        if mu:
                            e['rod'] = 2
                        self.save()
                        if e['s']['dom'] is not None:
                            self.rodar([1], [i])
                            return
                        self.render_emps()
                if e['nome'].strip() and e['s']['dom'] is None:  # funcionário novo: já entra com folgas geradas
                    self.save()
                    self.rodar([1, 2, 3], [i])
                    return
        self.save()
        self.desenhar()

    def acao_ferx(self, c):
        e = self.emps[int(c['i'])]
        e['fi'] = ''
        e['ff'] = ''
        self.save()
        self.propaga_ferias()
        self.render_emps()
        self.desenhar()
        self.status = f'Férias de {e["nome"] or "colaborador"} limpas (atualizado nos meses salvos).'

    def acao_del(self, c):
        del self.emps[int(c['i'])]
        self.save()
        self.render_emps()
        self.desenhar()

    def acao_add(self, _):
        if len(self.emps) >= MAX_EMPS:
            self.status = f'Limite de {MAX_EMPS} colaboradores atingido.'
            self.render_emps()
            return
        self.emps.append(ini({'nome': '', 'mat': '', 'ent': '07:00', 'int': self.cfg['int'], 'sai': '15:50',
                              'escala': 1, 'domingo': 'folga', 'rod': 3, 'ult': False, 'sep': False}))
        self.save()
        self.render_emps()
        self.desenhar()
        self.foco_novo = True

    def acao_todos(self, c):
        v = str(c.get('valor') or '')
        if v == '':
            return
        for e in self.emps:
            e['escala'] = int(v)
            if e['escala'] == 0:
                e['domingo'] = 'trabalha'
            self.ajusta_saida(e)  # só jornada/saída; não apaga a grade já gerada
        self.save()
        self.render_emps()
        self.desenhar()

    def acao_todosrod(self, c):
        v = str(c.get('valor') or '')
        if v == '':
            return
        for e in self.emps:
            if not e.get('mulher'):  # mulher segue 1 por 1
                e['rod'] = int(v)
        self.save()
        # só redistribui domingos de quem já tem escala; fixa/extra permanecem
        idx = [i for i, e in enumerate(self.emps) if e['s']['dom'] is not None]
        if idx:
            self.rodar([1], idx)
        else:
            self.render_emps()
            self.desenhar()

    def acao_passo(self, c):
        passos = [int(n) for n in c['passos']]
        if passos not in ([1], [2], [3], [1, 2, 3]):
            raise ValueError('passos inválidos')
        self.rodar(passos)

    def acao_outra(self, c):
        self.outra_comb(-1 if int(c.get('dir', 1)) < 0 else 1)

    def acao_limpar(self, _):
        for i in self.alvos():
            ini(self.emps[i])
        self.render_emps()
        self.desenhar()

    def acao_salvar(self, _):
        """Grava a equipe da tela e a grade do mês em “Escalas salvas”; a tela permanece igual.

        Se a escala ainda não foi gerada (só preencheu Funcionários), gera automaticamente e depois salva.
        """
        if not self.ctx()[2]:
            self.status = 'Não há colaboradores para salvar. Preencha pelo menos um nome em Funcionários.'
            return
        self.save()  # garante os dados de Funcionários no banco antes de gerar/gravar
        gerou = False
        if any(self.faltando(e) for e in self.ctx()[2]) or self.vm_grade is None:
            # preencheu a equipe mas ainda não rodou as etapas: monta a escala e segue o salvamento
            self.rodar([1, 2, 3], list(range(len(self.emps))))
            gerou = True
        self.guarda_esc(na_lista=True)  # entra na lista “Escalas salvas”
        self.guarda_hist()
        cobertos = self.propaga_ferias()  # férias cadastradas passam a valer em todos os meses do período
        # meses do período que já têm escala gravada: ficam na lista para abrir com FÉ
        for a, m in cobertos:
            if self.store.get(self.chave_esc(a, m)):
                self.marca_salva(a, m)
        self.render_emps()  # Funcionários e grade continuam na tela
        n = len(self.ctx()[2])
        extra = ' A escala foi gerada automaticamente.' if gerou else ''
        fer = ''
        if cobertos:
            fer = ' Férias refletidas em: ' + ', '.join(f'{MESES[m]} {a}' for a, m in cobertos) + '.'
        self.status = (f'Escala de {MESES[self.mes]} {self.ano} salva com {n} colaborador(es).{extra} '
                       f'Aparece em “Escalas salvas”.{fer}')

    def acao_abrir(self, c):
        """Abre uma escala salva e coloca a equipe e a grade na tela (Funcionários + Escala)."""
        try:
            a, m = int(c['ano']), int(c['mes'])
        except (KeyError, TypeError, ValueError):
            self.status = 'Escolha uma escala salva para abrir.'
            return
        if not (1900 <= a <= 2200 and 0 <= m <= 11):
            self.status = 'Mês inválido.'
            return
        z = self.store.get_json(self.chave_esc(a, m))
        if not z:
            self.status = f'Não há escala salva de {MESES[m]} {a}.'
            return
        self.ano, self.mes = a, m
        self.carry_chave = ''
        if self.aplica_esc_salva(z):
            self.status = (f'Escala de {MESES[m]} {a} aberta: funcionários e folgas restaurados na tela. '
                           f'Pode alterar e clicar em Salvar escala de novo.')
            return
        # formato antigo (só folgas, sem equipe completa)
        self.novo_mes()
        if self.vm_grade is None:
            self.desenhar()
        self.status = f'Escala de {MESES[m]} {a} aberta.'

    def acao_apagar_salva(self, c):
        """Remove a escala selecionada (ou todas) de “Escalas salvas”. A equipe na tela permanece."""
        if str(c.get('todas') or '') in ('1', 'true', 'True'):
            n = self.apaga_todas_salvas()
            self.render_emps()
            self.status = ('Nenhuma escala salva para limpar.' if n == 0 else
                           f'{n} escala(s) salva(s) removida(s) da lista. A tela atual não foi alterada.')
            return
        try:
            a, m = int(c['ano']), int(c['mes'])
        except (KeyError, TypeError, ValueError):
            self.status = 'Escolha uma escala salva para remover.'
            return
        if not (1900 <= a <= 2200 and 0 <= m <= 11):
            self.status = 'Mês inválido.'
            return
        if not self.apaga_salva(a, m):
            self.status = f'Não há escala salva de {MESES[m]} {a} para remover.'
            self.render_emps()
            return
        self.render_emps()
        self.status = (f'Escala de {MESES[m]} {a} removida de “Escalas salvas”. '
                       f'A equipe e a grade na tela permanecem.')

    def acao_seguintes(self, c):
        """Continua a escala deste mês nos meses seguintes: mesmas folgas fixas e extras, rodízio de domingo de onde parou."""
        if any(self.faltando(e) for e in self.ctx()[2]):
            self.status = 'Gere a escala do mês atual (etapas 1 a 3) antes de gerar os próximos.'
            return
        try:
            n = int(c.get('n') or 3)
        except (TypeError, ValueError):
            n = 3
        n = max(1, min(12, n))
        a0, m0 = self.ano, self.mes
        nomes = []
        self.guarda_esc(na_lista=True)
        self.guarda_hist()  # o mês atual é o ponto de partida (folgas e domingos)
        for k in range(1, n + 1):
            y, mm = divmod(m0 + k, 12)
            self.ano, self.mes = a0 + y, mm
            self.carry_chave = ''  # força usar o mês anterior acabado de gerar
            for e in self.emps:
                ini(e)
            # rodar → calc_carry: mantém fixa/extra do mês anterior (escala-fx) e o rodízio de domingo
            self.rodar([1, 2, 3], list(range(len(self.emps))))
            self.guarda_esc(na_lista=True)  # desenhar já persistiu o mês; marca na lista explícita
            nomes.append(f'{MESES[self.mes]} {self.ano}')
        self.ano, self.mes = a0, m0
        self.carry_chave = ''
        self.novo_mes()
        self.status = (f"Geradas e salvas a partir de {MESES[m0]} {a0}: {', '.join(nomes)}. "
                       f"Mesmas folgas fixas/extras e rodízio de domingo do mês base. "
                       f"Use “Escalas salvas” para abrir cada mês.")

    def acao_celula(self, c):
        """Clique na célula marca ou tira a folga (guarda só a diferença para a base calculada)."""
        a, m, _ = self.ctx()
        e, d = self.emps[int(c['i'])], int(c['d'])
        if fer_dia(e, a, m, d):
            return  # dia de férias não se marca
        quer = not self.layer(e, a, m, d)
        if quer == bool(self.base_layer(e, a, m, d)):
            e['s']['ovr'].pop(d, None)
        else:
            e['s']['ovr'][d] = quer
        self.desenhar()

    def acao_cfg(self, c):
        campo, valor = c['campo'], str(c.get('valor') or '')
        if campo == 'setor':
            self.cfg['setor'] = valor
            self.save_cfg()
        elif campo == 'semana' and valor in ('0', '1'):
            # só o início da semana: não regenera nem apaga folgas (use Gerar tudo se quiser redistribuir)
            self.cfg['semana'] = valor
            self.INI = int(valor)
            self.save_cfg()
            self.render_emps()
            self.desenhar()
        elif campo == 'horas' and valor in ('44', '42', '40'):
            self.cfg['horas'] = valor
            self.save_cfg()
            for e in self.emps:
                self.ajusta_saida(e)
            self.save()
            self.render_emps()
            self.desenhar()
        elif campo == 'intgeral' and valor in INTERVALOS:
            self.cfg['int'] = valor
            self.save_cfg()
            for e in self.emps:  # intervalo geral vale para todos; depois dá para ajustar por pessoa
                e['int'] = valor
                self.ajusta_saida(e)
            self.save()
            self.render_emps()
            self.desenhar()
