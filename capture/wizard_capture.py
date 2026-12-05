"""Phase 1b: walk the apply wizard on GUEST tenants (no account needed) with the fake
persona, saving the DOM at every step. Stops at Review; never submits.

    .venv/bin/python -m capture.wizard_capture --only 1          # one tenant
    .venv/bin/python -m capture.wizard_capture                   # every guest tenant
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
from dataclasses import asdict

from playwright.async_api import Browser, async_playwright

from workday.forms import scan_fields
from workday.wizard import StepRecord, run_wizard, slug

from .assets import ensure_test_resume
from .common import ARTIFACTS, Listing, load_listings, log as _log, open_listing, save_page, user_agent
from .persona import resolver
from .public_capture import AFTER_APPLY, JOB_READY, _sel, _try_click


async def expand_sections(page, rec: StepRecord, sink) -> None:
    """On steps with repeatable sections (My Experience), click every 'Add' once, save the
    DOM and the new fields, so the profile schema knows what Workday asks for."""
    adds = page.locator("[data-automation-id='add-button']")
    n = await adds.count()
    if not n:
        return
    titles = []
    for i in range(n):
        titles.append(await adds.nth(i).evaluate(
            """e => { let n = e; for (let k = 0; k < 8 && n; k++) { n = n.parentElement;
                 const h = n && n.querySelector('h2,h3,h4'); if (h) return h.innerText.trim(); } return 'section'; }"""))
    tag = f"1{rec.number}_{slug(rec.name)}"
    delete = page.get_by_role("button", name=re.compile(r"^\s*Delete\b", re.I))
    for i, title in enumerate(titles):
        before = {(f.fid, f.occ) for f in await scan_fields(page)}
        deletes_before = await delete.count()
        await adds.nth(i).click()
        await page.wait_for_timeout(1500)
        fields = await scan_fields(page)
        new = [f.as_dict() for f in fields if (f.fid, f.occ) not in before]
        ctrl = await page.evaluate("""() => [...new Set([...document.querySelectorAll('[data-automation-id]')]
            .map(e => e.getAttribute('data-automation-id')).filter(i => /delete|remove|cancel|panel|date|current/i.test(i)))]""")
        rec.sections[title] = {"new_fields": new, "controls": ctrl}
        await sink(f"{tag}_add_{slug(title)}", f"opened section {title!r}; {len(new)} new fields")
        # discard the empty entry so its required sub-fields don't block 'Next'. The new entry is
        # the last one on the page; an entry the tenant pre-opened must never be the one deleted.
        if await delete.count() > deletes_before:
            await delete.last.click()
            await page.wait_for_timeout(900)
            confirm = page.get_by_role("button", name=re.compile(r"^\s*(Delete|Yes|OK|Confirm)\s*$", re.I))
            if await page.locator("[role='dialog'] button").count() and await confirm.count():
                await confirm.last.click()
                await page.wait_for_timeout(700)
        rec.sections[title]["discarded"] = (await delete.count()) == deletes_before


def guest_idxs() -> list[int]:
    report = ARTIFACTS / "public_capture_report.json"
    return [r["idx"] for r in json.loads(report.read_text()) if r["status"] == "guest_no_account"]


async def walk_guest(browser: Browser, listing: Listing, sem: asyncio.Semaphore) -> dict:
    resume = await ensure_test_resume(browser)
    out: dict = {"idx": listing.idx, "company": listing.company, "steps": []}
    async with sem:
        ctx = await browser.new_context(user_agent=user_agent(browser.version),
                                        viewport={"width": 1440, "height": 1000}, locale="en-US",
                                        timezone_id="Asia/Kolkata")
        page = await ctx.new_page()
        page.set_default_timeout(30000)
        say = lambda m: _log(listing, m)
        try:
            await open_listing(page, listing, JOB_READY, say=say)
            await _try_click(page, _sel("legalNoticeAcceptButton"), 1500)
            await _try_click(page, _sel("adventureButton"), 8000)
            await page.wait_for_selector(AFTER_APPLY, state="visible", timeout=25000)
            await _try_click(page, _sel("applyManually"), 5000)
            await page.wait_for_selector(_sel("pageFooterNextButton"), state="visible", timeout=30000)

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
            say(f"wizard -> {out.get('status')}")
    return out


async def main(only: list[int] | None, concurrency: int) -> None:
    idxs = only or guest_idxs()
    listings = load_listings(idxs)
    sem = asyncio.Semaphore(concurrency)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        results = await asyncio.gather(*(walk_guest(browser, l, sem) for l in listings))
        await browser.close()
    path = ARTIFACTS / "wizard_capture_report.json"
    merged = {r["idx"]: r for r in (json.loads(path.read_text()) if path.exists() else [])}
    merged.update({r["idx"]: r for r in results})
    path.write_text(json.dumps([merged[k] for k in sorted(merged)], indent=2))
    print("\n=== wizard summary ===")
    for r in results:
        print(f"{r['idx']:>2} {r['company']:<14} {r.get('status'):<16} steps={[(s['number'], s['name'], s['outcome']) for s in r['steps']]}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", type=int, nargs="*")
    ap.add_argument("--concurrency", type=int, default=1)
    a = ap.parse_args()
    asyncio.run(main(a.only, a.concurrency))
