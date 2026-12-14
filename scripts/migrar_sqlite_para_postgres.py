"""Copia dados de um SQLite local para PostgreSQL.

Uso:
  set ESCALA_DATABASE_URL=postgresql://user:senha@host:5432/escala
  python scripts/migrar_sqlite_para_postgres.py [caminho_sqlite]

Padrão do SQLite: dados/escala.db
Cria as tabelas no Postgres (se ainda não existirem) e copia kv, usuarios, sessoes,
recuperacoes, configuracoes e eventos.
"""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from escala.armazenamento import Armazenamento  # noqa: E402
from escala.db import eh_postgres  # noqa: E402
from escala.usuarios import Usuarios  # noqa: E402

TABELAS = ('usuarios', 'sessoes', 'recuperacoes', 'configuracoes', 'eventos', 'kv')


def main() -> int:
    url = (os.environ.get('ESCALA_DATABASE_URL') or os.environ.get('DATABASE_URL') or '').strip()
    if not url or not eh_postgres(url):
        print('Defina ESCALA_DATABASE_URL (ou DATABASE_URL) apontando para o PostgreSQL.')
        return 1
    origem = Path(sys.argv[1] if len(sys.argv) > 1 else RAIZ / 'dados' / 'escala.db')
    if not origem.is_file():
        print(f'SQLite não encontrado: {origem}')
        return 1

    print(f'Origem SQLite: {origem}')
    print(f'Destino Postgres: {url.split("@")[-1]}')

    # garante schema no destino
    Usuarios(url)
    Armazenamento(url)

    src = sqlite3.connect(str(origem))
    src.row_factory = sqlite3.Row
    dst = Usuarios(url)._db  # mesma conexão/dialect helper

    for tabela in TABELAS:
        existe = src.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tabela,)).fetchone()
        if not existe:
            print(f'  {tabela}: (não existe na origem)')
            continue
        cols = [r['name'] for r in src.execute(f'PRAGMA table_info({tabela})')]
        rows = src.execute(f'SELECT * FROM {tabela}').fetchall()
        if not rows:
            print(f'  {tabela}: 0 linhas')
            continue
        ph = ', '.join('?' for _ in cols)
        col_list = ', '.join(cols)
        sql = f'INSERT INTO {tabela} ({col_list}) VALUES ({ph}) ON CONFLICT DO NOTHING'
        n = 0
        with dst.lock:
            for row in rows:
                dst.execute(sql, tuple(row[c] for c in cols))
                n += 1
            dst.commit()
        print(f'  {tabela}: {n} linhas')

    # SERIAL: ajusta sequência após cópia com ids explícitos
    if dst.postgres:
        with dst.lock:
            for tabela in ('usuarios', 'eventos'):
                dst.execute(
                    f"SELECT setval(pg_get_serial_sequence('{tabela}', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {tabela}), 1), true)")
            dst.commit()

    src.close()
    print('Migração concluída.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
