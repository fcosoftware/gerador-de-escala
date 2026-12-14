"""Algoritmo da escala de folga.

Convenções (iguais às do app original):
- mês ``m`` de 0 a 11 e dia da semana de 0 (domingo) a 6 (sábado);
- ``e["escala"]``: 0 = 7x0, 1 = 6 por 1, 2 = 5 por 2; ``e["domingo"]``: "folga" | "trabalha";
- ``e["s"]`` = {dom: DomSet de domingos de folga | None, fixa: 1..6 | None, extra: 1..6 | None,
  man: {fixa, extra} (escolhas manuais), ovr: {dia: bool} (edição manual na grade)}.
"""
from __future__ import annotations

import calendar
import math
import re
import unicodedata
from datetime import date, timedelta
from functools import lru_cache

MESES = ['Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho', 'Julho', 'Agosto',
         'Setembro', 'Outubro', 'Novembro', 'Dezembro']
DOW = ['DOM', 'SEG', 'TER', 'QUA', 'QUI', 'SEX', 'SAB']


@lru_cache(maxsize=None)
def dow_of(a: int, m: int, d: int) -> int:
    """Dia da semana (0 = domingo); ``d`` fora do mês cai no mês vizinho, como ``new Date(a, m, d)``."""
    y, mm = divmod(m, 12)
    return ((date(a + y, mm + 1, 1) + timedelta(days=d - 1)).weekday() + 1) % 7


@lru_cache(maxsize=None)
def ndias(a: int, m: int) -> int:
    y, mm = divmod(m, 12)
    return calendar.monthrange(a + y, mm + 1)[1]


class DomSet(set):
    """Domingos de folga do mês; guarda o ciclo do rodízio (P, p, n) para o mês seguinte."""

    def __init__(self, itens=(), P=None, p=None, n=None):
        super().__init__(itens)
        self.P, self.p, self.n = P, p, n


def ini(e: dict) -> dict:
    e['s'] = {'dom': None, 'fixa': None, 'extra': None, 'man': {'fixa': False, 'extra': False}, 'ovr': {}}
    return e


def js_round(x: float) -> int:
    return math.floor(x + 0.5)


# detecta nome feminino pelo primeiro nome: lista de nomes comuns + terminação em A (menos exceções masculinas);
# pode ser corrigido na caixa "Mulher"
FEM = set(
    "MARIA ANA JULIA JULIANA FERNANDA PATRICIA ALINE SANDRA CAMILA AMANDA BRUNA JESSICA LETICIA LUCIANA VANESSA "
    "CARLA CRISTINA CLAUDIA ADRIANA SIMONE TATIANE TATIANA RAQUEL RENATA ROBERTA DEBORA DANIELA DANIELE ELAINE "
    "ELIANE ELIZABETH FABIANA FABIOLA FLAVIA GABRIELA GISELE GISELLE HELENA IRENE ISABEL ISABELA ISABELLA JANAINA "
    "JAQUELINE JOANA JOSIANE KAREN KATIA LARISSA LAURA LIDIA LUANA LUCIA LUIZA LUISA MARCIA MARIANA MARINA MICHELE "
    "MICHELLE MONICA NATALIA NATALIE PAULA PRISCILA ROSANA ROSANGELA ROSE SABRINA SAMANTA SILVIA SONIA SUELI SUELEN "
    "TAIS TALITA THAIS VALERIA VERA VIVIAN VIVIANE YASMIN ALICE BEATRIZ CAROLINA CAROLINE CECILIA CELIA CINTIA "
    "DENISE EDNA ELISA ELISANGELA ELIANA EMILIA ERIKA ESTER EVELYN GLAUCIA GRAZIELA INES IVONE JOICE LIGIA LILIAN "
    "LIVIA LORENA LUCIENE MAIARA MARLENE MIRIAM NADIA NEUSA NICOLE OLIVIA PAMELA REGINA RITA ROSELI SARA SHEILA "
    "SOLANGE TEREZA VANDA VERONICA ZILDA MARTA MARLI MARILDA NILDA NEIDE NAIARA KELLY KELLEN JULIETA ELIETE LEILA "
    "LENI LUCILENE".split(' '))
