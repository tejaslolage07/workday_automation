"""Small Playwright helpers shared by the Workday engine."""
from __future__ import annotations

from playwright.async_api import Page


async def evaluate(page: Page, js: str, arg=None, tries: int = 4):
    """``page.evaluate`` that survives the SPA navigating underneath it (Workday does this right
    after Create Account / Next): "Execution context was destroyed" is retried once the new
    document is ready; any other error propagates."""
    for attempt in range(tries):
        try:
            return await (page.evaluate(js) if arg is None else page.evaluate(js, arg))
        except Exception as e:
            msg = str(e)
            navigated = "context was destroyed" in msg or "navigation" in msg.lower()
            if attempt == tries - 1 or not navigated:
                raise
            await page.wait_for_load_state("domcontentloaded")
            await page.wait_for_timeout(800)
