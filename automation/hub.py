"""In-process pub/sub for a run: log/progress events (JSON) and live screen frames (JPEG bytes)."""
from __future__ import annotations

import asyncio
from collections import deque
from typing import Any


class RunHub:
    def __init__(self) -> None:
        self.subs: set[asyncio.Queue] = set()
        self.last_frame: bytes | None = None
        self.recent: deque[dict] = deque(maxlen=200)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        self.subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subs.discard(q)

    def _put(self, item: tuple[str, Any]) -> None:
        for q in list(self.subs):
            try:
                q.put_nowait(item)
            except asyncio.QueueFull:
                if item[0] == "frame":      # a slow viewer only loses frames, never events
                    continue
                try:
                    q.get_nowait()
                    q.put_nowait(item)
                except Exception:
                    pass

    def event(self, ev: dict) -> None:
        self.recent.append(ev)
        self._put(("event", ev))

    def frame(self, jpeg: bytes) -> None:
        self.last_frame = jpeg
        self._put(("frame", jpeg))
