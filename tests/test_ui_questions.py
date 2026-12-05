"""Browser check of the Profile > Common questions tab (needs the server on 127.0.0.1:8000).

    .venv/bin/python tests/test_ui_questions.py [screenshot-path]
"""
import asyncio
import os
import sys
import uuid

from playwright.async_api import async_playwright

BASE = os.environ.get("APP_BASE", "http://127.0.0.1:8000/")   # point at a throwaway server, not a real one
LEGAL = ["Legally authorised to work in the job's country?", "Will you need visa sponsorship?", "Willing to relocate?",
         "Are you 18 or older?"]


async def main(shot: str | None) -> None:
    problems: list[str] = []
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        pg = await (await b.new_context(viewport={"width": 1280, "height": 900})).new_page()
        pg.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        pg.on("console", lambda m: problems.append(f"console.{m.type}: {m.text}") if m.type == "error" and "401" not in m.text else None)
        await pg.goto(BASE)
        await pg.get_by_text("New here? Create an account").click()
        await pg.locator("input[type=email]").fill(f"ui-{uuid.uuid4().hex[:6]}@local.test")
        await pg.locator("input[type=password]").fill("correct-horse-battery-9")
        await pg.get_by_role("button", name="Create account").click()
        await pg.wait_for_selector("text=Apply to a job")
        await pg.get_by_role("button", name="Profile").click()
        await pg.get_by_role("button", name="Common questions", exact=True).click()

        sel = lambda label: pg.locator(f"label.f:has-text({label!r}) select")
        for label in LEGAL:
            value = await sel(label).evaluate("e => e.options[e.selectedIndex].text")
            if value != "Ask me when it comes up":
                problems.append(f"{label!r} defaults to {value!r}, expected 'Ask me when it comes up'")

        await sel(LEGAL[0]).select_option("yes")
        await sel(LEGAL[1]).select_option("no")
        await pg.get_by_role("button", name="Save profile").click()
        await pg.wait_for_selector("text=Saved")
        if shot:
            await pg.screenshot(path=shot)
        await pg.reload()
        await pg.get_by_role("button", name="Profile").click()
        await pg.get_by_role("button", name="Common questions", exact=True).click()
        got = [await sel(l).evaluate("e => e.options[e.selectedIndex].text") for l in LEGAL]
        if got != ["Yes", "No", "Ask me when it comes up", "Ask me when it comes up"]:
            problems.append(f"after save+reload the answers were {got}")
        await b.close()
    if problems:
        print("FAIL:\n  " + "\n  ".join(problems))
        sys.exit(1)
    print("UI questions tab: ok (defaults to 'ask me', choices persist, no console errors)")


asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None))
