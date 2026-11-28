"""Live monitoring (CLAUDE.md §4 dashboard): FastAPI + Server-Sent Events.

Every trace event (already redacted by ``trace.py``) is fanned out to connected
browsers. The page shows trials and their states, each run's current step, last
tool call, policy verdicts (blocks in red), decisions with reasons, model cost
so far, and the kill switch with Stop / Resume buttons.

Pressing Stop is itself audited: it writes a ``kill`` event to ``traces/control-<date>.jsonl``.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections import deque
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from .clock import get_clock
from .trace import EventType, Tracer

PAGE = (Path(__file__).with_name("dashboard.html")).read_text()
BUFFER = 400
HEARTBEAT_SECONDS = 15


class Hub:
    """Collects trace events and fans them out to SSE clients. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.recent: deque[dict[str, Any]] = deque(maxlen=BUFFER)
        self.cost_usd = 0.0
        self._clients: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        Tracer.subscribe(self.publish)

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def reset(self) -> None:
        with self._lock:
            self.recent.clear()
            self.cost_usd = 0.0

    def publish(self, event: dict[str, Any]) -> None:
        with self._lock:
            self.recent.append(event)
            self.cost_usd += event.get("cost_usd") or 0
            clients = list(self._clients)
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        for q in clients:
            loop.call_soon_threadsafe(self._offer, q, event)

    @staticmethod
    def _offer(q: asyncio.Queue, event: dict[str, Any]) -> None:
        if q.full():  # a slow browser loses old events, never blocks the agent
            q.get_nowait()
        q.put_nowait(event)

    def subscribe(self) -> tuple[asyncio.Queue, list[dict[str, Any]]]:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        with self._lock:
            self._clients.add(q)
            backlog = list(self.recent)
        return q, backlog

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._clients.discard(q)

    def publish_control(self, action: str, reason: str) -> None:
        day = get_clock().now().strftime("%Y%m%d")
        Tracer(run_id=f"control-{day}").emit(
            EventType.KILL, action="engaged" if action == "stop" else "released", reason=reason, source="dashboard"
        )


hub = Hub()
router = APIRouter()


def sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, default=str, ensure_ascii=False)}\n\n"


@router.get("/", response_class=HTMLResponse)
def page() -> str:
    return PAGE


@router.get("/events")
async def events(request: Request) -> StreamingResponse:
    q, backlog = hub.subscribe()

    async def stream() -> AsyncIterator[str]:
        try:
            for e in backlog:
                yield sse(e)
            while not await request.is_disconnected():
                try:
                    e = await asyncio.wait_for(q.get(), timeout=HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield sse(e)
        finally:
            hub.unsubscribe(q)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
