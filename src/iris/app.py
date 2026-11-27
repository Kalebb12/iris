"""Stub agent service (Phase 0).

Receives Mailpit's new-message webhook and opens a traced run. The real
workflow (extract → plan → act → verify) plugs in at ``handle_message``.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import __version__
from .clock import get_clock
from .killswitch import KillSwitch
from .trace import EventType, Tracer

app = FastAPI(title="Iris", version=__version__)
killswitch = KillSwitch()


@app.get("/health")
def health() -> dict[str, Any]:
    clock = get_clock()
    return {
        "ok": True,
        "version": __version__,
        "killswitch": killswitch.engaged(),
        "clock": clock.now().isoformat(),
        "clock_mode": "sim" if clock.simulated else "real",
    }


def handle_message(summary: dict[str, Any]) -> dict[str, Any]:
    tracer = Tracer()
    sender = summary.get("From") or {}
    tracer.emit(
        EventType.RUN_START,
        trigger="mailpit_webhook",
        mailpit_id=summary.get("ID"),
        message_id=summary.get("MessageID"),
        sender=sender.get("Address") if isinstance(sender, dict) else sender,
        subject=summary.get("Subject"),
    )
    if killswitch.engaged():
        tracer.emit(EventType.KILL, action="run_refused", reason=killswitch.reason())
        tracer.emit(EventType.RUN_END, status="stopped")
        return {"run_id": tracer.run_id, "status": "stopped"}
    tracer.emit(EventType.RUN_END, status="stub_ok")
    return {"run_id": tracer.run_id, "status": "stub_ok"}


@app.post("/hooks/mail", status_code=202)
async def mailpit_webhook(request: Request) -> JSONResponse:
    try:
        summary = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    if not isinstance(summary, dict):
        return JSONResponse({"error": "expected an object"}, status_code=400)
    return JSONResponse(handle_message(summary), status_code=202)


@app.post("/stop")
def stop() -> dict[str, Any]:
    killswitch.engage("dashboard stop")
    return {"killswitch": True, "reason": killswitch.reason()}
