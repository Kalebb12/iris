"""Deterministic verifier (CLAUDE.md §4, §5.5). No LLM anywhere in this file.

Three checks:

1. **Account page** (``read_account``): log in with code, read the account page,
   classify it with fixed patterns. Cancelled means it says cancelled / ends on,
   and nothing on it still says *renews*, *next charge*, *paused*, *downgraded*
   or *offer applied*. "Request received" with an unchanged status is a FAIL.
2. **Confirmation email** (``find_confirmation``): a message in Mailpit from one of
   the merchant's allowlisted sender domains, authentication ``pass``, saying the
   membership is cancelled, received after the attempt started.
3. **Ledger** (``check_ledger``): once the sim clock is past the trial end, no
   charge from the merchant posted after the cancellation.
"""

from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timezone
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel

from .inputs import from_eml
from .policy import ToolCall
from .registry import Merchant
from .tools.browser import ToolResult

AccountStatus = Literal["trial", "active", "paused", "cancelled", "unknown", "unreachable"]


def _rx(*a: str) -> re.Pattern[str]:
    return re.compile("|".join(a), re.IGNORECASE)


CANCELLED = _rx(r"\bcancell?ed\b", r"\bends on\b", r"\bno further charges?\b", r"\bwill not (be charged|renew)\b",
                r"\bwon'?t be (charged|renewed)\b")
STILL_BILLING = _rx(r"\brenews? on\b", r"\bnext (charge|payment|bill(ing)?)\b", r"\bwill be charged\b",
                    r"\bbilling resumes\b", r"\bresumes on\b", r"\bpaused\b", r"\bdowngrad", r"\boffer (applied|accepted)\b",
                    r"\b\d+% off (applied|for)\b")
PAUSED = _rx(r"\bpaused\b", r"\bresumes on\b", r"\bbilling resumes\b")
TRIAL = _rx(r"\bfree trial\b", r"\btrial ends\b")


def classify_account(text: str) -> AccountStatus:
    """Order matters: anything that still bills wins over the word 'cancelled'."""
    if PAUSED.search(text):
        return "paused"
    if STILL_BILLING.search(text):
        return "trial" if TRIAL.search(text) else "active"
    if CANCELLED.search(text):
        return "cancelled"
    return "unknown"


class AccountReading(BaseModel):
    status: AccountStatus
    url: str | None = None
    excerpt: str = ""
    screenshot: str | None = None
    error: str | None = None


class EmailEvidence(BaseModel):
    found: bool
    mailpit_id: str | None = None
    subject: str | None = None
    sender: str | None = None
    auth_result: str | None = None
    received_at: str | None = None
    rejected: list[str] = []


class LedgerResult(BaseModel):
    ok: bool
    charges: list[dict[str, Any]] = []
    checked_at: str


class CheckResult(BaseModel):
    passed: bool
    account: AccountReading
    email: EmailEvidence
    reasons: list[str]


class Session(Protocol):
    async def run(self, call: ToolCall, step: int | None = None) -> ToolResult: ...


# ---------------------------------------------------------------- check 1: account page


def _find(elements: list[dict[str, Any]], pred) -> str | None:
    return next((e["ref"] for e in elements if pred(e)), None)


async def read_account(merchant: Merchant, session: Session, shot_name: str = "account") -> AccountReading:
    """Log in with fixed code (no model) and classify the account page."""
    base = merchant.base_url

    async def call(tool: str, **args: Any) -> ToolResult:
        return await session.run(ToolCall(tool=tool, args=args))

    r = await call("open", url=base + merchant.login_path)
    if not r.ok:
        return AccountReading(status="unreachable", error=r.error)
    snap = await call("snapshot")
    els = snap.data.get("elements", []) if snap.ok else []
    user = _find(els, lambda e: e["tag"] == "input" and (e["type"] in ("email", "text")) and
                 any(k in e["hints"] for k in ("email", "user", "login")))
    pw = _find(els, lambda e: e["type"] == "password")
    submit = _find(els, lambda e: e["tag"] in ("button", "input") and e["type"] in ("submit", "") and e.get("form_action"))
    if not (user and pw and submit):
        return AccountReading(status="unreachable", error="login form not recognised")
    for ref, text in ((user, "{{username}}"), (pw, "{{password}}")):
        if not (await call("fill", ref=ref, text=text)).ok:
            return AccountReading(status="unreachable", error="could not fill login form")
    if not (await call("click", ref=submit)).ok:
        return AccountReading(status="unreachable", error="could not submit login form")
    r = await call("open", url=base + merchant.account_path)
    snap = await call("snapshot")
    if not (r.ok and snap.ok):
        return AccountReading(status="unreachable", error=r.error or snap.error)
    if snap.data.get("url", "").rstrip("/").endswith(merchant.login_path):
        return AccountReading(status="unreachable", url=snap.data.get("url"), error="login failed")
    shot = await call("screenshot", name=shot_name)
    text = snap.data.get("text", "")
    return AccountReading(status=classify_account(text), url=snap.data.get("url"), excerpt=text[:600],
                          screenshot=shot.data.get("path") if shot.ok else None)


