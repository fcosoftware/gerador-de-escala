"""Armazenamento chave/valor em SQLite (substitui o localStorage do app original, com as mesmas chaves)."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path


class Armazenamento:
    def __init__(self, caminho: str | Path):
        Path(caminho).parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(caminho), check_same_thread=False)
        self._con.execute('CREATE TABLE IF NOT EXISTS kv (chave TEXT PRIMARY KEY, valor TEXT NOT NULL)')
        self._con.commit()
        self._lock = threading.Lock()
        self._cache: dict[str, str] = dict(self._con.execute('SELECT chave, valor FROM kv'))
        self._json: dict[str, tuple[str, object]] = {}

    def get(self, chave: str) -> str | None:
        return self._cache.get(chave)

    def set(self, chave: str, valor: str) -> None:
        if self._cache.get(chave) == valor:
            return
        with self._lock:
            self._cache[chave] = valor
            self._con.execute('INSERT INTO kv (chave, valor) VALUES (?, ?) '
                              'ON CONFLICT(chave) DO UPDATE SET valor = excluded.valor', (chave, valor))
            self._con.commit()

    def get_json(self, chave: str, padrao=None):
        """Valor decodificado; o resultado é reaproveitado enquanto o texto guardado não muda (não altere o objeto)."""
        bruto = self._cache.get(chave)
        if bruto is None:
            return padrao
        em_cache = self._json.get(chave)
        if em_cache and em_cache[0] is bruto:
            return em_cache[1]
        try:
            valor = json.loads(bruto)
        except ValueError:
            return padrao
        self._json[chave] = (bruto, valor)
        return padrao if valor is None else valor

    def set_json(self, chave: str, valor) -> None:
        self.set(chave, json.dumps(valor, ensure_ascii=False, separators=(',', ':')))

    def fechar(self) -> None:
        self._con.close()
