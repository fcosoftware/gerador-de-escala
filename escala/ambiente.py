"""Leitura do arquivo .env (CHAVE=valor por linha), sem depender de pacotes externos.

Variáveis que já existem no ambiente do sistema têm prioridade sobre o arquivo.
O .env fica fora do git (guarda a senha do e-mail).
"""
from __future__ import annotations

import os
from pathlib import Path


def grava_env(caminho: str | Path, valores: dict[str, str]) -> None:
    """Atualiza (ou acrescenta) chaves no .env, mantendo comentários e as demais linhas.

    Valor vazio remove a chave. Quebra de linha no valor é recusada (evita injetar outras variáveis).
    """
    for k, v in valores.items():
        if any(ch in f'{k}{v}' for ch in '\r\n\0') or '=' in k or not k.strip():
            raise ValueError('Valor inválido para o arquivo .env.')
    arq = Path(caminho)
    linhas = arq.read_text(encoding='utf-8-sig').splitlines() if arq.is_file() else []
    pendentes = dict(valores)
    saida: list[str] = []
    for linha in linhas:
        chave = linha.partition('=')[0].strip().removeprefix('export ').strip() if '=' in linha and \
            not linha.lstrip().startswith('#') else None
        if chave in pendentes:
            valor = pendentes.pop(chave)
            if valor != '':
                saida.append(f'{chave}={_aspas(valor)}')
        else:
            saida.append(linha)
    for chave, valor in pendentes.items():
        if valor != '':
            saida.append(f'{chave}={_aspas(valor)}')
    arq.write_text('\n'.join(saida) + '\n', encoding='utf-8')
    try:
        arq.chmod(0o600)  # só o dono lê (no Windows é ignorado)
    except OSError:
        pass


def _aspas(valor: str) -> str:
    return f'"{valor}"' if (' #' in valor or valor != valor.strip() or valor[:1] in '"\'') and '"' not in valor else valor


def carrega_env(caminho: str | Path) -> list[str]:
    """Carrega o .env para os.environ e devolve as chaves definidas por ele."""
    arq = Path(caminho)
    if not arq.is_file():
        return []
    definidas: list[str] = []
    for linha in arq.read_text(encoding='utf-8-sig').splitlines():
        linha = linha.strip()
        if not linha or linha.startswith('#') or '=' not in linha:
            continue
        chave, _, valor = linha.partition('=')
        chave, valor = chave.strip().removeprefix('export ').strip(), valor.strip()
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in '"\'':
            valor = valor[1:-1]
        elif ' #' in valor:
            valor = valor.split(' #', 1)[0].rstrip()
        if chave and chave not in os.environ:
            os.environ[chave] = valor
            definidas.append(chave)
    return definidas
