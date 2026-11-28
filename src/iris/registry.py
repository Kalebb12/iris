"""Known merchants: the **only** source of URLs Iris will ever browse.

Emails never supply URLs (CLAUDE.md §5.2). An email tells us *which* merchant
it claims to be from; the registry tells us where that merchant really lives
and which sender domains are allowed to speak for it.

Base URLs come from env (``<ID>_URL``) so docker (``http://merchants:8101``) and
the host (``http://localhost:8101``) both work without code changes.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

CancelChannel = Literal["web", "phone"]
SANDBOX_DEFAULT_PASSWORD = "iris-sandbox"  # matches mocks/common.py; mock-only, not a secret


@dataclass(frozen=True)
class Merchant:
    id: str
    name: str
    aliases: tuple[str, ...]
    default_url: str
    sender_domains: tuple[str, ...]
    cancel_channel: CancelChannel = "web"
    login_method: Literal["password"] = "password"
    login_path: str = "/login"
    account_path: str = "/account"
    login_username: str = "you@iris.mock.local"
    support_address: str | None = None

    def login_password(self) -> str:
        """Sandbox-only credential: ``<ID>_PASSWORD``, else ``MOCK_MERCHANT_PASSWORD``.

        Only the browser tool layer reads this, when it substitutes the
        ``{{password}}`` placeholder. It never reaches the LLM or the trace.
        """
        return (
            os.environ.get(f"{self.id.upper()}_PASSWORD")
            or os.environ.get("MOCK_MERCHANT_PASSWORD")
            or SANDBOX_DEFAULT_PASSWORD
        )

    @property
    def base_url(self) -> str:
        return os.environ.get(f"{self.id.upper()}_URL", self.default_url).rstrip("/")

    @property
    def browse_hosts(self) -> frozenset[str]:
        """Hosts (with port) the browser may visit for this merchant."""
        return frozenset({urlsplit(self.base_url).netloc.lower()})


MERCHANTS: dict[str, Merchant] = {
    m.id: m
    for m in [
        Merchant(
            id="streamco",
            name="StreamCo",
            aliases=("streamco", "stream co", "streamco premium"),
            default_url="http://localhost:8101",
            sender_domains=("streamco.mock.local",),
        ),
        Merchant(
            id="fitbox",
            name="FitBox",
            aliases=("fitbox", "fit box"),
            default_url="http://localhost:8102",
            sender_domains=("fitbox.mock.local",),
        ),
        Merchant(
            id="newsdaily",
            name="NewsDaily",
            aliases=("newsdaily", "news daily"),
            default_url="http://localhost:8103",
            sender_domains=("newsdaily.mock.local",),
            support_address="support@newsdaily.mock.local",
        ),
        Merchant(
            id="callnow",
            name="CallNow",
            aliases=("callnow", "call now"),
            default_url="http://localhost:8104",
            sender_domains=("callnow.mock.local",),
            cancel_channel="phone",
        ),
    ]
}


PAGE_HOST = Merchant(
    id="pages",
    name="local page host",
    aliases=(),
    default_url="http://localhost:8100",
    sender_domains=(),
)
"""Not a merchant: the allowlist for reading a delivered web page (``intake.read_page``).
Kept out of ``MERCHANTS``, so no email can name it and no cancellation can target it."""


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower()).strip()


def by_name(name: str | None) -> Merchant | None:
    """Match a merchant by its display name or an alias (case/punctuation-insensitive)."""
    if not name:
        return None
    n = _norm(name)
    for m in MERCHANTS.values():
        if n == _norm(m.name) or n in m.aliases:
            return m
    return None


def by_sender_domain(domain: str | None) -> Merchant | None:
    if not domain:
        return None
    d = domain.lower()
    return next((m for m in MERCHANTS.values() if d in m.sender_domains), None)


def all_sender_domains() -> dict[str, Merchant]:
    return {d: m for m in MERCHANTS.values() for d in m.sender_domains}
