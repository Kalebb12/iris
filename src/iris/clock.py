"""Time source for Iris.

Everything that asks "what time is it?" goes through here, so the demo can
jump past a trial's end date openly instead of waiting days.

* ``RealClock`` — wall time, UTC.
* ``SimClock``  — wall time + an offset stored in ``$IRIS_STATE_DIR/clock.json``.
  The offset is re-read on every call, so ``iris clock advance 8d`` from the CLI
  is seen immediately by a running agent.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime: ...

    @property
    def simulated(self) -> bool: ...


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class RealClock:
    simulated = False

    def now(self) -> datetime:
        return _utcnow()


class SimClock:
    simulated = True

    def __init__(self, state_file: Path | str) -> None:
        self.state_file = Path(state_file)

    def _offset(self) -> timedelta:
        try:
            data = json.loads(self.state_file.read_text())
            return timedelta(seconds=float(data.get("offset_seconds", 0)))
        except (FileNotFoundError, json.JSONDecodeError, ValueError, TypeError):
            return timedelta(0)

    def _write(self, offset: timedelta) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"offset_seconds": offset.total_seconds()}))
        os.replace(tmp, self.state_file)  # atomic: a reader never sees half a file

    @property
    def offset(self) -> timedelta:
        return self._offset()

    def now(self) -> datetime:
        return _utcnow() + self._offset()

    def advance(self, delta: timedelta) -> datetime:
        if delta < timedelta(0):
            raise ValueError("the simulated clock only moves forward")
        self._write(self._offset() + delta)
        return self.now()

    def set(self, when: datetime) -> datetime:
        if when.tzinfo is None:
            raise ValueError("pass a timezone-aware datetime")
        self._write(when - _utcnow())
        return self.now()

    def reset(self) -> None:
        self._write(timedelta(0))


_DURATION = re.compile(r"(\d+(?:\.\d+)?)\s*([dhms])")
_UNITS = {"d": "days", "h": "hours", "m": "minutes", "s": "seconds"}


def parse_duration(text: str) -> timedelta:
    """Parse ``"8d"``, ``"1d12h"``, ``"90m"`` into a timedelta."""
    text = text.strip().lower()
    parts = _DURATION.findall(text)
    if not parts or _DURATION.sub("", text).strip():
        raise ValueError(f"bad duration: {text!r} (use e.g. 8d, 1d12h, 90m)")
    return sum((timedelta(**{_UNITS[u]: float(n)}) for n, u in parts), timedelta(0))


def state_dir() -> Path:
    return Path(os.environ.get("IRIS_STATE_DIR", "var"))


def get_clock() -> RealClock | SimClock:
    mode = os.environ.get("IRIS_CLOCK", "sim").lower()
    if mode == "real":
        return RealClock()
    if mode == "sim":
        return SimClock(state_dir() / "clock.json")
    raise ValueError(f"IRIS_CLOCK must be 'real' or 'sim', got {mode!r}")
