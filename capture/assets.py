"""Fake assets for capture runs (nothing here is the user's real data)."""
from __future__ import annotations

from pathlib import Path

from playwright.async_api import Browser

ASSETS = Path(__file__).resolve().parent / "assets"
TEST_RESUME = ASSETS / "test_resume.pdf"

_HTML = """<html><body style="font-family:Helvetica,Arial,sans-serif;margin:40px;color:#222">
<h1 style="margin-bottom:0">Test Candidate</h1>
<p style="margin-top:4px">Bengaluru, India &middot; TEST RESUME - NOT A REAL CANDIDATE</p>
<h2>Summary</h2><p>Software engineer used only to exercise job-application forms during automated testing.</p>
<h2>Experience</h2>
<p><b>Software Engineer</b>, Test Company Pvt Ltd &mdash; Jan 2023 to Present<br>
Built and maintained backend services in Python.</p>
<h2>Education</h2><p><b>B.Tech, Computer Science</b>, Test Institute of Technology &mdash; 2018 to 2022</p>
<h2>Skills</h2><p>Python, SQL, REST APIs, Testing</p>
</body></html>"""


async def ensure_test_resume(browser: Browser) -> Path:
    """Render the fake resume with Chromium itself (no extra PDF dependency)."""
    if TEST_RESUME.exists():
        return TEST_RESUME
    ASSETS.mkdir(exist_ok=True)
    ctx = await browser.new_context()
    page = await ctx.new_page()
    await page.set_content(_HTML)
    await page.pdf(path=str(TEST_RESUME), format="A4")
    await ctx.close()
    return TEST_RESUME
