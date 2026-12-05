"""Workday candidate authentication at page level: reach the email form, create an account,
sign in, and classify what Workday shows next. Shared by the capture tool and the app.

Facts learned from the 30-tenant capture:
  * three variants: create-account form first, sign-in form first, or a social-login landing
    (Google/LinkedIn/Apple) whose "Sign in with email" button must be used. The social buttons
    are never touched.
  * both forms live in ``signInContent``; ``signInLink`` / ``createAccountLink`` toggle them.
  * the real <button> is aria-hidden and covered by a ``click_filter`` overlay div; only a real
    pointer click on the overlay registers.
  * auth forms include a ``beecatcher`` honeypot input that must stay empty.
"""
from __future__ import annotations

import re
import secrets
import string
import time
from typing import Awaitable, Callable

from playwright.async_api import Page

from . import pw

Snap = Callable[[str, str], Awaitable[object]]
SPECIALS = "!@#$%^&*"
AUTH_MARKERS = ("signInContent", "createAccountSubmitButton", "signInSubmitButton", "SignInWithEmailButton")
VERIFY_TEXT_RE = re.compile(
    r"verify|verification|check your (e-?mail|inbox)|confirm your (e-?mail|account)|activation|sent (you )?an? e-?mail", re.I)
# a notice (not an error) that Workday also renders as an alert: "An email has been sent to you.
# Please verify your account."
VERIFY_ALERT_RE = re.compile(r"e-?mail (has been|was) sent|verify your (account|e-?mail)|check your (e-?mail|inbox)", re.I)

_MARKERS_JS = """(ids) => ids.filter(id => {
    const el = document.querySelector(`[data-automation-id="${id}"]`);
    return !!el && (el.offsetParent !== null || getComputedStyle(el).position === 'fixed');
})"""
_ALL_MARKERS = [*AUTH_MARKERS, "signInLink", "createAccountLink", "verifyPassword", "email", "password",
                "createAccountCheckbox", "pageFooterNextButton", "progressBarActiveStep"]


def generate_password(length: int = 20) -> str:
    """Random, 20 chars by default: tenants differ (Red Hat demands 14+), so be well above the
    common minimums. One of each class, and never three identical characters in a row, which some
    policies reject."""
    pool = string.ascii_letters + string.digits + SPECIALS
    while True:
        chars = [secrets.choice(string.ascii_lowercase), secrets.choice(string.ascii_uppercase),
                 secrets.choice(string.digits), secrets.choice(SPECIALS)] + [secrets.choice(pool) for _ in range(length - 4)]
        secrets.SystemRandom().shuffle(chars)
        pw = "".join(chars)
        if not re.search(r"(.)\1\1", pw):
            return pw


async def markers(page: Page) -> list[str]:
    return await pw.evaluate(page, _MARKERS_JS, _ALL_MARKERS)


async def _vis(page: Page, aid: str):
    return page.locator(f"[data-automation-id='{aid}']:visible").first


async def _click_overlay(page: Page, label: str) -> None:
    overlay = page.locator(f"[data-automation-id='click_filter'][aria-label='{label}']:visible").first
    if await overlay.count():
        await overlay.click()
        return
    fallback = {"Create Account": "createAccountSubmitButton", "Sign In": "signInSubmitButton"}[label]
    await page.locator(f"[data-automation-id='{fallback}']:visible").first.click(force=True)


async def to_email_form(page: Page) -> None:
    if "SignInWithEmailButton" in await markers(page):
        await page.locator("[data-automation-id='SignInWithEmailButton']:visible").first.click()
        await page.wait_for_selector("[data-automation-id='email']:visible", timeout=15000)


async def switch_mode(page: Page, want: str) -> None:
    """want = 'create' | 'signin'. Waits for the toggle link (it can render a moment after the
    form), clicks it, and CONFIRMS the form really changed: carrying on in the wrong mode fills
    the Sign In form with a Create Account password."""
    is_create = lambda m: "createAccountSubmitButton" in m
    link_id, field_state = ("createAccountLink", "visible") if want == "create" else ("signInLink", "hidden")
    for _ in range(3):
        m = await markers(page)
        if is_create(m) == (want == "create"):
            await page.wait_for_timeout(500)
            return
        link = page.locator(f"[data-automation-id='{link_id}']:visible").first
        try:
            await link.wait_for(state="visible", timeout=8000)
            await link.click()
            await page.wait_for_selector("[data-automation-id='verifyPassword']",
                                         state="visible" if want == "create" else "hidden", timeout=8000)
        except Exception:
            continue
    m = await markers(page)
    if is_create(m) != (want == "create"):
        raise RuntimeError(f"could not switch the Workday sign-in form to '{want}' mode")
    await page.wait_for_timeout(500)


async def classify(page: Page, timeout_s: int = 30) -> tuple[str, str]:
    """-> ('wizard' | 'verify_email' | 'error' | 'still_auth', detail)"""
    deadline = time.time() + timeout_s
    detail = ""
    while time.time() < deadline:
        await page.wait_for_timeout(1000)
        m = await markers(page)
        if "pageFooterNextButton" in m and "progressBarActiveStep" in m and not any(
                x in m for x in ("signInContent", "createAccountSubmitButton", "signInSubmitButton")):
            return "wizard", ""
        errs = await page.locator(
            "[data-automation-id='errorMessage']:visible, [data-automation-id='inputAlert']:visible, [role='alert']:visible"
        ).all_inner_texts()
        errs = [" ".join(e.split()) for e in errs if e.strip()]
        if errs:
            joined = " | ".join(errs)[:300]
            return ("verify_email" if all(VERIFY_ALERT_RE.search(e) for e in errs) else "error"), joined
        body = " ".join((await page.locator("body").inner_text()).split())
        if VERIFY_TEXT_RE.search(body) and "createAccountSubmitButton" not in m and "signInSubmitButton" not in m:
            return "verify_email", body[:200]
        detail = body[:200]
    return "still_auth", detail


async def create_account(page: Page, email: str, password: str, snap: Snap | None = None) -> tuple[str, str]:
    await to_email_form(page)
    await switch_mode(page, "create")
    await (await _vis(page, "email")).fill(email)          # only the three real fields:
    await (await _vis(page, "password")).fill(password)    # 'beecatcher' is a honeypot
    await (await _vis(page, "verifyPassword")).fill(password)
    box = page.locator("input[data-automation-id='createAccountCheckbox']:visible, "
                       "[data-automation-id='createAccountCheckbox']:visible input[type=checkbox]").first
    if await box.count() and not await box.is_checked():
        await box.click(force=True)
    if snap:
        await snap("04_create_account_filled", "")
    await _click_overlay(page, "Create Account")
    state, detail = await classify(page)
    if snap:
        await snap("05_after_create_account", f"{state}: {detail}")
    return state, detail


async def sign_in(page: Page, email: str, password: str, snap: Snap | None = None) -> tuple[str, str]:
    await to_email_form(page)
    await switch_mode(page, "signin")
    await (await _vis(page, "email")).fill(email)
    await (await _vis(page, "password")).fill(password)
    await _click_overlay(page, "Sign In")
    state, detail = await classify(page)
    if snap:
        await snap("06_after_sign_in", f"{state}: {detail}")
    return state, detail
