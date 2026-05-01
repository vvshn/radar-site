"""
auth.py — единый модуль хэширования и проверки паролей.

Используется в init_users.py и web_dashboard.py. Логика вынесена
в одно место, чтобы исключить рассогласование алгоритмов.

bcrypt усекает пароль до 72 байт. Pre-hash через SHA-256 + base64
разворачивает любой пароль в фиксированные 44 байта без нулевых байтов.
"""

import base64
import hashlib

import bcrypt

from radar import config as cfg


def _bcrypt_prehash(password: str) -> bytes:
    digest = hashlib.sha256(password.encode("utf-8")).digest()
    return base64.b64encode(digest)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(
        _bcrypt_prehash(password), bcrypt.gensalt(rounds=cfg.BCRYPT_ROUNDS)
    ).decode()


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        return bcrypt.checkpw(_bcrypt_prehash(password), stored_hash.encode())
    except (ValueError, TypeError):
        return False