MASC_A = {'LUCA', 'JOSHUA', 'JHONATA', 'JONATA', 'JONATHA', 'NICOLA', 'JOTA'}


def eh_mulher(nome) -> bool:
    s = unicodedata.normalize('NFD', str(nome or ''))
    s = ''.join(c for c in s if not ('\u0300' <= c <= '\u036f')).upper().strip()
    p = (s.split() or [''])[0]
    return p in FEM or (len(p) > 2 and p.endswith('A') and p not in MASC_A)


# jornada diária = horas semanais ÷ dias trabalhados na semana (7 − folgas); saída esperada = entrada + jornada + intervalo
def hm(s):
    m = re.fullmatch(r'(\d{1,2}):(\d{2})', str(s or '').strip())
    return int(m[1]) * 60 + int(m[2]) if m else None


def fmtm(n) -> str:
    return f'{math.floor(n / 60):02d}:{js_round(n % 60):02d}'


def jornada_info(e: dict, horas: int) -> dict:
    dias = 7 - e['escala']
    j = horas * 60 / dias
    ent, sai, it = hm(e.get('ent')), hm(e.get('sai')), hm(e.get('int'))
    esp = None if ent is None or it is None else fmtm((ent + j + it) % 1440)
    ok = None if None in (ent, sai, it) else ((sai - ent + 1440) % 1440 - it == j)
    dica = f'{horas}h por semana ÷ {dias} dias = {fmtm(j)} por dia' + (f'. Saída esperada: {esp}' if esp else '')
    return {'txt': fmtm(j), 'esp': esp, 'ok': ok, 'dica': dica}


def rod_of(e: dict) -> int:
    """Rodízio de domingo: 3 (2 por 1: trabalha 2, folga 1) ou 2 (1 por 1); mulher sempre 1 por 1."""
    return 2 if e.get('mulher') else (2 if e.get('rod') == 2 else 3)


def lim_seg(e: dict) -> int:
    """Máximo de dias seguidos trabalhando: 6 por 1 = 6, 5 por 2 = 5."""
    return 5 if e['escala'] == 2 else 6


def fl(off: set, c: dict | None, d: int) -> bool:
    """Folga no dia d; d < 1 = dias do mês anterior (só se houver carry)."""
    return d in off if d >= 1 else bool(c and c['t'][6 + d])


def fer_dia(e: dict, a: int, m: int, d: int) -> bool:
    """Férias (e.fi até e.ff, datas AAAA-MM-DD): o dia é de descanso para as regras, mas não conta como folga."""
    fi = e.get('fi')
    if not fi:
        return False
    k = f'{a}-{m + 1:02d}-{d:02d}'
    return fi <= k <= (e.get('ff') or fi)


def mulberry32(t: int):
    t &= 0xFFFFFFFF

    def imul(x, y):
        return (x * y) & 0xFFFFFFFF

    def r():
        nonlocal t
        t = (t + 0x6D2B79F5) & 0xFFFFFFFF
        x = imul(t ^ (t >> 15), 1 | t)
        x = ((x + imul(x ^ (x >> 7), 61 | x)) & 0xFFFFFFFF) ^ x
        return ((x ^ (x >> 14)) & 0xFFFFFFFF) / 4294967296

    return r


def embaralha(xs, r):
    v = list(xs)
    for i in range(len(v) - 1, 0, -1):
        j = math.floor(r() * (i + 1))
        v[i], v[j] = v[j], v[i]
    return v


