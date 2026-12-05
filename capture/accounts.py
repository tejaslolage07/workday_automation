"""Capture-side account helpers: test-account password file + email verification over IMAP.
The page-level auth logic is shared with the app in workday/auth.py. TEST mailbox only."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime

from playwright.async_api import Page

from workday.auth import create_account as _create, generate_password, sign_in as _sign_in  # noqa: F401

from . import mailbox
from .common import ROOT, Listing, save_page

SECRETS_DIR = ROOT / ".secrets"
ACCOUNTS_FILE = SECRETS_DIR / "test_accounts.json"


def _load() -> dict:
    return json.loads(ACCOUNTS_FILE.read_text()) if ACCOUNTS_FILE.exists() else {}


def _save(db: dict) -> None:
    SECRETS_DIR.mkdir(exist_ok=True)
    os.chmod(SECRETS_DIR, 0o700)
    ACCOUNTS_FILE.write_text(json.dumps(db, indent=2))
    os.chmod(ACCOUNTS_FILE, 0o600)


def get_account(tenant: str) -> dict | None:
    return _load().get(tenant)


def remember_account(tenant: str, **fields) -> dict:
    db = _load()
    db.setdefault(tenant, {}).update(fields)
    _save(db)
    return db[tenant]


def _snap(page: Page, listing: Listing):
    async def snap(name: str, note: str = ""):
        return await save_page(page, listing, name, note)
    return snap


async def create_account(page: Page, listing: Listing, email: str, password: str, say) -> tuple[str, str]:
    state, detail = await _create(page, email, password, _snap(page, listing))
    say(f"create account -> {state} {detail[:100]}")
    return state, detail


async def sign_in(page: Page, listing: Listing, email: str, password: str, say) -> tuple[str, str]:
    state, detail = await _sign_in(page, email, password, _snap(page, listing))
    say(f"sign in -> {state} {detail[:100]}")
    return state, detail


async def verify_by_email(page: Page, listing: Listing, since: datetime, say, timeout: int = 180,
                           recipient: str = "") -> bool:
    """Wait for the Workday verification mail (IMAP, read-only), then open its link."""
    say("waiting for verification email ...")
    me = recipient or mailbox.test_address()
    mail = await asyncio.to_thread(mailbox.wait_for_verification, since, listing.tenant, timeout, 8, me)
    if mail is None:  # the tenant name may not appear in the mail; retry without the hint
        mail = await asyncio.to_thread(mailbox.wait_for_verification, since, "", 30, 8, me)
    if mail is None:
        say("no verification email arrived")
        return False
    say(f"verification mail: {mail.subject!r} ({len(mail.links)} candidate links)")
    await page.goto(mail.links[0], wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(3000)
    await save_page(page, listing, "05b_after_verify_link", f"subject={mail.subject!r}")
    return True
