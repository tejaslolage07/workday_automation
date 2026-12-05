"""Password hashing (dashboard logins), session tokens, and reversible encryption for secrets
that must be recovered later (per-tenant Workday passwords)."""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from cryptography.fernet import Fernet

from . import db
from .config import SESSION_DAYS, encryption_key

_ph = PasswordHasher()
_fernet = Fernet(encryption_key())


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return _ph.verify(hashed, pw)
    except (VerifyMismatchError, InvalidHashError):
        return False


def encrypt_secret(plain: str) -> str:
    return _fernet.encrypt(plain.encode()).decode()


def decrypt_secret(token: str) -> str:
    return _fernet.decrypt(token.encode()).decode()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    exp = (datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)).isoformat()
    with db.connect() as c:
        c.execute("INSERT INTO sessions(token_hash, user_id, expires_at) VALUES (?,?,?)",
                  (_hash_token(token), user_id, exp))
    return token


def user_for_token(token: str | None) -> dict | None:
    if not token:
        return None
    with db.connect() as c:
        row = c.execute(
            "SELECT u.id, u.email, s.expires_at FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash = ?", (_hash_token(token),)).fetchone()
        if not row:
            return None
        if datetime.fromisoformat(row["expires_at"]) < datetime.now(timezone.utc):
            c.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(token),))
            return None
        return {"id": row["id"], "email": row["email"]}


def delete_session(token: str | None) -> None:
    if token:
        with db.connect() as c:
            c.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(token),))
