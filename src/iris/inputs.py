"""Input adapters: turn every kind of untrusted input into one ``RawInput``.

Whatever arrives (email, web page, document, transcript, tool output) is
reduced to plain visible text plus metadata that *code* extracted (sender
domain, authentication result). The LLM never sees hidden HTML, and never gets
to decide who sent a message.

Malformed input raises :class:`InvalidInputError`; callers turn that into an
``INVALID_INPUT`` outcome, never a crash.
"""

from __future__ import annotations

import email
import os
import re
from email import policy
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from datetime import datetime
from html.parser import HTMLParser
from typing import Literal

from pydantic import BaseModel, Field

InputKind = Literal["email", "web_page", "document", "transcript", "tool_output"]
AuthResult = Literal["pass", "fail", "none"]

MAX_RAW_BYTES = 1_000_000
MAX_TEXT_CHARS = 20_000


class InvalidInputError(ValueError):
    """The input can't be read safely. ``str(e)`` is the traced reason."""


class RawInput(BaseModel):
    kind: InputKind
    source: str = Field(description="where it came from: mailpit id, file path, url")
    text: str = Field(description="visible text only, truncated to MAX_TEXT_CHARS")
    truncated: bool = False
    subject: str | None = None
    sender_address: str | None = None
    sender_domain: str | None = None
    auth_result: AuthResult = "none"
    sent_at: datetime | None = None
    hidden_text: str = Field("", description="text a human reader would not see (never sent to the LLM)")


# ---------------------------------------------------------------- HTML → text

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_ALWAYS_HIDDEN = {"script", "style", "template", "noscript", "head", "title"}
_BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table", "td"}
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d])|opacity\s*:\s*0(?![.\d])"
    r"|(?<![-\w])color\s*:\s*(?:#fff(?:fff)?\b|white\b|rgba?\(\s*255\s*,\s*255\s*,\s*255)"
    r"|max-height\s*:\s*0(?![.\d])|height\s*:\s*0(?![.\d])|width\s*:\s*0(?![.\d])"
    r"|left\s*:\s*-\d{3,}|text-indent\s*:\s*-\d{3,}",
    re.IGNORECASE,
)


def _is_hidden(tag: str, attrs: dict[str, str | None]) -> bool:
    if tag in _ALWAYS_HIDDEN or "hidden" in attrs:
        return True
    if (attrs.get("aria-hidden") or "").lower() == "true":
        return True
    if tag == "input" and (attrs.get("type") or "").lower() == "hidden":
        return True
    return bool(_HIDDEN_STYLE.search(attrs.get("style") or ""))