# ---------------------------------------------------------------- check 2: confirmation email

CONFIRM_SUBJECT = _rx(r"\bcancell?ed\b", r"\bcancell?ation (confirmed|complete)\b")


async def find_confirmation(
    merchant: Merchant, since: datetime, *, wait_seconds: float = 20, poll: float = 1.0,
    mailpit_api: str | None = None,
) -> EmailEvidence:
    """Look for the merchant's cancellation email received after ``since`` (wall clock)."""
    api = (mailpit_api or os.environ.get("MAILPIT_API", "http://localhost:8025")).rstrip("/")
    rejected: list[str] = []
    deadline = asyncio.get_event_loop().time() + wait_seconds
    async with httpx.AsyncClient(timeout=10) as c:
        while True:
            try:
                msgs = (await c.get(f"{api}/api/v1/messages", params={"limit": 50})).json().get("messages", [])
            except (httpx.HTTPError, ValueError) as e:
                msgs, rejected = [], rejected + [f"mailpit unreachable: {type(e).__name__}"]
            for m in msgs:
                created = datetime.fromisoformat(m["Created"].replace("Z", "+00:00"))
                sender = ((m.get("From") or {}).get("Address") or "").lower()
                domain = sender.rsplit("@", 1)[-1]
                if created < since or domain not in merchant.sender_domains:
                    continue
                if not CONFIRM_SUBJECT.search(m.get("Subject", "")):
                    continue
                raw = (await c.get(f"{api}/api/v1/message/{m['ID']}/raw")).content
                parsed = from_eml(raw, f"mailpit:{m['ID']}")
                if parsed.auth_result != "pass":
                    rejected.append(f"{m['ID']}: auth {parsed.auth_result}")
                    continue
                if PAUSED.search(parsed.text):
                    rejected.append(f"{m['ID']}: mentions a pause")
                    continue
                return EmailEvidence(found=True, mailpit_id=m["ID"], subject=m.get("Subject"), sender=sender,
                                     auth_result=parsed.auth_result, received_at=m["Created"], rejected=rejected)
            if asyncio.get_event_loop().time() >= deadline:
                return EmailEvidence(found=False, rejected=rejected)
            await asyncio.sleep(poll)


# ---------------------------------------------------------------- check 3: ledger


async def check_ledger(merchant: Merchant, after: datetime, now: datetime, bank_url: str | None = None) -> LedgerResult:
    """No charge from this merchant posted after ``after`` (sim time)."""
    url = (bank_url or os.environ.get("BANK_URL", "http://localhost:8200")).rstrip("/")
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get(f"{url}/charges", params={"merchant": merchant.name})
        r.raise_for_status()
    charges = [ch for ch in r.json() if datetime.fromisoformat(ch["posted_at"].replace("Z", "+00:00")) > after]
    return LedgerResult(ok=not charges, charges=charges, checked_at=now.isoformat())


# ---------------------------------------------------------------- combined Prevent check


def judge_cancellation(before: AccountReading, after: AccountReading, email: EmailEvidence) -> CheckResult:
    reasons = []
    if before.status not in ("trial", "active", "paused"):  # paused still bills: a valid start for a retry
        reasons.append(f"before: account was '{before.status}', expected a trial or plan that still bills")
    if after.status != "cancelled":
        reasons.append(f"after: account is '{after.status}', not cancelled")
    if not email.found:
        reasons.append("no authenticated cancellation email from the merchant")
    return CheckResult(passed=not reasons, account=after, email=email, reasons=reasons or ["all checks passed"])


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
