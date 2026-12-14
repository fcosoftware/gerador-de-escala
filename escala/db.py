"""Conexão com o banco: PostgreSQL (produção) ou SQLite (local/testes).

Destino:
  - URL postgresql://... ou postgres://...  → PostgreSQL (psycopg)
  - caminho de arquivo                      → SQLite
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any


def eh_postgres(destino: str | Path) -> bool:
    s = str(destino).strip().lower()
    return s.startswith(('postgres://', 'postgresql://', 'postgresql+psycopg://'))


def normaliza_dsn(destino: str | Path) -> str:
    s = str(destino).strip()
    if s.startswith('postgresql+psycopg://'):
        return 'postgresql://' + s.split('://', 1)[1]
    if s.startswith('postgres://'):
        return 'postgresql://' + s[len('postgres://'):]
    return s


def conecta(destino: str | Path):
    """Devolve (dialeto, conexão). Dialeto: 'postgres' | 'sqlite'."""
    if eh_postgres(destino):
        import psycopg
        from psycopg.rows import dict_row

        con = psycopg.connect(normaliza_dsn(destino), row_factory=dict_row)
        return 'postgres', con

    caminho = Path(destino)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(caminho), check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys = ON')
    return 'sqlite', con


class Banco:
    """Uma conexão + trava; SQL usa '?' e é adaptado para Postgres."""

    def __init__(self, destino: str | Path):
        self.destino = str(destino)
        self.dialect, self.con = conecta(destino)
        self.lock = threading.Lock()

    @property
    def postgres(self) -> bool:
        return self.dialect == 'postgres'

    def q(self, sql: str) -> str:
        if self.postgres:
            return sql.replace('?', '%s')
        return sql

    def execute(self, sql: str, args: tuple | list = ()):
        return self.con.execute(self.q(sql), args)

    def executa_varios(self, statements: list[str]) -> None:
        with self.lock:
            for stmt in statements:
                stmt = stmt.strip()
                if stmt:
                    self.con.execute(stmt)
            self.con.commit()

    def commit(self) -> None:
        self.con.commit()

    def close(self) -> None:
        self.con.close()

    def as_dict(self, row: Any) -> dict | None:
        if row is None:
            return None
        return dict(row)