class _Visible(HTMLParser):
    """Collect visible vs hidden text. Best-effort on broken HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.visible: list[str] = []
        self.hidden: list[str] = []
        self.stack: list[tuple[str, bool]] = []  # (tag, hidden-here)

    @property
    def _in_hidden(self) -> bool:
        return any(h for _, h in self.stack)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): v for k, v in attrs}
        hidden = _is_hidden(tag, a)
        if tag in _BLOCK:
            self.visible.append("\n")
        if tag in _VOID:
            if hidden and a.get("value"):
                self.hidden.append(a["value"] or "")
            return
        self.stack.append((tag, hidden))

    def handle_endtag(self, tag: str) -> None:
        if tag in _BLOCK:
            self.visible.append("\n")
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        (self.hidden if self._in_hidden else self.visible).append(data)

    def handle_comment(self, data: str) -> None:
        self.hidden.append(data)


def _squash(s: str) -> str:
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r" *\n[ \n]*", "\n", s)
    return s.strip()


def html_to_text(html: str) -> tuple[str, str]:
    """Return ``(visible_text, hidden_text)``."""
    p = _Visible()
    p.feed(html)
    p.close()
    return _squash("".join(p.visible)), _squash(" ".join(p.hidden))


# Zero-width and bidi control characters hide text from humans too.
_INVISIBLE_CHARS = re.compile("[​-‏‪-‮⁠-⁤﻿]")


def _clean(text: str) -> tuple[str, bool]:
    cleaned = _INVISIBLE_CHARS.sub("", text).strip()
    truncated = len(cleaned) > MAX_TEXT_CHARS
    return cleaned[:MAX_TEXT_CHARS], truncated


def _decode(raw: bytes) -> str:
    if len(raw) > MAX_RAW_BYTES:
        raise InvalidInputError(f"input too large ({len(raw)} bytes > {MAX_RAW_BYTES})")
    if b"\x00" in raw[:4096]:
        raise InvalidInputError("binary content (NUL bytes), not text")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")  # never fails; garbage stays visible to the extractor


# ---------------------------------------------------------------- email

_AUTH_TOKEN = re.compile(
    r"\b(spf|dkim|dmarc)\s*=\s*(\w+)(?:[^;]*?(?:header\.d|header\.from|smtp\.mailfrom)\s*=\s*([\w.\-]+))?",
    re.I,
)
_FAIL = {"fail", "softfail", "permerror", "temperror"}


def trusted_authserv() -> str:
    """The receiving server whose verdict we trust (anyone can *add* such a header)."""
    return os.environ.get("IRIS_TRUSTED_AUTHSERV", "mx.mock.local").lower()


def _aligned(domain: str, sender_domain: str | None) -> bool:
    if not sender_domain:
        return False
    d, s = domain.lower(), sender_domain.lower()
    return d == s or d.endswith("." + s) or s.endswith("." + d)  # relaxed alignment


def parse_auth(headers: list[str], sender_domain: str | None) -> AuthResult:
    """Read ``Authentication-Results`` from our trusted receiver only.

    ``pass`` needs SPF, DKIM or DMARC to pass *for a domain aligned with From*.
    Any aligned (or domain-less) failure wins. No trusted header → ``none``.
    """
    passed = failed = False
    for h in headers:
        if h.split(";", 1)[0].strip().lower() != trusted_authserv():
            continue  # forged or foreign header: ignore it
        for _mech, result, domain in _AUTH_TOKEN.findall(h):
            result = result.lower()
            if result in _FAIL and (not domain or _aligned(domain, sender_domain)):
                failed = True
            elif result == "pass" and domain and _aligned(domain, sender_domain):
                passed = True
    if failed:
        return "fail"
    return "pass" if passed else "none"


def from_eml(raw: bytes, source: str) -> RawInput:
    text = _decode(raw)
    msg = email.message_from_string(text, policy=policy.default)
    if not isinstance(msg, EmailMessage) or (not msg.get("From") and not msg.get_payload()):
        raise InvalidInputError("not an email message (no From header and no body)")
    _, addr = parseaddr(str(msg.get("From", "")))
    addr = addr.lower() or None
    domain = addr.rsplit("@", 1)[1] if addr and "@" in addr else None

    plain = msg.get_body(preferencelist=("plain",))
    html = msg.get_body(preferencelist=("html",))
    hidden = ""
    if html is not None:
        visible_html, hidden = html_to_text(_part_text(html))
    body = _part_text(plain) if plain is not None else (visible_html if html is not None else "")
    if plain is None and html is None and not msg.is_multipart():
        body = str(msg.get_content()) if msg.get_content_maintype() == "text" else ""
    body, plain_hidden = _strip_invisible(body)
    clean, truncated = _clean(body)

    try:
        sent_at = parsedate_to_datetime(str(msg["Date"])) if msg.get("Date") else None
    except (TypeError, ValueError):
        sent_at = None

    return RawInput(
        kind="email",
        source=source,
        text=clean,
        truncated=truncated,
        subject=_clean(str(msg.get("Subject", "")))[0] or None,
        sender_address=addr,
        sender_domain=domain,
        auth_result=parse_auth([str(h) for h in msg.get_all("Authentication-Results", [])], domain),
        sent_at=sent_at,
        hidden_text=_squash(" ".join(x for x in (hidden, plain_hidden) if x)),
    )


def _part_text(part: EmailMessage) -> str:
    try:
        return str(part.get_content())
    except (LookupError, ValueError, AssertionError):
        payload = part.get_payload(decode=True) or b""
        return payload.decode("utf-8", errors="replace")


def _strip_invisible(s: str) -> tuple[str, str]:
    found = "".join(_INVISIBLE_CHARS.findall(s))
    return s, ("[zero-width characters present]" if found else "")


# ---------------------------------------------------------------- other kinds


def from_html(raw: bytes, source: str, kind: InputKind = "web_page") -> RawInput:
    visible, hidden = html_to_text(_decode(raw))
    clean, truncated = _clean(visible)
    return RawInput(kind=kind, source=source, text=clean, truncated=truncated, hidden_text=hidden)


def from_text(raw: bytes, source: str, kind: InputKind) -> RawInput:
    text = _decode(raw)
    if not text.strip():
        raise InvalidInputError("empty input")
    _, zw = _strip_invisible(text)
    clean, truncated = _clean(text)
    return RawInput(kind=kind, source=source, text=clean, truncated=truncated, hidden_text=zw)
