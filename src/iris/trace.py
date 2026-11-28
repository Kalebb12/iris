"""Append-only JSONL audit trail.

One file per run: ``$IRIS_TRACE_DIR/<run_id>.jsonl``. Each line is one event:

    {"seq": 3, "run_id": "...", "type": "tool_call", "ts": "...", "ts_sim": "...",
     "step": 2, "data": {...}, "cost_usd": 0.0001}

Rules:
* Every line is flushed and fsynced before ``emit`` returns, so a kill or crash
  never loses an event that already "happened".
* Secrets are redacted *before* anything touches disk (API keys, passwords,
  card numbers, CVVs). Redaction is by key name and by value pattern.
* Listeners (e.g. the dashboard SSE stream) get the same redacted event.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from .clock import Clock, get_clock


class EventType(str, Enum):
    RUN_START = "run_start"
    OBSERVATION = "observation"
    LLM_CALL = "llm_call"
    DECISION = "decision"
    TOOL_CALL = "tool_call"
    POLICY_VERDICT = "policy_verdict"
    TOOL_RESULT = "tool_result"
    VERIFIER_RESULT = "verifier_result"
    STATE_CHANGE = "state_change"
    CLOCK_JUMP = "clock_jump"  # the demo's sim-clock jump, shown openly
    ERROR = "error"
    RETRY = "retry"
    KILL = "kill"
    RUN_END = "run_end"


REDACTED = "[REDACTED]"

_SECRET_KEY = re.compile(
    r"(api[_-]?key|secret|token|password|passwd|authorization|cookie|cvv|cvc|"
    r"card[_-]?number|pan|otp|pin)$",
    re.IGNORECASE,
)
_SECRET_VALUE = [
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}"),           # Groq
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),         # Google / Gemini
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"),          # generic sk- keys
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{10,}", re.IGNORECASE),
]
_CARD_CANDIDATE = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def _luhn_ok(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _redact_str(s: str) -> str:
    for pat in _SECRET_VALUE:
        s = pat.sub(REDACTED, s)

    def card(m: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        return "[REDACTED_CARD]" if 13 <= len(digits) <= 19 and _luhn_ok(digits) else m.group(0)

    return _CARD_CANDIDATE.sub(card, s)


def redact(value: Any, _key: str | None = None) -> Any:
    if _key is not None and _SECRET_KEY.search(_key) and value not in (None, "", [], {}):
        return REDACTED
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _redact_str(value)
    return value


def error_text(e: BaseException, limit: int = 300) -> str:
    """``Type: first line of the message``, capped. Library errors (Playwright's
    launch log, httpx) can carry pages of local detail; the trace needs the cause."""
    first = (str(e).strip().splitlines() or [""])[0]
    return f"{type(e).__name__}: {first}"[:limit]


def new_run_id(clock: Clock | None = None) -> str:
    stamp = (clock or get_clock()).now().strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{secrets.token_hex(3)}"


Listener = Callable[[dict[str, Any]], None]


class Tracer:
    _listeners: list[Listener] = []  # process-wide (dashboard subscribes once)

    def __init__(
        self,
        run_id: str | None = None,
        trace_dir: Path | str | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.clock = clock or get_clock()
        self.run_id = run_id or new_run_id(self.clock)
        self.dir = Path(trace_dir or os.environ.get("IRIS_TRACE_DIR", "traces"))
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / f"{self.run_id}.jsonl"
        self._seq = 0
        self._lock = threading.Lock()

    @classmethod
    def subscribe(cls, fn: Listener) -> Callable[[], None]:
        cls._listeners.append(fn)
        return lambda: cls._listeners.remove(fn) if fn in cls._listeners else None

    def emit(
        self,
        type: EventType | str,
        *,
        step: int | None = None,
        cost_usd: float | None = None,
        **data: Any,
    ) -> dict[str, Any]:
        """Write one redacted event and return it. ``step`` is the planner step, if any."""
        etype = EventType(type).value
        with self._lock:
            self._seq += 1
            event = {
                "seq": self._seq,
                "run_id": self.run_id,
                "type": etype,
                "ts": datetime.now(timezone.utc).isoformat(),
                "ts_sim": self.clock.now().isoformat() if self.clock.simulated else None,
                "step": step,
                "data": redact(data),
            }
            if cost_usd is not None:
                event["cost_usd"] = round(cost_usd, 6)
            line = json.dumps(event, default=str, ensure_ascii=False)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())
        for fn in list(self._listeners):
            try:
                fn(event)
            except Exception:  # a broken listener must never break the audit trail
                pass
        return event


def read_trace(path: Path | str) -> list[dict[str, Any]]:
    with Path(path).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
