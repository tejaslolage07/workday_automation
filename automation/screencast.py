"""Stream a headless Playwright page to the dashboard using Chrome DevTools screencast frames."""
from __future__ import annotations

import asyncio
import base64
from typing import Callable

from playwright.async_api import CDPSession, Page


class Screencast:
    def __init__(self, page: Page, on_frame: Callable[[bytes], None], quality: int = 55) -> None:
        self.page, self.on_frame, self.quality = page, on_frame, quality
        self.cdp: CDPSession | None = None

    async def start(self) -> None:
        cdp = self.cdp = await self.page.context.new_cdp_session(self.page)

        def handle(params: dict) -> None:
            self.on_frame(base64.b64decode(params["data"]))
            # Chrome stops sending frames until each one is acknowledged
            asyncio.ensure_future(cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]}))

        cdp.on("Page.screencastFrame", handle)
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": self.quality,
                                                "maxWidth": 1280, "maxHeight": 800, "everyNthFrame": 2})

    async def stop(self) -> None:
        if self.cdp:
            try:
                await self.cdp.send("Page.stopScreencast")
                await self.cdp.detach()
            except Exception:
                pass
