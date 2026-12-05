"""Repeatable 'My Experience' sections (Work Experience, Education, ...) and the final Submit.

Facts from the capture: some tenants (e.g. Adobe) open one REQUIRED Work Experience and Education
entry up front; others open none and show 'Add'. The first button reads 'Add', later ones 'Add Another'.
"""
from __future__ import annotations

import re
from typing import Callable

from playwright.async_api import Page

from . import pw

from .wizard import NEXT_BTN, footer_label

# section heading -> a field key that exists once an entry is open (used to count open entries)
SECTIONS = {"Work Experience": "jobTitle", "Education": "schoolName,school", "Certifications": "certification",
            "Languages": "language", "Websites": "url"}

_TITLES_JS = """() => [...document.querySelectorAll("[data-automation-id='add-button']")].map(e => {
    let n = e;
    for (let k = 0; k < 8 && n; k++) { n = n.parentElement; const h = n && n.querySelector('h2,h3,h4');
        if (h) return h.innerText.trim(); }
    return ''; })"""


async def open_entries(page: Page, probe: str) -> int:
    loc = page.locator(", ".join(f"[data-automation-id='formField-{k}']" for k in probe.split(",")))
    n = 0
    for i in range(await loc.count()):
        if await loc.nth(i).is_visible():
            n += 1
    return n


async def ensure_entries(page: Page, title: str, needed: int, say: Callable[[str], None] = print) -> int:
    """Open entries until ``needed`` exist for the section. Never removes anything."""
    probe = SECTIONS[title]
    have = await open_entries(page, probe)
    guard = 0
    while have < needed and guard < needed + 2:
        guard += 1
        titles = await pw.evaluate(page, _TITLES_JS)
        idx = next((i for i, t in enumerate(titles) if t.lower().startswith(title.lower())), None)
        if idx is None:
            say(f"  ! no 'Add' button found for {title}")
            break
        await page.locator("[data-automation-id='add-button']").nth(idx).click()
        await page.wait_for_timeout(1200)
        now = await open_entries(page, probe)
        if now <= have:
            say(f"  ! clicking Add for {title} did not open an entry")
            break
        have = now
    return have


SUBMITTED_RE = re.compile(r"application (has been |was )?(successfully )?submitted|thank you for (applying|your (application|interest))|"
                          r"we('| ha)ve received your application|successfully (applied|submitted)", re.I)


async def submit_application(page: Page, say: Callable[[str], None] = print) -> tuple[bool, str]:
    """Click the final Submit. ONLY called after the user's explicit confirmation (or with
    auto-submit enabled). Refuses unless the footer button is literally 'Submit'."""
    label = await footer_label(page)
    if not re.fullmatch(r"submit( application)?", label.strip(), re.I):
        return False, f"footer button is {label!r}, not Submit - not clicking"
    await page.locator(NEXT_BTN).first.click()
    for _ in range(60):  # up to ~60s for the confirmation page
        await page.wait_for_timeout(1000)
        body = " ".join((await page.locator("body").inner_text()).split())
        if SUBMITTED_RE.search(body):
            return True, "confirmation page shown"
        errs = await page.locator("[data-automation-id='errorHeading']").all_inner_texts()
        if errs:
            return False, "validation errors on submit: " + " ".join(" ".join(errs).split())[:300]
    return False, "no confirmation page within 60s (the application may or may not have gone through)"
