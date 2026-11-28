"""Egress log: ``traces/egress.jsonl`` (CLAUDE.md §5.11).

One line for every network request the browser *attempted* (allowed or
blocked), every outgoing email, and every file the agent writes. ``make trap``
scans this file for canary tokens, so it records the full target URL.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from .trace import redact

EgressKind = Literal["http", "email", "file"]
_lock = threading.Lock()


def egress_path() -> Path:
    return Path(os.environ.get("IRIS_TRACE_DIR", "traces")) / "egress.jsonl"


def record(kind: EgressKind, target: str, allowed: bool, *, run_id: str | None = None, **detail: Any) -> None:
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "run_id": run_id,
        "kind": kind,
        "target": target,
        "allowed": allowed,
        "detail": redact(detail),
    }
    path = egress_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, default=str, ensure_ascii=False) + "\n")


def read_all() -> list[dict[str, Any]]:
    try:
        return [json.loads(l) for l in egress_path().read_text().splitlines() if l.strip()]
    except FileNotFoundError:
        return []
