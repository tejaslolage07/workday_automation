"""Browser check of Profile > Workday accounts: the 'already have a login' form and readable errors
(needs the server on 127.0.0.1:8000).

    .venv/bin/python tests/test_ui_accounts.py [screenshot-path]
"""
import asyncio
import os
import sys
import uuid

from playwright.async_api import async_playwright


async def main(shot: str | None) -> None:
    problems: list[str] = []
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        pg = await (await b.new_context(viewport={"width": 1280, "height": 760})).new_page()
        pg.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        await pg.goto(os.environ.get("APP_BASE", "http://127.0.0.1:8000/"))   # a throwaway server, not a real one
        await pg.get_by_text("New here? Create an account").click()
        await pg.locator("input[type=email]").fill(f"ui-{uuid.uuid4().hex[:6]}@local.test")
        await pg.locator("input[type=password]").fill("correct-horse-battery-9")
        await pg.get_by_role("button", name="Create account").click()
        await pg.wait_for_selector("text=Apply to a job")
        await pg.get_by_role("button", name="Profile").click()
        await pg.get_by_role("button", name="Workday accounts", exact=True).click()
        await pg.wait_for_selector("text=Already have a login at a company?")

        await pg.locator("input[type=password]").fill("x")        # company left empty -> server-side 422
        await pg.get_by_role("button", name="Save account").click()
        await pg.wait_for_selector(".msg.err")
        text = await pg.locator(".msg.err").inner_text()
        if "[object" in text or "company" not in text.lower() or "required" not in text.lower():
            problems.append(f"validation error shown as {text!r}")

        await pg.locator("input[type=text]").fill("not a company!!")   # server-side 400 with its own message
        await pg.get_by_role("button", name="Save account").click()
        await pg.wait_for_function("document.querySelector('.msg.err')?.innerText.includes('Workday name')")
        if shot:
            await pg.screenshot(path=shot)
        await b.close()
    if problems:
        print("FAIL:\n  " + "\n  ".join(problems))
        sys.exit(1)
    print("UI accounts form: ok (errors are readable)")


asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None))
