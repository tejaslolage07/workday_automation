"""TEST-mailbox wrapper around workday.mailcheck. Config from .env:
    TESTING_EMAIL_ADDRESS, TESTING_EMAIL_IMAP_PASSWORD (spaces stripped), TESTING_EMAIL_IMAP_HOST (optional)

    .venv/bin/python -m capture.mailbox --check     # login + count only
"""
from __future__ import annotations

import os
from datetime import datetime

from dotenv import load_dotenv

from workday.mailcheck import ImapConfig, WorkdayMail, connect, fetch_workday_mail, wait_for_verification as _wait  # noqa: F401

from .common import ROOT

load_dotenv(ROOT / ".env")


class MailboxConfigError(RuntimeError):
    pass


def config() -> ImapConfig:
    addr = os.getenv("TESTING_EMAIL_ADDRESS", "").strip()
    pw = os.getenv("TESTING_EMAIL_IMAP_PASSWORD", "").replace(" ", "").strip()
    if not addr:
        raise MailboxConfigError("TESTING_EMAIL_ADDRESS is not set in .env")
    if not pw:
        raise MailboxConfigError("TESTING_EMAIL_IMAP_PASSWORD is not set in .env")
    return ImapConfig(os.getenv("TESTING_EMAIL_IMAP_HOST", "imap.gmail.com").strip(), addr, pw)


def test_address() -> str:
    return config().user


def wait_for_verification(since: datetime, tenant_hint: str = "", timeout: int = 150, poll: int = 8,
                          recipient: str = "") -> WorkdayMail | None:
    return _wait(config(), since, tenant_hint, timeout, poll, recipient)


if __name__ == "__main__":
    import argparse
    argparse.ArgumentParser().add_argument("--check", action="store_true")
    cfg = config()
    m = connect(cfg)
    m.select("INBOX", readonly=True)
    typ, data = m.search(None, "ALL")
    print(f"login OK as {cfg.user[:2]}***@{cfg.user.split('@')[-1]} on {cfg.host}; INBOX messages: "
          f"{len(data[0].split()) if data and data[0] else 0}")
    m.logout()
