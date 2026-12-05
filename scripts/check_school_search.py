"""Live check of the searchable-list picker against a real tenant's School list (default: Cisco).

A name that is NOT in the list must come back as "not found" with nothing selected: the picker once chose a wrong
school for it ("Mount Carmel University" -> "Arkansas State University, Mountain Home"). Names that ARE in the list
must still be found. Each case uses a fresh Education entry that is deleted afterwards.

Uses the capture TEST account for the tenant and a fake persona (our own store, never printed). Never submits.

    .venv/bin/python scripts/check_school_search.py
"""
import asyncio
import dataclasses
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from playwright.async_api import async_playwright  # noqa: E402

from capture import accounts  # noqa: E402
from capture.account_capture import reach_auth  # noqa: E402
from capture.assets import ensure_test_resume  # noqa: E402
from capture.common import load_listings, user_agent  # noqa: E402
from capture.persona import resolver  # noqa: E402
from workday import forms  # noqa: E402
from workday.sections import ensure_entries, open_entries, remove_entry  # noqa: E402
from workday.wizard import run_wizard  # noqa: E402

JOB = "https://cisco.wd5.myworkdayjobs.com/en-US/Cisco_Careers/job/Bangalore-India/Forward-Deployed-Engineer_2027880"
NOT_IN_LIST = ["Indian Institute of Technology Goa", "Indian Institute of Technology, Goa", "IIT Goa", "Mount Carmel University",
               "Indian Institute of Science Education and Research Goa"]
IN_LIST = {"Stanford University": "Stanford University", "Indian Institute of Technology Bombay": "Indian Institute of Technology Bombay",
           "Goa University": "Goa University", "Indian Institute of Science": "Indian Institute of Science"}
results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append(ok)
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{(' - ' + detail) if detail else ''}", flush=True)


class Done(Exception):
    pass


async def noop_sink(*a, **k):
    return None


async def main() -> None:
    base = load_listings([2])[0]
    listing = dataclasses.replace(base, url=JOB, job_path="Bangalore-India/Forward-Deployed-Engineer_2027880", site="Cisco_Careers", locale="en-US")
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        resume = await ensure_test_resume(browser)
        ctx = await browser.new_context(user_agent=user_agent(browser.version), viewport={"width": 1440, "height": 1000}, locale="en-US", timezone_id="Asia/Kolkata")
        page = await ctx.new_page()
        page.set_default_timeout(30000)
        say = lambda m: None
        try:
            await reach_auth(page, listing, say)
            acct = accounts.get_account("cisco")
            state, _ = await accounts.sign_in(page, listing, acct["email"], acct["password"], say)
            if state != "wizard":
                raise SystemExit(f"could not reach the application form: {state}")

            async def one(wanted: str):
                have = await open_entries(page, "schoolName,school")
                await ensure_entries(page, "Education", have + 1, say)                  # a fresh, empty entry: the last one
                f = [x for x in await forms.scan_fields(page) if x.key in ("school", "schoolName")][-1]
                assert not f.value, "expected an empty school field"
                got = await forms.fill_multiselect(page, f, [wanted], collect=False)
                chips = forms._loc(page, f).locator("[data-automation-id='selectedItem']")
                held = [(await chips.nth(i).inner_text()).strip() for i in range(await chips.count())]
                removed = await remove_entry(page, f, say)
                return got, held, removed

            async def prep(page_, rec, sink):
                if "experience" not in rec.name.lower():
                    return
                removals: list[bool] = []
                start = await open_entries(page_, "schoolName,school")
                print("names that are NOT in the list (must be refused, nothing selected):")
                for w in NOT_IN_LIST:
                    got, held, removed = await one(w)
                    removals.append(removed)
                    check(f"{w!r}", got is None and not held, f"returned {got!r}, field held {held}")
                print("names that ARE in the list (must still be found):")
                for w, want in IN_LIST.items():
                    got, held, removed = await one(w)
                    removals.append(removed)
                    check(f"{w!r}", got == want and held == [want], f"returned {got!r}, field held {held}")
                check("every test entry was removed again", all(removals) and await open_entries(page_, "schoolName,school") == start,
                      f"{sum(removals)}/{len(removals)} removed")
                raise Done

            await run_wizard(page, resolver(resume_path=str(resume)), noop_sink, say, prep_step=prep)
        except Done:
            pass
        finally:
            await ctx.close()
            await browser.close()


asyncio.run(main())
print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if results and all(results) else 1)
