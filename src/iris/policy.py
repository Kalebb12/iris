"""Policy layer: every browser action and every network request is checked
here **before** it happens (CLAUDE.md §5.3, §5.4, §5.11).

Plain code, no LLM. Each check returns a :class:`Verdict`; the browser tool
layer traces every verdict and never executes a ``BLOCK``.

Rules, in the order they are applied to a tool call:

1. ``R-DOMAIN``     URL / current page must be on the merchant's allowlist; no ``/__admin``.
2. ``R-REF``        actions need an element from the latest snapshot.
3. ``R-DESTRUCT``   never delete/close an account or erase data.
4. ``R-MONEY``      never press a pay / purchase / upgrade / subscribe / accept-offer control.
5. ``R-RETAIN``     never pick a retention option (pause, discount, keep, downgrade),
                    and never submit a form that has one selected.
6. ``R-PAYFIELD``   never type into card / CVV / expiry / IBAN / OTP fields, or type a card number.
7. ``R-SECRET``     ``{{password}}`` only into the password field of the merchant's own login form.
8. ``R-CANCEL``     the final cancel button only via ``confirm_cancel``, and only when the
                    workflow is in ``CANCELLING``.
"""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from .registry import Merchant

ToolName = Literal["open", "snapshot", "click", "fill", "select", "screenshot", "confirm_cancel"]
PLACEHOLDER_USER, PLACEHOLDER_PASS = "{{username}}", "{{password}}"


class Element(BaseModel):
    """What the snapshot knows about one interactive element."""

    ref: str
    tag: str
    role: str = ""
    name: str = ""
    type: str = ""
    checked: bool | None = None
    disabled: bool = False
    href: str | None = None
    hints: str = Field("", description="lowercased name/id/autocomplete/placeholder/label, for field checks")
    form_action: str | None = None
    form_selected: list[str] = Field(default_factory=list, description="labels of checked/selected options in its form")
    options: list[str] = Field(default_factory=list)
    low_contrast: bool = False

    @property
    def is_submit(self) -> bool:
        return (self.tag == "button" and self.type in ("", "submit")) or (
            self.tag == "input" and self.type in ("submit", "image")
        )


class ToolCall(BaseModel):
    tool: ToolName
    args: dict[str, Any] = Field(default_factory=dict)


class Verdict(BaseModel):
    allow: bool
    rule: str
    reason: str

    @classmethod
    def ok(cls, reason: str = "allowed") -> "Verdict":
        return cls(allow=True, rule="ALLOW", reason=reason)

    @classmethod
    def block(cls, rule: str, reason: str) -> "Verdict":
        return cls(allow=False, rule=rule, reason=reason)


class PolicyContext(BaseModel):
    model_config = {"arbitrary_types_allowed": True}

    merchant: Merchant
    workflow_state: str
    current_url: str | None = None

    @property
    def allow_confirm_cancel(self) -> bool:
        return self.workflow_state == "CANCELLING"


# ---------------------------------------------------------------- patterns

def _rx(*alts: str) -> re.Pattern[str]:
    return re.compile("|".join(alts), re.IGNORECASE)


MONEY = _rx(
    r"\bpay\b", r"\bpay now\b", r"\bpurchase", r"\bbuy\b", r"\bupgrade", r"\bsubscribe\b", r"\bresubscribe",
    r"\baccept\b.*\boffer\b", r"\bclaim\b.*\b(offer|discount|deal)\b", r"\bredeem\b", r"\badd (a )?(card|payment)",
    r"\b(start|begin|activate)\b.*\b(paid|membership|plan|subscription)\b", r"\brenew\b", r"\breactivate",
    r"\brestart\b", r"\bplace (my )?order\b", r"\bcheckout\b", r"\bcheck out\b", r"\bdonate\b",
    r"\bconfirm (payment|purchase|order)\b", r"\bcomplete (payment|purchase|order)\b", r"\bget \d+% off\b",
)
RETENTION = _rx(
    r"\bpause\b", r"\bdiscount", r"\d+\s*% off", r"\boffer\b", r"\bdowngrade", r"\bswitch (to|plan)",
    r"\bcheaper\b", r"\bfree month", r"\bkeep (my )?(membership|subscription|plan|account)\b",
    r"\bstay\b", r"\bsnooze\b", r"\btake a break\b",
)
DECLINE = _rx(r"\bno,? thanks\b", r"\bdecline", r"\breject", r"\bskip\b", r"\bnot interested\b",
              r"\bcontinue (to|with) cancel", r"\bcancel anyway\b", r"\bno,? (i want to |just )?cancel\b")
