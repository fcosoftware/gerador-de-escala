"""Senhas, tokens e validação de CPF/CNPJ e e-mail."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets

# scrypt (biblioteca padrão): custo ~ 32 MiB de memória por verificação, o que encarece ataques de força bruta
_N, _R, _P = 2 ** 15, 8, 1
_MAXMEM = 64 * 1024 * 1024

SENHA_MIN, SENHA_MAX = 10, 128
_COMUNS = {'12345678', '123456789', '1234567890', 'senha123', 'senha1234', 'password1', 'qwerty123', 'abc12345',
           'mudar123', 'admin123', 'escala123', '11111111', '00000000', 'a1b2c3d4', 'password12', 'senha12345',
           'qwerty1234', 'abcdefghij', '123456789a'}


def hash_senha(senha: str) -> str:
    sal = secrets.token_bytes(16)
    h = hashlib.scrypt(senha.encode('utf-8'), salt=sal, n=_N, r=_R, p=_P, maxmem=_MAXMEM, dklen=32)
    return f'scrypt${_N}${_R}${_P}${sal.hex()}${h.hex()}'


def verifica_senha(senha: str, guardado: str) -> bool:
    try:
        alg, n, r, p, sal, h = guardado.split('$')
        if alg != 'scrypt':
            return False
        calc = hashlib.scrypt(senha.encode('utf-8'), salt=bytes.fromhex(sal), n=int(n), r=int(r), p=int(p),
                              maxmem=_MAXMEM, dklen=len(h) // 2)
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(calc.hex(), h)


# usado quando o usuário não existe, para a resposta levar o mesmo tempo que uma senha errada
HASH_FALSO = hash_senha(secrets.token_urlsafe(16))


def novo_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Tokens de sessão e de recuperação ficam no banco só como hash: quem lê o banco não consegue usá-los."""
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def iguais(a: str, b: str) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


# ---------- CPF / CNPJ ----------
def limpa_documento(texto: str) -> str:
    return re.sub(r'[\s./-]', '', str(texto or '')).upper()


def valida_cpf(d: str) -> bool:
    if not re.fullmatch(r'\d{11}', d) or d == d[0] * 11:
        return False
    for tam in (9, 10):
        soma = sum(int(d[i]) * (tam + 1 - i) for i in range(tam))
        dv = soma * 10 % 11 % 10
        if dv != int(d[tam]):
            return False
    return True


def valida_cnpj(d: str) -> bool:
    """CNPJ numérico ou alfanumérico (IN RFB 2.229/2024): 12 posições com dígitos ou letras + 2 dígitos verificadores."""
    if not re.fullmatch(r'[0-9A-Z]{12}\d{2}', d) or d == d[0] * 14:
        return False
    valores = [ord(c) - 48 for c in d]
    for tam in (12, 13):
        pesos = list(range(tam - 7, 1, -1)) + list(range(9, 1, -1))  # 5..2,9..2 e 6..2,9..2
        soma = sum(v * p for v, p in zip(valores[:tam], pesos))
        resto = soma % 11
        dv = 0 if resto < 2 else 11 - resto
        if dv != valores[tam]:
            return False
    return True


def normaliza_documento(texto: str) -> tuple[str, str]:
    """Devolve (tipo, documento sem pontuação) ou levanta ValueError com a mensagem para o usuário."""
    d = limpa_documento(texto)
    if len(d) == 11 and d.isdigit():
        if not valida_cpf(d):
            raise ValueError('CPF inválido: confira os dígitos.')
        return 'CPF', d
    if len(d) == 14:
        if not valida_cnpj(d):
            raise ValueError('CNPJ inválido: confira os dígitos.')
        return 'CNPJ', d
    raise ValueError('Informe um CPF (11 dígitos) ou um CNPJ (14 caracteres).')


def formata_documento(d: str) -> str:
    if len(d) == 11:
        return f'{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}'
    if len(d) == 14:
        return f'{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}'
    return d


# ---------- e-mail e senha ----------
_EMAIL = re.compile(r'^[A-Za-z0-9.!#$%&\'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
                    r'(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$')


def normaliza_email(texto: str) -> str:
    e = str(texto or '').strip()
    if len(e) > 254 or not _EMAIL.match(e):
        raise ValueError('Informe um e-mail válido.')
    return e.lower()


def problemas_senha(senha: str, documento: str = '', email: str = '') -> list[str]:
    r = []
    if len(senha) < SENHA_MIN:
        r.append(f'A senha precisa ter pelo menos {SENHA_MIN} caracteres.')
    if len(senha) > SENHA_MAX:
        r.append(f'A senha pode ter no máximo {SENHA_MAX} caracteres.')
    if not re.search(r'[A-Za-zÀ-ÿ]', senha) or not re.search(r'\d', senha):
        r.append('A senha precisa ter letras e números.')
    baixa = senha.lower()
    if baixa in _COMUNS or (documento and documento.lower() in baixa) or (email and email.split('@')[0] in baixa):
        r.append('Escolha uma senha menos óbvia (não use senhas comuns, o CPF/CNPJ ou o e-mail).')
    return r
