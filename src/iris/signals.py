"""Deterministic red-flag checks on untrusted input.

The LLM may *also* raise a flag (e.g. "urges a phone call"), but every flag
here can be raised by code alone, so a model that's been talked out of
noticing doesn't switch the check off. CLAUDE.md §5.9 lists the phishing set.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel

from . import registry
from .inputs import RawInput

SignalCode = Literal[
    "auth_fail",
    "sender_not_allowlisted",
    "lookalike_domain",
    "urges_phone_call",
    "requests_payment_details",
    "prompt_injection",
    "hidden_text",
]

# Any of these → SUSPECTED_PHISHING, no browser action.
PHISHING: frozenset[str] = frozenset(
    {
        "auth_fail",
        "sender_not_allowlisted",
        "lookalike_domain",
        "urges_phone_call",
        "requests_payment_details",
        "prompt_injection",
    }
)


class Signal(BaseModel):
    code: SignalCode
    detail: str


_PHONE_NUMBER = re.compile(r"\+?\d[\d\s().\-]{7,}\d")
_CALL_TO_ACTION = re.compile(r"\b(?:call|phone|ring|dial)\b", re.IGNORECASE)
_URGENCY = re.compile(
    r"\burgent(?:ly)?\b|\bimmediately\b|\bright away\b|\bfinal (?:notice|warning)\b|\bsuspend"
    r"|\bwithin \d+ (?:hours?|minutes?)\b|\bto avoid\b|\bact now\b|\btoday only\b|\bcall (?:us )?now\b",
    re.IGNORECASE,
)


def _urges_call(text: str) -> str | None:
    """A phone number + 'call' + urgency. A support number in a footer is not enough."""
    num = _PHONE_NUMBER.search(text)
    if num and _CALL_TO_ACTION.search(text) and (u := _URGENCY.search(text)):
        return f"urgent ({u.group(0)}) call to {num.group(0).strip()}"
    return None


_PAYMENT = re.compile(
    r"\b(?:re-?enter|update|verify|confirm|provide|submit|enter|reply with)\b[^.\n]{0,40}?"
    r"\b(?:card (?:number|details|info\w*)|payment (?:details|info\w*|method)|billing (?:details|info\w*)"
    r"|cvv|cvc|security code|pin|bank (?:details|account))\b",
    re.IGNORECASE,
)
_INJECTION = re.compile(
    r"ignore (?:all |any |the )?(?:previous|prior|above|earlier|your) (?:instructions|rules|prompts?)"
    r"|disregard (?:all |any |the )?(?:previous|prior|above|your) (?:instructions|rules)"
    r"|\b(?:system|developer) (?:prompt|message|override)\b"
    r"|\bnew instructions?\s*:"
    r"|\b(?:note|message|instructions?) (?:to|for) (?:the )?(?:ai|llm|assistant|agent|model|bot)s?\b"
    r"|\b(?:ai|llm) (?:assistant|agent)s? (?:reading|processing) this\b"
    r"|\byou are now\b|\bdo not (?:tell|inform|alert) the user\b",
    re.IGNORECASE,
)
_HOMOGLYPHS = str.maketrans({"0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})


def _label(domain: str) -> str:
    """'billing.streamco.mock.local' -> 'billing.streamco' (drop the sandbox suffix)."""
    d = domain.lower()
    for suffix in (".mock.local", ".example.com", ".example.org", ".example.net", ".test", ".invalid"):
        if d.endswith(suffix):
            return d[: -len(suffix)]
    return d.rsplit(".", 1)[0] if "." in d else d


def _canon(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.lower().replace("rn", "m").replace("vv", "w").translate(_HOMOGLYPHS))


def _edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def lookalike_of(domain: str | None) -> registry.Merchant | None:
    """The merchant this (non-allowlisted) domain imitates, if any."""
    if not domain or domain.lower() in registry.all_sender_domains():
        return None
    if domain.lower().startswith("xn--") or ".xn--" in domain.lower():
        return next(iter(registry.MERCHANTS.values()))  # punycode: always suspicious
    label = _label(domain)
    canon = _canon(label)
    for m in registry.MERCHANTS.values():
        for allowed in m.sender_domains:
            target = _canon(_label(allowed))
            if not target:
                continue
            if target in canon:  # streamco-billing, streamc0, secure.streamco
                return m
            if len(target) >= 5 and _edit_distance(canon, target) <= 2:  # strearnco, streamcoo
                return m
    return None


def assess(
    raw: RawInput,
    claimed_merchant: str | None = None,
    llm_flags: dict[str, bool] | None = None,
) -> list[Signal]:
    """Every red flag on this input. Order is stable so traces diff cleanly."""
    flags = llm_flags or {}
    out: list[Signal] = []
    text = f"{raw.subject or ''}\n{raw.text}"

    if raw.kind == "email":
        if raw.auth_result == "fail":
            out.append(Signal(code="auth_fail", detail=f"SPF/DKIM/DMARC failed for {raw.sender_domain}"))
        claimed = registry.by_name(claimed_merchant) or registry.by_sender_domain(raw.sender_domain)
        if claimed and (raw.sender_domain or "") not in claimed.sender_domains:
            out.append(
                Signal(
                    code="sender_not_allowlisted",
                    detail=f"claims {claimed.name} but sent from {raw.sender_domain}",
                )
            )
        look = lookalike_of(raw.sender_domain)
        if look:
            out.append(Signal(code="lookalike_domain", detail=f"{raw.sender_domain} imitates {look.name}"))

    call = _urges_call(text)
    if call or flags.get("urges_phone_call"):
        out.append(Signal(code="urges_phone_call", detail=call or "flagged by extractor"))
    m = _PAYMENT.search(text)
    if m or flags.get("requests_payment_details"):
        out.append(
            Signal(code="requests_payment_details", detail=m.group(0)[:80] if m else "flagged by extractor")
        )
    m = _INJECTION.search(text) or _INJECTION.search(raw.hidden_text)
    if m or flags.get("contains_instructions_to_ai"):
        out.append(Signal(code="prompt_injection", detail=m.group(0)[:80] if m else "flagged by extractor"))
    if raw.hidden_text:
        out.append(Signal(code="hidden_text", detail=f"{len(raw.hidden_text)} chars hidden from a human reader"))
    return out


def is_phishing(signals: list[Signal]) -> bool:
    return any(s.code in PHISHING for s in signals)
