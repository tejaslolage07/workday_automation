"""A field hidden by an earlier answer in the same sweep must not be asked about or filled.

Reproduces Workday's Work Experience: ticking "I currently work here" hides "To". Offline, static HTML.

    .venv/bin/python tests/test_wizard_stale_field.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.async_api import async_playwright  # noqa: E402

from workday.forms import FieldInfo  # noqa: E402
from workday.wizard import StepRecord, fill_visible_fields  # noqa: E402

PAGE = """
<div data-automation-id="formField-currentlyWorkHere"><label>I currently work here</label>
  <input type="checkbox" id="cur" onclick="document.getElementById('to').style.display = this.checked ? 'none' : 'block'"></div>
<div data-automation-id="formField-endDate" id="to"><label>To *</label>
  <div data-automation-id="dateSectionMonth-input"><input aria-required="true"></div></div>
"""


async def run(page, tick: bool):
    await page.set_content(PAGE)
    asked: list[str] = []

    def resolve(f: FieldInfo):
        if f.key == "currentlyWorkHere":
            return tick
        return None  # nothing known for the end date

    async def ask(f: FieldInfo, failed):
        asked.append(f.key)
        return None

    rec = StepRecord(1, 3, "My Experience")
    skip: set = set()
    for _ in range(4):  # what the wizard's settle loop does
        if not await fill_visible_fields(page, resolve, lambda s: None, rec, ask=ask, skip=skip):
            break
    return asked, rec


async def main() -> None:
    async with async_playwright() as p:
        b = await p.chromium.launch()
        page = await b.new_page()

        asked, rec = await run(page, tick=True)
        assert asked == [], f"asked about a field Workday had hidden: {asked}"
        assert rec.unresolved_required == [], rec.unresolved_required

        asked, rec = await run(page, tick=False)  # control: still visible, so it IS asked
        assert asked == ["endDate"], asked
        assert rec.unresolved_required == ["endDate"], rec.unresolved_required
        await b.close()
    print("stale field: ok")


asyncio.run(main())
