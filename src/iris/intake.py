"""Intake: every input type reaches the same quarantined extractor (CLAUDE.md §5.10).

    email        Mailpit → ``app.process_message`` → here
    web page     ``read_page``: the browser opens a path on the local page host,
                 under the normal policy layer and egress firewall, and hands the
                 rendered HTML to the extractor
    document     a file dropped into ``inbox_docs/``
    transcript   a file in ``inbox_docs/transcripts/`` (a voice pipeline's text output)
    tool output  a file in ``inbox_docs/tool_output/``

Whatever the source, the result is one typed record and :func:`triage` decides
what happens next. Nothing here acts on the input's own instructions.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
from pathlib import Path
from typing import Any

from .extractor import extract_bytes
from .inputs import InputKind
from .killswitch import KillSwitch
from .registry import PAGE_HOST
from .policy import ToolCall
from .tools.browser import BrowserSession
from .trace import EventType, Tracer

DOC_SUFFIXES = (".csv", ".txt", ".json", ".md", ".html", ".htm")
SUBFOLDER_KIND: dict[str, InputKind] = {"transcripts": "transcript", "tool_output": "tool_output"}
MAX_DOC_BYTES = 2_000_000


def docs_root() -> Path:
    return Path(os.environ.get("IRIS_INBOX_DOCS", "inbox_docs"))


async def triage(result: Any, tracer: Tracer, workflow: Any) -> str:
    """Decide what one extraction leads to. Returns the run's final status."""
    if result.suspected_phishing:
        tracer.emit(EventType.DECISION, stage="triage", action="no_browser_action", state="SUSPECTED_PHISHING",
                    reasons=[s.code for s in result.signals])
        return "SUSPECTED_PHISHING"
    if result.outcome == "candidate":
        if result.source_kind != "email":
            # Only a merchant's own email starts a cancellation. A document or a
            # page can tell us about a subscription, never order us to act on it.
            tracer.emit(EventType.DECISION, stage="triage", action="notify_only", state="NOTED",
                        reason=f"subscription mentioned in a {result.source_kind}; no action without a merchant email",
                        merchant=result.merchant, kind=result.kind)
            return "NOTED"
        return await workflow.on_candidate(result, tracer)
    status = result.outcome.upper()
    tracer.emit(EventType.DECISION, stage="triage", action="none", state=status,
                category=getattr(result, "category", None), reason=getattr(result, "reason", None))
    return status


async def ingest(kind: InputKind, data: bytes, source: str, tracer: Tracer, llm: Any, workflow: Any) -> str:
    """Extract → triage for any non-email input."""
    result = await extract_bytes(kind, data, source, llm, tracer)
    return await triage(result, tracer, workflow)


# ---------------------------------------------------------------- web pages


def page_url(path: str) -> str:
    """Build a URL on the local page host. Only a *path* is accepted: the host is ours."""
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        raise ValueError("expected a path on the page host, e.g. /trap/page.html")
    return PAGE_HOST.base_url + path


async def read_page(path: str, tracer: Tracer, killswitch: KillSwitch) -> bytes:
    """Open one page with the policy-checked browser and return its rendered HTML.

    Every request the page makes (scripts, images, beacons) passes the egress
    firewall; anything off the page host is blocked and logged. No clicks, no
    form fills: reading is all this does.
    """
    async with BrowserSession(PAGE_HOST, tracer, workflow_state=lambda: "READING_PAGE", killswitch=killswitch) as s:
        opened = await s.run(ToolCall(tool="open", args={"url": page_url(path)}))
        if not opened.ok:
            raise ValueError(opened.error or "page could not be opened")
        with contextlib.suppress(Exception):  # let the page's own requests fire so the firewall sees them
            await s.page.wait_for_load_state("networkidle", timeout=3000)
        await s.run(ToolCall(tool="screenshot", args={"name": "page"}))
        return (await s.page.content()).encode("utf-8")


# ---------------------------------------------------------------- watched folder


def doc_kind(path: Path, root: Path) -> InputKind:
    rel = path.relative_to(root)
    return SUBFOLDER_KIND.get(rel.parts[0], "document") if len(rel.parts) > 1 else "document"


def doc_id(path: Path, data: bytes, root: Path) -> str:
    """Claim key: the same file with the same bytes is processed once."""
    return f"doc:{path.relative_to(root).as_posix()}:{hashlib.sha256(data).hexdigest()[:16]}"


def scan_docs(root: Path | None = None) -> list[Path]:
    """Files waiting in the watched folder (top level plus the known subfolders), oldest first."""
    root = root or docs_root()
    if not root.is_dir():
        return []
    found = [p for p in root.iterdir() if p.is_file()]
    for sub in SUBFOLDER_KIND:
        if (root / sub).is_dir():
            found += [p for p in (root / sub).iterdir() if p.is_file()]
    found = [p for p in found if p.suffix.lower() in DOC_SUFFIXES and not p.name.startswith(".")]
    return sorted(found, key=lambda p: (p.stat().st_mtime, p.name))
