"""Armazenamento chave/valor (substitui o localStorage do app original, com as mesmas chaves).

Aceita PostgreSQL (URL) ou SQLite (caminho de arquivo).
"""
from __future__ import annotations

import json
from pathlib import Path

from .db import Banco


class Armazenamento:
    def __init__(self, destino: str | Path):
        self._db = Banco(destino)
        self._db.executa_varios([
            'CREATE TABLE IF NOT EXISTS kv (chave TEXT PRIMARY KEY, valor TEXT NOT NULL)',
        ])
        self._lock = self._db.lock
        with self._lock:
            rows = self._db.execute('SELECT chave, valor FROM kv').fetchall()
        self._cache: dict[str, str] = {r['chave']: r['valor'] for r in rows}
        self._json: dict[str, tuple[str, object]] = {}

    def get(self, chave: str) -> str | None:
        return self._cache.get(chave)

    def set(self, chave: str, valor: str) -> None:
        if self._cache.get(chave) == valor:
            return
        with self._lock:
            self._cache[chave] = valor
            self._db.execute(
                'INSERT INTO kv (chave, valor) VALUES (?, ?) '
                'ON CONFLICT(chave) DO UPDATE SET valor = excluded.valor',
                (chave, valor))
            self._db.commit()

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

    def chaves(self, prefixo: str = '') -> list[str]:
        return sorted(k for k in self._cache if k.startswith(prefixo))

    def apaga(self, chave: str) -> None:
        if chave not in self._cache:
            return
        with self._lock:
            self._cache.pop(chave, None)
            self._json.pop(chave, None)
            self._db.execute('DELETE FROM kv WHERE chave = ?', (chave,))
            self._db.commit()

    def apaga_prefixo(self, prefixo: str) -> int:
        """Remove todas as chaves com o prefixo (ex.: escala de um usuário removido)."""
        alvos = [k for k in self._cache if k.startswith(prefixo)]
        if not alvos:
            return 0
        with self._lock:
            for k in alvos:
                self._cache.pop(k, None)
                self._json.pop(k, None)
            self._db.execute('DELETE FROM kv WHERE chave LIKE ?', (prefixo + '%',))
            self._db.commit()
        return len(alvos)

    def fechar(self) -> None:
        self._db.close()

    def com_prefixo(self, prefixo: str) -> 'ArmazenamentoPrefixado':
        """Vista isolada (ex.: escala de um usuário) reusando o mesmo cache/banco."""
        return ArmazenamentoPrefixado(self, prefixo)

    def migrar_escala_para(self, uid: int) -> bool:
        """Move chaves globais escala-* para u{uid}: (instalação antiga → 1º usuário)."""
        destino = f'u{uid}:'
        if self.get(f'{destino}escala-emps') is not None:
            return False
        legado = [k for k in self.chaves('escala-') if not k.startswith('u')]
        if not legado:
            return False
        for k in legado:
            valor = self.get(k)
            if valor is not None:
                self.set(destino + k, valor)
            self.apaga(k)
        return True


class ArmazenamentoPrefixado:
    """get/set/apaga/chaves com prefixo; o cache fica no Armazenamento base."""

    def __init__(self, base: Armazenamento, prefixo: str):
        self._base = base
        self._prefixo = prefixo

    def _k(self, chave: str) -> str:
        return f'{self._prefixo}{chave}'

    def get(self, chave: str) -> str | None:
        return self._base.get(self._k(chave))

    def set(self, chave: str, valor: str) -> None:
        self._base.set(self._k(chave), valor)

    def get_json(self, chave: str, padrao=None):
        return self._base.get_json(self._k(chave), padrao)

    def set_json(self, chave: str, valor) -> None:
        self._base.set_json(self._k(chave), valor)

    def chaves(self, prefixo: str = '') -> list[str]:
        n = len(self._prefixo)
        return [k[n:] for k in self._base.chaves(self._prefixo + prefixo)]

    def apaga(self, chave: str) -> None:
        self._base.apaga(self._k(chave))

    def fechar(self) -> None:
        pass
