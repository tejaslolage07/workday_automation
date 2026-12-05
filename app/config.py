"""Paths and secrets. The user's .env is read (APP_* settings) but never written."""
from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.getenv("APP_DATA_DIR") or ROOT / "data")   # database + per-run screenshots live here
DB_PATH = Path(os.getenv("APP_DB_PATH") or DATA_DIR / "app.db")
SECRETS_DIR = ROOT / ".secrets"
STATIC_DIR = ROOT / "app" / "static"
RUN_ARTIFACTS = DATA_DIR / "runs"            # per-run screenshots / HTML snapshots

SESSION_COOKIE = "wd_session"
SESSION_DAYS = 14
VIEWPORT = {"width": 1280, "height": 800}   # fixed so streamed clicks map 1:1


def encryption_key() -> bytes:
    """Fernet key for recoverable secrets (per-tenant Workday passwords, IMAP app passwords).
    APP_ENCRYPTION_KEY from the environment wins; otherwise a key is generated once and kept
    in .secrets/app.key (mode 600). Losing this key makes stored passwords unrecoverable."""
    env = os.getenv("APP_ENCRYPTION_KEY")
    if env:
        return env.encode()
    SECRETS_DIR.mkdir(exist_ok=True)
    os.chmod(SECRETS_DIR, 0o700)
    path = SECRETS_DIR / "app.key"
    if not path.exists():
        path.write_bytes(Fernet.generate_key())
        os.chmod(path, 0o600)
    return path.read_bytes().strip()
