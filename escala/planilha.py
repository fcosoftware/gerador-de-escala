"""Exportação da escala do mês para .xlsx (mesmo layout da planilha modelo)."""
from __future__ import annotations

import io
import re

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.page import PageMargins

from .motor import DOW, MESES, dow_of, fer_dia, ndias

GRAY, HEAD = 'FFB7B7B7', 'FF000000'
COR = {'dom': 'FF1F6F5C', 'fixa': 'FF2F5F9E', 'extra': 'FFA05A12', 'man': 'FF6B4FA0', 'fer': 'FFB03A5A'}  # cores da grade
CM = 2.54
_lado = Side(style='thin')
BD = Border(top=_lado, left=_lado, bottom=_lado, right=_lado)
CTR = Alignment(horizontal='center', vertical='center')
MEIO = Alignment(vertical='center')


def _fill(c):
    return PatternFill(fill_type='solid', fgColor=c, bgColor=c)


def _cm_w(cm):
    """Largura em cm da planilha modelo -> unidade de coluna do Excel."""
    return (cm / CM * 96 - 5) / 7


def _f_c(sz, color='FF000000', bold=False):
    return Font(name='Calibri', size=sz, bold=bold, color=color)


def _f_b(sz, color='FF000000'):
    return Font(name='Cambria', size=sz, bold=True, color=color)


def gerar_planilha(app) -> tuple[str, bytes]:
    ano, mes, lista = app.ctx()
    offs = [app.final_off(e, ano, mes) for e in lista]
    nd = ndias(ano, mes)
    setor = app.cfg['setor'].strip()

    def dow(d):
        return dow_of(ano, mes, d)

    wb = Workbook()
    ws = wb.active
    ws.title = MESES[mes].upper()

    ws.cell(1, 1).value = f'ESCALA DE FOLGA {MESES[mes].upper()} – {setor.upper()}'
    for i, t in enumerate(['N°', 'Matrícula', 'Nome', 'Entrada', 'Intervalo', 'Saída']):
        ws.cell(2, i + 1).value = t
    for c in range(1, 7):
        for r in (1, 2):
            x = ws.cell(r, c)
            x.fill, x.font, x.alignment, x.border = _fill(HEAD), _f_b(16, 'FFFFFFFF'), CTR, BD
    ws.merge_cells('A1:F1')
    for d in range(1, nd + 1):
        c, s = 6 + d, dow(d) == 0
        a, b = ws.cell(1, c), ws.cell(2, c)
        a.value, b.value = DOW[dow(d)], d
        a.fill = _fill(GRAY if s else 'FFB2B2B2')
        b.fill = _fill(GRAY if s else 'FFFFFFFF')
        for x in (a, b):
            x.font, x.alignment, x.border = _f_b(17), CTR, BD
        ws.column_dimensions[get_column_letter(c)].width = _cm_w(1.552)

    rr = 3
    for i, e in enumerate(lista):
        r = rr
        rr += 2 if e.get('sep') else 1
        mat = e.get('mat', '')
        mat = int(mat) if re.fullmatch(r'\d+', mat or '') else mat
        for j, v in enumerate([i + 1, mat, e['nome'], e.get('ent', ''), e.get('int') or '01:30', e.get('sai', '')]):
            x = ws.cell(r, j + 1)
            x.value, x.border, x.font = v, BD, _f_c(16)
            x.alignment = MEIO if j == 2 else CTR
        for d in range(1, nd + 1):
            x = ws.cell(r, 6 + d)
            x.border, x.alignment, x.font = BD, CTR, _f_c(17, 'FF000000', True)
            lay = app.layer(e, ano, mes, d)
            if lay:
                x.value = 'FÉ' if lay == 'fer' else 'FE' if lay == 'extra' else 'F'
                x.font, x.fill = _f_b(17, 'FFFFFFFF'), _fill(COR[lay])
            elif dow(d) == 0:
                x.fill = _fill(GRAY)

    tem_fer = any(fer_dia(e, ano, mes, d) for e in lista for d in range(1, nd + 1))
    totais = [
        ('Em folga no dia', lambda d: sum(1 for k, o in enumerate(offs) if d in o and not fer_dia(lista[k], ano, mes, d))),
        ('Trabalhando', lambda d: len(lista) - sum(1 for o in offs if d in o)),
    ]
    if tem_fer:
        totais.append(('Em férias', lambda d: sum(1 for e in lista if fer_dia(e, ano, mes, d)) or ''))
    for t, f in totais:
        r = rr
        rr += 1
        x = ws.cell(r, 3)
        x.value, x.font, x.border, x.alignment = t, _f_b(16), BD, MEIO
        for d in range(1, nd + 1):
            c = ws.cell(r, 6 + d)
            c.value, c.font, c.border, c.alignment = f(d), _f_c(17, 'FF000000', True), BD, CTR
            if dow(d) == 0:
                c.fill = _fill(GRAY)

    rr += 1  # legenda
    legenda = [('dom', 'Domingo de folga'), ('fixa', 'Folga fixa (F)'), ('extra', 'Folga extra (FE)'),
               ('man', 'Marcada à mão')] + ([('fer', 'Férias (FÉ)')] if tem_fer else [])
    for k, t in legenda:
        x = ws.cell(rr, 3)
        rr += 1
        x.value, x.fill, x.font, x.border, x.alignment = t, _fill(COR[k]), _f_b(16, 'FFFFFFFF'), BD, MEIO

    for i, w in enumerate([0.907, 2.868, 8.308, 2.432, 2.732, 1.752]):
        ws.column_dimensions[get_column_letter(i + 1)].width = _cm_w(w)
    ws.freeze_panes = 'D3'
    for i in range(1, rr):
        ws.row_dimensions[i].height = 1.027 / CM * 72  # todas as linhas com 1,027 cm, como na planilha modelo
    # página da planilha modelo: Letter paisagem, zoom 40%, margens 0,3 / 0,2 cm (laterais) e 0,9 cm (topo e base)
    ws.page_setup.paperSize = ws.PAPERSIZE_LETTER
    ws.page_setup.orientation = 'landscape'
    ws.page_setup.scale = 40
    ws.page_margins = PageMargins(left=0.3 / CM, right=0.199 / CM, top=0.9 / CM, bottom=0.9 / CM, header=0, footer=0)

    buf = io.BytesIO()
    wb.save(buf)
    nome = f"Escala_Folga_{setor or 'Setor'}_{ano}-{mes + 1:02d}.xlsx"
    return nome, buf.getvalue()
