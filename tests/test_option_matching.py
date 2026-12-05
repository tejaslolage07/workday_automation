"""Offline checks of option matching/scoping against static HTML (no network, no Workday).

    .venv/bin/python tests/test_option_matching.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.async_api import async_playwright  # noqa: E402

from workday.forms import _click_option, _visible_options, ck, covers  # noqa: E402

PAGE = """
<div id="stale" role="listbox"><div role="option">Welder Training and Testing Institute</div></div>
<div id="live" role="listbox">
  <div role="option">Select One</div><div role="option">M.Eng</div><div role="option">B.Eng</div>
  <div role="option">B.S.</div><div role="option">BSc</div><div role="option">Not declared</div>
  <div role="option">No</div><div role="option">Other</div>
</div>
<script>window.clicked = null;
document.querySelectorAll('[role=option]').forEach(e => e.addEventListener('click', () => window.clicked = e.innerText));</script>
"""


async def clicked(page):
    return await page.evaluate("window.clicked")


def check_whole_word_name_matching() -> None:
    """A typeahead pick must name everything the user asked for. Every WRONG pair below was really selected by the old
    'contains the first word' rule against Cisco's School list."""
    wrong = [
        ("Indian Institute of Information Technology", "Indian Institute of Technology Goa"),
        ("Arkansas State University, Mountain Home", "Mount Carmel University"),
        ("Indian Institute of Science", "Indian Institute of Science Education and Research Goa"),
        ("Indian Institute of Technology Bombay", "IIT Goa"),
        ("MySQL", "SQL"), ("Smith College", "MIT"),
    ]
    for label, wanted in wrong:
        assert not covers(label, wanted), (label, wanted)
    right = [
        ("Stanford University", "Stanford University"), ("Python (Programming Language)", "Python"),
        ("Indian Institute of Technology, Bombay", "Indian Institute of Technology Bombay"),   # punctuation/comma differences
        ("Universite de Montreal", "Universit\u00e9 de Montr\u00e9al"),                          # accents
        ("Massachusetts Institute of Technology (MIT)", "Massachusetts Institute of Technology"),
        ("SQL Server", "SQL"),
    ]
    for label, wanted in right:
        assert covers(label, wanted), (label, wanted)
    assert not covers("Anything", "")       # nothing asked, nothing to match
    print("whole-word name matching: ok")


async def main() -> None:
    check_whole_word_name_matching()
    assert ck("B.S.") == ck("BS") == "bs" and ck("Bachelor's") == ck("Bachelors")
    async with async_playwright() as p:
        b = await p.chromium.launch()
        page = await b.new_page()
        await page.set_content(PAGE)

        # scoping: the stale list is not part of the open dropdown
        scoped = await _visible_options(page, "live")
        assert "Welder Training and Testing Institute" not in scoped and "B.Eng" in scoped, scoped
        unscoped = await _visible_options(page, None)
        assert "Welder Training and Testing Institute" in unscoped  # the bug the scope fixes

        assert await _click_option(page, ["B.Tech", "B.E", "B.Eng", "BSc"], "live") == "b.eng"   # synonym order wins
        assert await _click_option(page, ["BS"], "live") == "b.s."                              # punctuation-blind
        assert await _click_option(page, ["No"], "live") == "no"                                # exact beats 'Not declared'
        assert await _click_option(page, ["Doctorate"], "live") is None                         # no guessing
        await b.close()
    print("option matching: ok")


asyncio.run(main())