class Motor:
    """Regras da escala. Guarda o contexto global que o algoritmo consulta."""

    def __init__(self):
        self.MESKEY = ''               # mês em exibição (a-m)
        self.TB = list(range(7))       # ordem de desempate entre dias/ciclos; a busca de combinações embaralha
        # fim do mês anterior por pessoa (chave = nome): {run: dias seguidos trabalhados no fim,
        # w: domingos seguidos trabalhados no fim, sf: último domingo foi folga, t: folga nos 7 últimos dias, fx, d}
        self.CARRY: dict[str, dict] = {}
        self.INI = 1                   # início da semana: 1 = segunda (seg a dom), 0 = domingo (dom a sáb)

    # com histórico, a marcação manual vale só no mês em que foi feita
    def ult_ef(self, e) -> bool:
        return bool(e.get('ult')) and (e['nome'] not in self.CARRY or e.get('ultMes') == self.MESKEY)

    # quem trabalhou o último domingo do mês anterior alterna: 1 folga, 1 trabalha
    def modo(self, e) -> str:
        return 'trabalha' if self.ult_ef(e) else e['domingo']

    def precisa_fixa(self, e) -> bool:
        return e['escala'] == 2 or (e['escala'] == 1 and self.modo(e) == 'trabalha')

    def precisa_extra(self, e) -> bool:
        return e['escala'] == 2 and self.modo(e) == 'trabalha'

    def faltando(self, e) -> list[str]:
        s = e['s']
        r = []
        if s['dom'] is None:
            r.append('domingos')
        if self.precisa_fixa(e) and s['fixa'] is None:
            r.append('fixa')
        if self.precisa_extra(e) and s['extra'] is None:
            r.append('extra')
        return r

    @staticmethod
    def carga(others, x) -> int:
        return sum(1 for o in others if o['s']['fixa'] == x) + sum(1 for o in others if o['s']['extra'] == x)

    def dist_domingos(self, e, others, a, m) -> DomSet:
        su = [d for d in range(1, ndias(a, m) + 1) if dow_of(a, m, d) == 0]
        if e['escala'] == 0:
            return DomSet()
        if self.modo(e) == 'folga':
            return DomSet(su)
        P = rod_of(e)  # folga nos domingos de índice i com i % P == p
        c = self.CARRY.get(e['nome'])
        ov = bool(c) and e.get('ultMes') == f'{a}-{m}'  # marcação manual vale só no mês em que foi feita
        if e.get('ult') and (not c or ov):
            p = 0  # trabalhou o último domingo: folga o 1º
        elif ov:
            p = P - 1  # informado que folgou o último domingo
        elif c:
            # continua o rodízio de onde o mês anterior parou; quem já trabalhou o máximo seguido folga no 1º domingo
            p = 0 if c['w'] >= P - 1 else P - 1 - c['w']
        elif any(self.ult_ef(o) and o['escala'] > 0 for o in others):
            p = P - 1  # há marcados: os demais seguem o ciclo (último foi folga)
        else:
            cnt = [sum(1 for o in others if o['s']['dom'] is not None and s in o['s']['dom']) for s in su]
            ordem = sorted(range(P), key=lambda x: self.TB[x])
            p = min(ordem, key=lambda q: sum(cnt[i] for i in range(len(su)) if i % P == q))
        # guarda o ciclo para saber se o 1º domingo do mês seguinte é folga
        return DomSet((s for i, s in enumerate(su) if i % P == p), P=P, p=p, n=len(su))

    def cand_extra(self, others, f) -> list[int]:
        return sorted((x for x in range(1, 7) if x != f),
                      key=lambda x: (self.carga(others, x), abs(x - f), self.TB[x]))

    def extra_ok(self, e, f, x, a, m) -> bool:
        t = {**e, 's': {**e['s'], 'fixa': f, 'extra': x, 'ovr': {}}}
        return not self.validar([t], [self.final_off(t, a, m)], a, m)

    def dist_fixa(self, e, others, a, m):
        """Dia útil com menos folgas até agora; no 5 por 2 que trabalha domingo, só aceita a fixa
        para a qual existe uma extra que respeite o limite de dias seguidos."""
        if not self.precisa_fixa(e):
            return None
        s = e['s']
        c = self.CARRY.get(e['nome'])
        fx = c and c.get('fx')  # mantém a fixa e a extra do mês anterior enquanto continuam válidas
        if fx and fx[0]:
            x = (s['extra'] if s['man']['extra'] and s['extra'] is not None else fx[1]) if self.precisa_extra(e) else None
            if (not self.precisa_extra(e) or (x and x != fx[0])) and self.extra_ok(e, fx[0], x, a, m):
                return fx[0]
        dias = sorted(range(1, 7), key=lambda x: (self.carga(others, x), self.TB[x]))
        if not self.precisa_extra(e):
            return next((f for f in dias if self.extra_ok(e, f, None, a, m)), dias[0])

        def cand(f):  # extra escolhida à mão é respeitada
            if s['man']['extra'] and s['extra'] is not None:
                return [s['extra']] if s['extra'] != f else []
            return self.cand_extra(others, f)

        return next((f for f in dias if any(self.extra_ok(e, f, x, a, m) for x in cand(f))), dias[0])

    def dist_extra(self, e, others, a, m):
        """Dia com menos folgas que mantenha a escala válida; empate prefere dia colado na fixa."""
        f = e['s']['fixa']
        if f is None:
            return None
        c = self.CARRY.get(e['nome'])
        fx = c and c.get('fx')
        if fx and fx[1] and fx[1] != f and self.extra_ok(e, f, fx[1], a, m):
            return fx[1]
        cands = self.cand_extra(others, f)
        return next((x for x in cands if self.extra_ok(e, f, x, a, m)), cands[0])

    def base_layer(self, e, a, m, d):
        s = e['s']
        x = dow_of(a, m, d)
        dm = s['dom']
        if x == 0:
            return 'dom' if dm is not None and d in dm else None

        # domingo de folga da semana deste dia (seg–dom: o domingo do fim; dom–sáb: o domingo do início);
        # fora do mês vale o ciclo do rodízio
        def dom_folga():
            if self.INI == 1:
                sd = d + 7 - x
                if sd <= ndias(a, m):
                    return sd in dm
                return dm.n % dm.P == dm.p if dm.P else True  # 1º domingo do mês seguinte
            sd = d - x
            if sd >= 1:
                return sd in dm
            c = self.CARRY.get(e['nome'])
            # último domingo do mês anterior: marcação manual, senão o que o mês anterior fez
            return (not e.get('ult')) if (not c or e.get('ultMes') == f'{a}-{m}') else c['sf']

        # 5 por 2 que trabalha domingo com a fixa colada no domingo da semana (sábado na seg–dom, segunda na dom–sáb):
        # na semana com domingo de folga essa fixa trabalha e a folga vai para a outra ponta da semana
        cola, ponta = (6, 1) if self.INI == 1 else (1, 6)
        if dm is not None and s['fixa'] == cola and self.precisa_extra(e):
            if x == cola:
                return None if dom_folga() else 'fixa'
            if x == ponta and dom_folga():
                return 'extra'
        if s['fixa'] == x:
            return 'fixa'
        if s['extra'] != x:
            return None
        # a extra vale na semana cujo domingo é de trabalho
        if dm is None:
            return 'extra'
        return None if dom_folga() else 'extra'  # semana com domingo de folga: o domingo ocupa o lugar da extra

    def layer(self, e, a, m, d):
        if fer_dia(e, a, m, d):
            return 'fer'
        o = e['s']['ovr'].get(d)
        if o is True:
            return 'man'
        if o is False:
            return None
        return self.base_layer(e, a, m, d)

    def final_off(self, e, a, m) -> set[int]:
        return {d for d in range(1, ndias(a, m) + 1) if self.layer(e, a, m, d)}

    def validar(self, lista, offs, a, m) -> list[str]:
        """Problemas só de quem já tem todas as etapas."""
        nd = ndias(a, m)
        bad = []
        for e, off in zip(lista, offs):
            if self.faltando(e):
                continue
            esc, nome = e['escala'], e['nome']
            cr = self.CARRY.get(nome)
            run, mx = (cr['run'] if cr else 0), 0
            for d in range(1, nd + 1):
                run = 0 if d in off else run + 1
                mx = max(mx, run)
            lim = lim_seg(e)  # 6 por 1: máx. 6 dias seguidos; 5 por 2: máx. 5
            nesc = '5 por 2' if esc == 2 else '6 por 1'
            if esc > 0 and mx > lim:
                bad.append(f'{nome}: {mx} dias seguidos sem folga (máximo {lim} na escala {nesc})')
            # semana completa (seg–dom ou dom–sáb); a que vem do mês anterior conta as folgas de lá
            s = -5 if cr else 1
            while s + 6 <= nd:
                if dow_of(a, m, s) == self.INI:
                    c = sum(1 for d in range(s, s + 7) if fl(off, cr, d))
                    if esc > 0 and c < esc:
                        bad.append(f'{nome}: semana de {s} a {s + 6} com {c} folga(s), trabalha {7 - c} dias '
                                   f'(máximo {7 - esc} no {nesc})')
                s += 1
            md = self.modo(e)
            if md == 'folga' and esc > 0:
                for d in range(1, nd + 1):
                    if dow_of(a, m, d) == 0 and d not in off:
                        bad.append(f'{nome}: trabalha domingo {d}')
            if md == 'trabalha' and esc > 0:  # rodízio: no 2 por 1 folga 1 domingo a cada 3; no 1 por 1, 1 a cada 2
                P = rod_of(e)
                ov = bool(cr) and e.get('ultMes') == f'{a}-{m}'
                w = (P - 1 if e.get('ult') else 0) if (not cr or ov) else cr['w']
                mxw = 0
                for d in range(1, nd + 1):
                    if dow_of(a, m, d) == 0:
                        w = 0 if d in off else w + 1
                        mxw = max(mxw, w)
                if mxw > P - 1:
                    bad.append(f'{nome}: {mxw} domingos seguidos trabalhados (máximo {P - 1} no rodízio '
                               f'{"2 por 1" if P == 3 else "1 por 1"})')
        return bad

    def div_dias(self, e, a, m) -> list[str]:
        """Divergências nos dias trabalhados: semana completa com mais ou menos dias que o da escala,
        ou mais dias seguidos que o limite."""
        if e['escala'] == 0 or self.faltando(e):
            return []
        off = self.final_off(e, a, m)
        nd = ndias(a, m)
        esp = 7 - e['escala']
        r = []
        cr = self.CARRY.get(e['nome'])
        run, mx = (cr['run'] if cr else 0), 0
        d = -5 if cr else 1
        while d + 6 <= nd:
            if dow_of(a, m, d) == self.INI and not any(d + k >= 1 and fer_dia(e, a, m, d + k) for k in range(7)):
                t = sum(1 for k in range(d, d + 7) if not fl(off, cr, k))
                # 6 por 1 que trabalha domingo: na semana do domingo de folga a fixa continua
                # (sem ela passaria de 6 dias seguidos, OJ 410 TST), então 5 dias é esperado
                mn = esp - 1 if (e['escala'] == 1 and self.modo(e) == 'trabalha'
                                 and fl(off, cr, d + 6 if self.INI == 1 else d)) else esp
                # semana que vem do mês anterior: folga a mais (fixa que mudou de dia) não é problema
                if t > esp or (d >= 1 and t < mn):
                    r.append(f'semana de {d} a {d + 6} trabalha {t} dias (esperado {esp})')
            d += 1
        for d in range(1, nd + 1):
            run = 0 if d in off else run + 1
            mx = max(mx, run)
        if mx > lim_seg(e):
            r.append(f'{mx} dias seguidos (máximo {lim_seg(e)})')
        return r
