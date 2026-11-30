"""Kill switch.

Engaged by any of:
* ``iris stop`` (CLI) — writes the STOP file
* the dashboard Stop button — calls ``engage()``
* creating the STOP file by hand: ``touch var/STOP``

Once engaged, ``check()`` raises :class:`Stopped` and ``guard()`` cancels the
in-flight awaitable (e.g. a pending browser click or LLM call) within one poll
interval. Nothing resumes until ``reset()`` / ``iris resume``. The file survives
restarts on purpose: a crashed-and-restarted agent must stay stopped.

The STOP file is the single source of truth, so a stop or resume from any
process (CLI, dashboard, ``touch var/STOP``) is seen by every other process. The
in-memory flag is only a fallback for when the file cannot be written.

The file lives in the state dir (``var/STOP`` by default) because ``var/`` is the
one folder the host CLI and every docker container share, so ``make stop`` on
the host reaches the agent inside docker.
"""

from __future__ import annotations

import asyncio
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, TypeVar

T = TypeVar("T")


class Stopped(Exception):
    """The kill switch is engaged. Do not catch this to carry on."""

    def __init__(self, reason: str = "") -> None:
        super().__init__(reason or "kill switch engaged")
        self.reason = reason


def default_stop_file() -> Path:
    """``$IRIS_STOP_FILE`` if set, else ``STOP`` inside the shared state dir (``var/``)."""
    return Path(os.environ.get("IRIS_STOP_FILE") or Path(os.environ.get("IRIS_STATE_DIR") or "var") / "STOP")


class KillSwitch:
    def __init__(self, stop_file: Path | str | None = None) -> None:
        self.stop_file = Path(stop_file or default_stop_file())
        self._event = threading.Event()

    def engaged(self) -> bool:
        return self.stop_file.exists() or self._event.is_set()

    def reason(self) -> str:
        try:
            return self.stop_file.read_text().strip()
        except FileNotFoundError:
            return "engaged in-process" if self._event.is_set() else ""

    def engage(self, reason: str = "manual stop") -> None:
        stamp = datetime.now(timezone.utc).isoformat()
        try:
            self.stop_file.parent.mkdir(parents=True, exist_ok=True)
            self.stop_file.write_text(f"{stamp} {reason}\n")
        except OSError:
            self._event.set()  # can't write the file: still stop this process

    def reset(self) -> None:
        self._event.clear()
        self.stop_file.unlink(missing_ok=True)

    def check(self) -> None:
        if self.engaged():
            raise Stopped(self.reason())

    async def guard(self, aw: Awaitable[T], poll: float = 0.1) -> T:
        """Await ``aw`` but cancel it as soon as the switch is engaged."""
        if self.engaged():
            if asyncio.iscoroutine(aw):
                aw.close()  # never started; close it so nothing half-runs
            raise Stopped(self.reason())
        task = asyncio.ensure_future(aw)
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=poll)
                if done:
                    return task.result()
                if self.engaged():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                    raise Stopped(self.reason())
        finally:
            if not task.done():
                task.cancel()