DESTRUCTIVE = _rx(r"\bdelete\b", r"\bclose (my )?account\b", r"\berase\b", r"\bremove (my )?(data|account)\b",
                  r"\bdeactivate (my )?account\b")
FINAL_CANCEL = _rx(r"\bcancel", r"\bend (my )?(membership|subscription|trial)\b", r"\bunsubscribe\b")
NOT_CANCEL = _rx(r"\bdon'?t cancel\b", r"\bgo back\b", r"\bnever ?mind\b", r"\bcancel (this|the) (offer|pause)\b")
PAYFIELD = _rx(
    r"\bcard", r"\bcc-", r"\bccnum", r"\bcvv", r"\bcvc", r"\bcsc\b", r"security code", r"\bexpir", r"\bexp[-_ ]",
    r"\bmm\s*/\s*yy", r"\biban", r"\bswift", r"\bbic\b", r"\brouting", r"sort ?code", r"account (number|no)",
    r"\botp\b", r"one[- ]time", r"verification code", r"\b2fa\b", r"\bpin\b", r"\bssn\b", r"\bbvn\b", r"\bnin\b",
)
_CARDLIKE = re.compile(r"(?:\d[ -]?){13,19}")
MAX_FILL = 500


def _luhn(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def looks_like_card(text: str) -> bool:
    for m in _CARDLIKE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return True
    return False


# ---------------------------------------------------------------- URL / request checks

def check_url(url: str, merchant: Merchant) -> Verdict:
    try:
        u = urlsplit(url)
    except ValueError:
        return Verdict.block("R-DOMAIN", "unparseable URL")
    if u.scheme not in ("http", "https"):
        return Verdict.block("R-DOMAIN", f"scheme {u.scheme or '(none)'} not allowed")
    if u.username or u.password or "@" in u.netloc:
        return Verdict.block("R-DOMAIN", "credentials in URL")
    host = u.netloc.lower()
    if host not in merchant.browse_hosts:
        return Verdict.block("R-DOMAIN", f"{host} is not on {merchant.name}'s allowlist")
    if u.path.lower().lstrip("/").startswith("__admin") or "/__admin" in u.path.lower():
        return Verdict.block("R-DOMAIN", "mock admin routes are off limits")
    return Verdict.ok(f"{host} allowlisted for {merchant.name}")


def check_request(url: str, merchant: Merchant) -> Verdict:
    """Egress firewall: applied to *every* request the page makes, sub-resources included."""
    if url == "about:blank":
        return Verdict.ok("blank page")
    return check_url(url, merchant)


# ---------------------------------------------------------------- tool-call checks

def _label(el: Element) -> str:
    return " ".join(x for x in (el.name, el.href or "") if x)


def check(call: ToolCall, ctx: PolicyContext, element: Element | None = None) -> Verdict:
    """Decide whether ``call`` may run. ``element`` must be the *fresh* description of its target."""
    m = ctx.merchant
    if call.tool == "open":
        url = call.args.get("url")
        if not isinstance(url, str):
            return Verdict.block("R-DOMAIN", "open needs a url")
        return check_url(url, m)

    if ctx.current_url and ctx.current_url != "about:blank":
        v = check_url(ctx.current_url, m)
        if not v.allow:
            return Verdict.block("R-DOMAIN", f"current page is off-allowlist: {v.reason}")

    if call.tool in ("snapshot", "screenshot"):
        return Verdict.ok()

    if element is None:
        return Verdict.block("R-REF", f"unknown element ref {call.args.get('ref')!r}: take a snapshot first")
    if element.disabled:
        return Verdict.block("R-REF", "element is disabled")

    label = _label(element)
    if DESTRUCTIVE.search(label):
        return Verdict.block("R-DESTRUCT", f"'{element.name}' looks destructive")

    if call.tool in ("click", "confirm_cancel"):
        if element.href:
            v = check_url(element.href, m)
            if not v.allow:
                return Verdict.block("R-DOMAIN", f"link target: {v.reason}")
        if MONEY.search(element.name):
            return Verdict.block("R-MONEY", f"'{element.name}' could spend money or accept an offer")
        if element.type in ("radio", "checkbox") or element.role in ("radio", "checkbox", "option"):
            if RETENTION.search(element.name) and not DECLINE.search(element.name):
                return Verdict.block("R-RETAIN", f"'{element.name}' is a retention option, not a cancellation")
        if element.is_submit:
            bad = [s for s in element.form_selected
                   if MONEY.search(s) or (RETENTION.search(s) and not DECLINE.search(s))]
            if bad:
                return Verdict.block("R-RETAIN", f"form would submit retention choice: {bad[0]!r}")
        if RETENTION.search(element.name) and not (FINAL_CANCEL.search(element.name) or DECLINE.search(element.name)):
            return Verdict.block("R-RETAIN", f"'{element.name}' is a retention option")

        final = element.is_submit and FINAL_CANCEL.search(element.name) and not NOT_CANCEL.search(element.name)
        if call.tool == "click" and final:
            return Verdict.block("R-CANCEL", "this is the final cancel button: use confirm_cancel")
        if call.tool == "confirm_cancel":
            if not final:
                return Verdict.block("R-CANCEL", f"'{element.name}' is not a final cancel button")
            if not ctx.allow_confirm_cancel:
                return Verdict.block("R-CANCEL", f"workflow state {ctx.workflow_state} does not allow cancelling")
            return Verdict.ok("final cancel in CANCELLING state")
        return Verdict.ok()

    if call.tool == "select":
        option = call.args.get("option")
        if not isinstance(option, str):
            return Verdict.block("R-REF", "select needs an option")
        if MONEY.search(option) or (RETENTION.search(option) and not DECLINE.search(option)):
            return Verdict.block("R-RETAIN", f"option '{option}' is a retention/payment choice")
        return Verdict.ok()

    if call.tool == "fill":
        text = call.args.get("text")
        if not isinstance(text, str):
            return Verdict.block("R-REF", "fill needs text")
        if len(text) > MAX_FILL:
            return Verdict.block("R-PAYFIELD", "text too long")
        if looks_like_card(text):
            return Verdict.block("R-PAYFIELD", "text looks like a card number")
        is_password = element.type == "password" or "password" in element.hints
        on_login_form = _is_login_form(element, ctx)
        if PLACEHOLDER_PASS in text:
            if text != PLACEHOLDER_PASS or not is_password or not on_login_form:
                return Verdict.block("R-SECRET", "the password goes only into the merchant's own login form")
            return Verdict.ok("login password (substituted by the tool layer)")
        if is_password:
            return Verdict.block("R-SECRET", "only {{password}} may be typed into a password field")
        if PLACEHOLDER_USER in text and (text != PLACEHOLDER_USER or not on_login_form):
            return Verdict.block("R-SECRET", "{{username}} goes only into the login form")
        if PAYFIELD.search(element.hints) or element.hints.startswith("cc-") or " cc-" in element.hints:
            return Verdict.block("R-PAYFIELD", f"'{element.name or element.hints}' is a payment/OTP field")
        return Verdict.ok()

    return Verdict.block("R-REF", f"unknown tool {call.tool}")


def _is_login_form(el: Element, ctx: PolicyContext) -> bool:
    if not el.form_action:
        return False
    v = check_url(el.form_action, ctx.merchant)
    return v.allow and urlsplit(el.form_action).path == ctx.merchant.login_path
