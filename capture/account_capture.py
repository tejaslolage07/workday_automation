"""Phase 1c: tenants that need an account. Create it on the TEST mailbox (or sign in if we
already did), verify by email over IMAP, then walk the wizard to Review. Never submits.

    .venv/bin/python -m capture.account_capture --only 2          # one tenant
    .venv/bin/python -m capture.account_capture                   # every account tenant
"""
from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

from playwright.async_api import Browser, Page, async_playwright

from workday.wizard import run_wizard

from . import accounts, mailbox
from .assets import ensure_test_resume
from .common import ARTIFACTS, Listing, load_listings, log as _log, open_listing, save_page, user_agent
from .persona import resolver
from .public_capture import AFTER_APPLY, JOB_READY, _sel, _try_click
from .wizard_capture import expand_sections

AUTH_READY = _sel("signInContent", "createAccountSubmitButton", "signInSubmitButton", "SignInWithEmailButton",
                  "pageFooterNextButton")


def account_idxs() -> list[int]:
    report = ARTIFACTS / "public_capture_report.json"
    return [r["idx"] for r in json.loads(report.read_text()) if r["status"] == "reached_auth"]


async def reach_auth(page: Page, listing: Listing, say) -> None:
    await open_listing(page, listing, JOB_READY, say=say)
    await _try_click(page, _sel("legalNoticeAcceptButton"), 1500)
    await _try_click(page, _sel("adventureButton"), 8000)
    await page.wait_for_selector(AFTER_APPLY, state="visible", timeout=25000)
    await _try_click(page, _sel("applyManually"), 5000)
    await page.wait_for_selector(AUTH_READY, state="visible", timeout=30000)


async def authenticate(page: Page, listing: Listing, email: str, say) -> tuple[str, str]:
    """Returns ('wizard', '') on success, otherwise (reason, detail)."""
    acct = accounts.get_account(listing.tenant)
    if acct and acct.get("email") == email and acct.get("created"):
        if not acct.get("verified"):
            # we created it earlier but never completed verification: look for its mail (last 12h)
            since = datetime.now(timezone.utc) - timedelta(hours=12)
            if await accounts.verify_by_email(page, listing, since, say, timeout=60, recipient=email):
                accounts.remember_account(listing.tenant, verified=True)
                await reach_auth(page, listing, say)
        say("account exists locally -> signing in")
        return await accounts.sign_in(page, listing, email, acct["password"], say)

    password = accounts.generate_password()
    accounts.remember_account(listing.tenant, email=email, password=password, created=False,
                              verified=False, host=listing.host, note="creating")
    since = datetime.now(timezone.utc) - timedelta(minutes=2)
    state, detail = await accounts.create_account(page, listing, email, password, say)

    if state == "error" and "already" in detail.lower():
        say("tenant already has this email registered; we have no stored password -> cannot continue")
        accounts.remember_account(listing.tenant, note="exists-remotely-no-password")
        return "account_exists_no_password", detail
    if state in ("wizard", "verify_email", "still_auth"):
        # 'still_auth' = Workday showed no explicit message (e.g. it bounced back to the sign-in
        # landing); the account is usually created and waiting for email verification
        accounts.remember_account(listing.tenant, created=True, note=state)
    if state == "wizard":
        accounts.remember_account(listing.tenant, verified=True)
    elif state in ("verify_email", "still_auth"):
        if not await accounts.verify_by_email(page, listing, since, say, recipient=email):
            return "verify_timeout", detail
        accounts.remember_account(listing.tenant, verified=True)
        await reach_auth(page, listing, say)  # the link may land anywhere; restart the apply flow
        state, detail = await accounts.sign_in(page, listing, email, password, say)
    return state, detail


async def walk_account(browser: Browser, listing: Listing, sem: asyncio.Semaphore, plus: str = "") -> dict:
    out: dict = {"idx": listing.idx, "company": listing.company, "tenant": listing.tenant, "steps": []}
    resume = await ensure_test_resume(browser)
    async with sem:
        ctx = await browser.new_context(user_agent=user_agent(browser.version),
                                        viewport={"width": 1440, "height": 1000}, locale="en-US",
                                        timezone_id="Asia/Kolkata")
        page = await ctx.new_page()
        page.set_default_timeout(30000)
        say = lambda m: _log(listing, m)
        try:
            email = mailbox.test_address()
            if plus:  # same inbox, new identity to Workday: for tenants whose earlier test account is unusable
                local, domain = email.split("@", 1)
                email = f"{local.split('+')[0]}+{plus}@{domain}"
            await reach_auth(page, listing, say)
            state, detail = await authenticate(page, listing, email, say)
            out["auth"] = state
            if state != "wizard":
                out["status"] = f"auth_{state}"
                out["detail"] = detail
                await save_page(page, listing, "97_auth_blocked", f"{state}: {detail}")
                return out

            async def sink(name, note=""):
                return await save_page(page, listing, name, note)

            recs = await run_wizard(page, resolver(resume_path=str(resume)), sink, say, prep_step=expand_sections)
            out["steps"] = [asdict(r) for r in recs]
            out["status"] = recs[-1].outcome if recs else "no_steps"
            (listing.dir / "fields_index.json").write_text(json.dumps(out["steps"], indent=2))
        except Exception as e:
            out["status"] = "error"
            out["error"] = f"{type(e).__name__}: {str(e)[:300]}"
            say(out["error"])
            try:
                await save_page(page, listing, "98_wizard_error", out["error"])
            except Exception:
                pass
        finally:
            await ctx.close()
            say(f"account walk -> {out.get('status')}")
    return out


def _merge(results: list[dict]) -> None:
    path = ARTIFACTS / "account_capture_report.json"
    merged = {r["idx"]: r for r in (json.loads(path.read_text()) if path.exists() else [])}
    for r in results:
        merged[r["idx"]] = r
    path.write_text(json.dumps([merged[k] for k in sorted(merged)], indent=2))


async def main(only: list[int] | None, concurrency: int, plus: str = "") -> None:
    listings = load_listings(only or account_idxs())
    sem = asyncio.Semaphore(concurrency)
    results: list[dict] = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        for coro in asyncio.as_completed([walk_account(browser, l, sem, plus) for l in listings]):
            r = await coro
            results.append(r)
            _merge([r])  # persist as we go: a long run must survive an interruption
        await browser.close()
    print("\n=== account walk summary ===")
    for r in sorted(results, key=lambda r: r["idx"]):
        print(f"{r['idx']:>2} {r['company']:<18} {r.get('status')}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", type=int, nargs="*")
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--plus", default="", help="register under local+TAG@domain (fresh identity, same inbox)")
    a = ap.parse_args()
    asyncio.run(main(a.only, a.concurrency, a.plus))
