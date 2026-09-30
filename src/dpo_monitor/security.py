"""Хеширование паролей и токены сессий."""
from __future__ import annotations

import hashlib
import re
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_hasher = PasswordHasher()
# Сверка с фиктивным хешем, чтобы время ответа не выдавало отсутствие логина
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))

LOGIN_RE = re.compile(r"^[A-Za-z0-9._-]{3,64}$")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def new_session_token() -> tuple[str, str]:
    """Токен для cookie и его хеш для БД."""
    token = secrets.token_urlsafe(32)
    return token, token_hash(token)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def password_problems(password: str, login: str, min_length: int) -> list[str]:
    problems = []
    if len(password) < min_length:
        problems.append(f"Пароль должен содержать не менее {min_length} символов")
    if password.lower() == login.lower():
        problems.append("Пароль не должен совпадать с логином")
    if not (re.search(r"[A-Za-zА-Яа-яЁё]", password) and re.search(r"\d", password)):
        problems.append("Пароль должен содержать буквы и цифры")
    return problems
