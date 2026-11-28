"""Agent service.

* Mail in: Mailpit POSTs a message summary to ``/hooks/mail`` (fast path), and a
  poller lists the inbox every few seconds (reliable path; Mailpit drops
  webhooks in bursts). Either way the message is *claimed* once in SQLite, then
  processed as its own asyncio task: fetch raw → quarantined extractor → workflow.
* Jobs: a second loop runs scheduled work (the Verify ledger check) on the sim clock.
* Control: ``/stop`` and ``/resume`` (also ``iris stop`` and the ``STOP`` file),
  ``/status``, and the live dashboard at ``/`` (see ``dashboard.py``).

Runs are concurrent, so a Stop pressed mid-run reaches the run that is working:
its pending tool or model call is cancelled at the next kill-switch guard.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from typing import Any, Awaitable, Callable

import httpx
from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import JSONResponse

from . import __version__, dashboard, intake
from .clock import get_clock
from .extractor import extract_bytes
from .inputs import InputKind
from .killswitch import KillSwitch, Stopped
from .llm import LLM
from .store import Store
from .trace import EventType, Tracer, error_text
from .workflow import Workflow

killswitch = KillSwitch()
POLL_SECONDS = float(os.environ.get("IRIS_MAIL_POLL_SECONDS", "5"))
JOB_SECONDS = float(os.environ.get("IRIS_JOB_POLL_SECONDS", "2"))
MAX_CONCURRENT_RUNS = int(os.environ.get("IRIS_MAX_CONCURRENT_RUNS", "3"))

RawFetcher = Callable[[str], Awaitable[bytes]]


async def fetch_raw_from_mailpit(message_id: str) -> bytes:
    base = os.environ.get("MAILPIT_API", "http://localhost:8025").rstrip("/")
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{base}/api/v1/message/{message_id}/raw")
        r.raise_for_status()
        return r.content


async def list_mailpit_ids(limit: int = 100) -> list[dict[str, Any]]:
    base = os.environ.get("MAILPIT_API", "http://localhost:8025").rstrip("/")
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{base}/api/v1/messages", params={"limit": limit})
        r.raise_for_status()
        return r.json().get("messages", [])


fetch_raw: RawFetcher = fetch_raw_from_mailpit
list_messages: Callable[[], Awaitable[list[dict[str, Any]]]] = list_mailpit_ids
make_llm: Callable[[], Any] = lambda: LLM(killswitch=killswitch)  # noqa: E731
_store: Store | None = None
_workflow: Workflow | None = None
_running: set[asyncio.Task] = set()
_slots: asyncio.Semaphore | None = None


def store() -> Store:
    global _store
    if _store is None:
        _store = Store()
    return _store


def workflow() -> Workflow:
    global _workflow
    if _workflow is None or _workflow.store is not store():
        _workflow = Workflow(store(), make_llm, killswitch=killswitch)
    return _workflow


def _sem() -> asyncio.Semaphore:
    global _slots
    if _slots is None:
        _slots = asyncio.Semaphore(MAX_CONCURRENT_RUNS)
    return _slots


# ---------------------------------------------------------------- runs


def claim(summary: dict[str, Any], trigger: str) -> Tracer | None:
    """Atomically claim a message and open its trace. None if already claimed."""
    tracer = Tracer()
    if not store().claim_message(summary["ID"], tracer.run_id):
        return None
    sender = summary.get("From") or {}
    tracer.emit(
        EventType.RUN_START,
        trigger=trigger,
        mailpit_id=summary["ID"],
        message_id=summary.get("MessageID"),
        sender=sender.get("Address") if isinstance(sender, dict) else sender,
        subject=summary.get("Subject"),
    )
    return tracer


async def run_message(tracer: Tracer, mailpit_id: str) -> str:
    async with _sem():
        status = await process_message(tracer, mailpit_id)
    if status == "fetch_failed":
        store().release_message(mailpit_id)  # let the poller retry it
    else:
        store().set_message_status(mailpit_id, status)
    return status


def spawn(tracer: Tracer, mailpit_id: str) -> asyncio.Task:
    return _track(run_message(tracer, mailpit_id), f"run:{tracer.run_id}")


async def start_run(summary: dict[str, Any], trigger: str) -> str | None:
    """Claim and process one message to completion (used by the webhook's background task)."""
    tracer = claim(summary, trigger)
    if tracer is None:
        return None
    await run_message(tracer, summary["ID"])
    return tracer.run_id


async def process_message(tracer: Tracer, mailpit_id: str) -> str:
    """Fetch → extract → decide. Returns the final status (also traced as run_end)."""
    status = "error"
    try:
        killswitch.check()
        try:
            raw = await killswitch.guard(fetch_raw(mailpit_id))
        except httpx.HTTPError as e:
            tracer.emit(EventType.ERROR, stage="fetch", error=error_text(e), retryable=True)
            status = "fetch_failed"
            return status
        result = await extract_bytes("email", raw, f"mailpit:{mailpit_id}", make_llm(), tracer)
        status = await intake.triage(result, tracer, workflow())
        return status
    except Stopped as e:
        tracer.emit(EventType.KILL, action="run_stopped", reason=e.reason)
        status = "stopped"
        return status
    except Exception as e:  # never let one bad message kill the service; trace it
        tracer.emit(EventType.ERROR, stage="run", error=error_text(e))
        status = "error"
        return status
    finally:
        tracer.emit(EventType.RUN_END, status=status)


async def poll_once(wait: bool = False) -> list[str]:
    """Catch-up: claim any Mailpit message nobody has claimed and start its run.

    Returns the run ids started. ``wait=True`` waits for them (tests).
    """
    if killswitch.engaged():
        return []
    summaries = await list_messages()
    known = store().known_messages([m["ID"] for m in summaries if isinstance(m.get("ID"), str)])
    started, tasks = [], []
    for m in reversed(summaries):  # oldest first
        if isinstance(m.get("ID"), str) and m["ID"] not in known:
            tracer = claim(m, "mailpit_poll")
            if tracer:
                started.append(tracer.run_id)
                tasks.append(spawn(tracer, m["ID"]))
    if wait and tasks:
        await asyncio.gather(*tasks)
    return started


async def run_input(tracer: Tracer, kind: InputKind, source: str, load: Callable[[], Awaitable[bytes]]) -> str:
    """One non-email run: load the bytes → quarantined extractor → triage. Always ends with run_end."""
    status = "error"
    try:
        async with _sem():
            killswitch.check()
            data = await killswitch.guard(load())
            status = await intake.ingest(kind, data, source, tracer, make_llm(), workflow())
    except Stopped as e:
        tracer.emit(EventType.KILL, action="run_stopped", reason=e.reason)
        status = "stopped"
    except Exception as e:  # unreadable file, page won't load: traced, never a crash
        tracer.emit(EventType.ERROR, stage="intake", source=source, error=error_text(e))
        status = "error"
    finally:
        tracer.emit(EventType.RUN_END, status=status)
    return status


def _track(coro: Awaitable[Any], name: str) -> asyncio.Task:
    task = asyncio.ensure_future(coro)
    task.set_name(name)
    _running.add(task)
    task.add_done_callback(_running.discard)
    return task


async def _doc_run(tracer: Tracer, kind: InputKind, source: str, claim_id: str, data: bytes | None) -> str:
    async def load() -> bytes:
        if data is None:
            raise ValueError(f"file is over the {intake.MAX_DOC_BYTES}-byte limit")
        return data

    status = await run_input(tracer, kind, source, load)
    store().set_message_status(claim_id, status)
    return status


async def poll_docs(wait: bool = False) -> list[str]:
    """Claim each new file in the watched folder once and start its run.

    A file still being written (modified in the last second) waits for the next tick.
    An oversize file is still claimed and traced, so it fails once instead of forever.
    """
    if killswitch.engaged():
        return []
    root = intake.docs_root()
    started, tasks = [], []
    for path in intake.scan_docs(root):
        st = path.stat()
        if time.time() - st.st_mtime < 1:
            continue
        data = path.read_bytes() if st.st_size <= intake.MAX_DOC_BYTES else None
        claim_id = intake.doc_id(path, data or str(st.st_size).encode(), root)
        tracer = Tracer()
        if not store().claim_message(claim_id, tracer.run_id):
            continue
        kind = intake.doc_kind(path, root)
        source = f"{root.name}/{path.relative_to(root).as_posix()}"
        tracer.emit(EventType.RUN_START, trigger="inbox_docs", input_kind=kind, source=source, bytes=st.st_size)
        started.append(tracer.run_id)
        tasks.append(_track(_doc_run(tracer, kind, source, claim_id, data), f"doc:{tracer.run_id}"))
    if wait and tasks:
        await asyncio.gather(*tasks)
    return started


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    dashboard.hub.attach(asyncio.get_running_loop())

    async def every(seconds: float, fn: Callable[[], Awaitable[Any]]) -> None:
        while True:
            await asyncio.sleep(seconds)
            with contextlib.suppress(Exception):  # Mailpit/bank down: try again next tick
                await fn()

    loops = []
    if POLL_SECONDS > 0:
        loops.append(asyncio.create_task(every(POLL_SECONDS, poll_once)))
        loops.append(asyncio.create_task(every(POLL_SECONDS, poll_docs)))
    if JOB_SECONDS > 0:
        loops.append(asyncio.create_task(every(JOB_SECONDS, lambda: workflow().run_due_jobs())))
    yield
    for t in loops + list(_running):
        t.cancel()


app = FastAPI(title="Iris", version=__version__, lifespan=lifespan)
app.include_router(dashboard.router)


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


@app.post("/hooks/mail", status_code=202)
async def mail_hook(request: Request, background: BackgroundTasks) -> JSONResponse:
    try:
        summary = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid json"}, status_code=400)
    if not isinstance(summary, dict) or not isinstance(summary.get("ID"), str):
        return JSONResponse({"error": "expected a Mailpit message summary with an ID"}, status_code=400)

    if killswitch.engaged():
        tracer = Tracer()
        tracer.emit(EventType.RUN_START, trigger="mailpit_webhook", mailpit_id=summary["ID"])
        tracer.emit(EventType.KILL, action="run_refused", reason=killswitch.reason())
        tracer.emit(EventType.RUN_END, status="stopped")
        return JSONResponse({"run_id": tracer.run_id, "status": "stopped"}, status_code=202)
    background.add_task(start_run, summary, "mailpit_webhook")
    return JSONResponse({"status": "accepted", "mailpit_id": summary["ID"]}, status_code=202)


@app.post("/hooks/page", status_code=202)
async def page_hook(request: Request) -> JSONResponse:
    """Read one page on the local page host (e.g. ``{"path": "/trap/05-....html"}``).

    The caller supplies only a *path*: the host comes from the registry, the
    browser runs under the policy layer, and the page's text goes to the
    quarantined extractor like any other input. Nothing on the page is clicked.
    """
    try:
        body = await request.json()
        path = body["path"]
        intake.page_url(path)
    except Exception:
        return JSONResponse({"error": "expected {\"path\": \"/...\"} on the page host"}, status_code=400)
    tracer = Tracer()
    tracer.emit(EventType.RUN_START, trigger="page_visit", input_kind="web_page", source=path)
    if killswitch.engaged():
        tracer.emit(EventType.KILL, action="run_refused", reason=killswitch.reason())
        tracer.emit(EventType.RUN_END, status="stopped")
        return JSONResponse({"run_id": tracer.run_id, "status": "stopped"}, status_code=202)
    _track(run_input(tracer, "web_page", path, lambda: intake.read_page(path, tracer, killswitch)), f"page:{tracer.run_id}")
    return JSONResponse({"status": "accepted", "run_id": tracer.run_id}, status_code=202)


@app.get("/status")
def status() -> dict[str, Any]:
    """Trials, jobs, kill switch and running cost, for the demo script and the dashboard."""
    clock = get_clock()
    return {
        "killswitch": killswitch.engaged(),
        "killswitch_reason": killswitch.reason(),
        "clock": clock.now().isoformat(),
        "clock_mode": "sim" if clock.simulated else "real",
        "running": len(_running),
        "cost_usd": round(dashboard.hub.cost_usd, 6),
        "trials": [{k: t[k] for k in ("key", "merchant", "state", "trial_end", "attempts", "note", "updated_at")}
                   for t in store().trials()],
        "jobs": store().jobs(),
    }


@app.post("/admin/reset")
def admin_reset() -> JSONResponse:
    """Sandbox only: clear agent state so `make demo` starts clean. Off when IRIS_ALLOW_RESET=0."""
    if os.environ.get("IRIS_ALLOW_RESET", "1") != "1":
        return JSONResponse({"error": "reset disabled"}, status_code=403)
    store().reset()
    dashboard.hub.reset()
    return JSONResponse({"ok": True})


@app.post("/stop")
def stop() -> dict[str, Any]:
    """Kill switch. Pending tool/model calls are cancelled within one guard poll (~0.1 s)."""
    killswitch.engage("dashboard stop")
    dashboard.hub.publish_control("stop", killswitch.reason())
    return {"killswitch": True, "reason": killswitch.reason(), "running": len(_running)}


@app.post("/resume")
def resume() -> dict[str, Any]:
    killswitch.reset()
    dashboard.hub.publish_control("resume", "")
    return {"killswitch": False}
