"""Phase 1a: capture the pages of each listing that need NO account.

    job listing  ->  click Apply  ->  Apply popup (autofill / manual / last application)
                 ->  sign-in screen  ->  create-account screen

Nothing is typed into any form and nothing is submitted. Also probes Workday's public
JSON endpoint with plain ``requests`` to see how far "normal scraping" gets us.

    .venv/bin/python -m capture.public_capture              # all 30
    .venv/bin/python -m capture.public_capture --only 1 2   # pilot
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

import requests
from playwright.async_api import Browser, async_playwright

from .common import (
    ARTIFACTS, AUTH_MARKERS, Listing, active_step, load_listings, log, save_page,
    user_agent, visible_markers,
)

def _sel(*ids: str) -> str:
    return ", ".join(f"[data-automation-id='{i}']" for i in ids)

JOB_READY = _sel("jobPostingHeader", "adventureButton", "errorMessage")
AFTER_APPLY = _sel("applyManually", "autofillWithResume", "useMyLastApplication",
                   "signInContent", "createAccountLink", "signInSubmitButton",
                   "createAccountSubmitButton")
AUTH_READY = _sel("signInContent", "createAccountLink", "signInSubmitButton",
                  "createAccountSubmitButton")
CREATE_FORM_READY = _sel("createAccountSubmitButton", "verifyPassword")


async def _try_click(page, selector: str, timeout: int = 3000) -> bool:
    try:
        loc = page.locator(selector).first
        await loc.wait_for(state="visible", timeout=timeout)
        await loc.click(timeout=timeout)
        return True
    except Exception:
        return False


def probe_cxs(listing: Listing, attempts: int = 4) -> dict:
    """Plain-HTTP attempt (no browser). Workday exposes posting JSON publicly but
    rate-limits it (429), so back off and honour Retry-After rather than hammering."""
    out: dict = {"url": listing.cxs_url, "attempts": 0}
    for i in range(attempts):
        out["attempts"] = i + 1
        try:
            r = requests.get(listing.cxs_url, headers={"Accept": "application/json"}, timeout=25)
        except Exception as e:  # network problems are results, not crashes
            out["error"] = f"{type(e).__name__}: {e}"
            time.sleep(5)
            continue
        out["status"] = r.status_code
        out.pop("error", None)
        if r.status_code in (429, 502, 503, 504):
            try:
                wait = min(float(r.headers.get("Retry-After", "")), 60)
            except ValueError:
                wait = 8 * (i + 1)
            time.sleep(wait)
            continue
        if r.ok:
            try:
                data = r.json()
            except ValueError:
                out["error"] = "response was not JSON"
                break
            listing.dir.mkdir(parents=True, exist_ok=True)
            (listing.dir / "job_cxs.json").write_text(json.dumps(data, indent=2))
            info = data.get("jobPostingInfo", {})
            out.update(title=info.get("title"), location=info.get("location"),
                       job_req_id=info.get("jobReqId"), can_apply=info.get("canApply"),
                       external_url=info.get("externalUrl"), posted=info.get("postedOn"),
                       start_date=info.get("startDate"))
        break
    return out


async def capture_listing(browser: Browser, listing: Listing, sem: asyncio.Semaphore) -> dict:
    res: dict = {"idx": listing.idx, "company": listing.company, "host": listing.host,
                 "status": "started", "stages": {}}
    async with sem:
        t0 = time.time()
        res["cxs"] = await asyncio.to_thread(probe_cxs, listing)
        log(listing, f"cxs http={res['cxs'].get('status', res['cxs'].get('error'))}")

        ctx = await browser.new_context(
            user_agent=user_agent(browser.version), viewport={"width": 1440, "height": 1000},
            locale="en-US", timezone_id="Asia/Kolkata",
        )
        page = await ctx.new_page()
        page.set_default_timeout(30000)
        try:
            await page.goto(listing.url, wait_until="domcontentloaded", timeout=60000)
            try:
                await page.wait_for_selector(JOB_READY, state="attached", timeout=40000)
            except Exception:
                res["status"] = "listing_did_not_render"
                await save_page(page, listing, "00_job_listing", "did not render in 40s")
                return res
            await _try_click(page, _sel("legalNoticeAcceptButton"), 1500)  # cookie banner
            res["stages"]["job_listing"] = await visible_markers(page)
            await save_page(page, listing, "00_job_listing")

            if not await _try_click(page, _sel("adventureButton"), 8000):
                res["status"] = "no_apply_button"  # closed/expired posting or custom flow
                return res

            try:
                await page.wait_for_selector(AFTER_APPLY, state="visible", timeout=25000)
            except Exception:
                pass
            if len(ctx.pages) > 1:  # Apply opened a new tab
                page = ctx.pages[-1]
                await page.wait_for_load_state("domcontentloaded")
            res["after_apply_host"] = page.url.split("/")[2]
            res["stages"]["after_apply"] = await visible_markers(page)
            await save_page(page, listing, "01_after_apply_click")

            if "applyManually" in res["stages"]["after_apply"]:
                await _try_click(page, _sel("applyManually"), 5000)
                try:
                    await page.wait_for_selector(AUTH_READY, state="visible", timeout=25000)
                except Exception:
                    pass
                res["stages"]["after_apply_manually"] = await visible_markers(page)

            m = await visible_markers(page)
            if any(x in m for x in AUTH_MARKERS):
                if "SignInWithEmailButton" in m:
                    # Third variant: a social-login landing (Google/LinkedIn/Apple). We only
                    # ever use the email path; the social buttons are never touched.
                    res["auth_landing"] = "social"
                    await save_page(page, listing, "02a_auth_social_landing")
                    await _try_click(page, _sel("SignInWithEmailButton"), 5000)
                    try:
                        await page.wait_for_selector(_sel("email", "signInSubmitButton", "createAccountSubmitButton"),
                                                     state="visible", timeout=15000)
                    except Exception:
                        pass
                    m = await visible_markers(page)
                # Workday shows either the create-account or the sign-in form first,
                # depending on the tenant; capture the default, then toggle to the other.
                res["auth_default"] = "create_account" if "createAccountSubmitButton" in m else "sign_in"
                await save_page(page, listing, "02_auth_default", f"default={res['auth_default']}")
                res["stages"]["auth_default"] = m
                toggle = "signInLink" if res["auth_default"] == "create_account" else "createAccountLink"
                if toggle in m and await _try_click(page, _sel(toggle), 5000):
                    await page.wait_for_timeout(1500)
                    res["stages"]["auth_other"] = await visible_markers(page)
                    await save_page(page, listing, "03_auth_other_mode")
                res["status"] = "reached_auth"
            elif "applyFlowPage" in m and "pageFooterNextButton" in m:
                # Guest application: no account is needed for this tenant.
                res["status"] = "guest_no_account"
                res["active_step"] = await active_step(page)
                await save_page(page, listing, "02_guest_first_step", res["active_step"] or "")
            else:
                res["status"] = "apply_flow_unexpected"
                await save_page(page, listing, "02_unexpected", f"markers={m}")
        except Exception as e:
            res["status"] = "error"
            res["error"] = f"{type(e).__name__}: {str(e)[:300]}"
            try:
                await save_page(page, listing, "99_error", res["error"])
            except Exception:
                pass
        finally:
            res["seconds"] = round(time.time() - t0, 1)
            await ctx.close()
            log(listing, f"{res['status']} ({res['seconds']}s)")
    return res


def _merge_report(results: list[dict]) -> "Path":
    report = ARTIFACTS / "public_capture_report.json"
    merged = {r["idx"]: r for r in (json.loads(report.read_text()) if report.exists() else [])}
    for r in results:
        merged[r["idx"]] = r
    report.write_text(json.dumps([merged[k] for k in sorted(merged)], indent=2))
    return report


async def main(only: list[int] | None, concurrency: int, cxs_only: bool) -> None:
    listings = load_listings(only)
    ARTIFACTS.mkdir(exist_ok=True)
    if cxs_only:  # retry just the JSON probe (e.g. after 429s); keeps the browser results
        report = ARTIFACTS / "public_capture_report.json"
        merged = {r["idx"]: r for r in json.loads(report.read_text())}
        for l in listings:
            merged[l.idx]["cxs"] = await asyncio.to_thread(probe_cxs, l)
            log(l, f"cxs http={merged[l.idx]['cxs'].get('status', merged[l.idx]['cxs'].get('error'))}")
            await asyncio.sleep(3)
        report.write_text(json.dumps([merged[k] for k in sorted(merged)], indent=2))
        return
    sem = asyncio.Semaphore(concurrency)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        results = await asyncio.gather(*(capture_listing(browser, l, sem) for l in listings))
        await browser.close()
    report = _merge_report(list(results))
    print("\n=== summary ===")
    for r in sorted(results, key=lambda r: r["idx"]):
        print(f"{r['idx']:>2} {r['company']:<22} {r['status']:<24} "
              f"landing={r.get('auth_landing', '-'):<7} default={r.get('auth_default', '-'):<15} cxs={r['cxs'].get('status', 'ERR')}")
    print(f"\nreport -> {report}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", type=int, nargs="*")
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--cxs-only", action="store_true")
    a = ap.parse_args()
    asyncio.run(main(a.only, a.concurrency, a.cxs_only))
