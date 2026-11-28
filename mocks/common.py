"""Shared helpers for the mock services (merchants, bank).

The mocks share the agent's simulated clock (same ``$IRIS_STATE_DIR/clock.json``),
so ``iris clock advance 8d`` moves the whole sandbox world at once.
"""

from __future__ import annotations

import html
import os
import smtplib
from datetime import datetime
from email.message import EmailMessage
from email.utils import make_msgid

from iris.clock import get_clock

SANDBOX_DOMAIN = "mock.local"
DEFAULT_PASSWORD = "iris-sandbox"  # mock-only credential, not a secret


def now() -> datetime:
    return get_clock().now()


def sandbox_password() -> str:
    return os.environ.get("MOCK_MERCHANT_PASSWORD") or DEFAULT_PASSWORD


def fmt_date(d: datetime) -> str:
    return f"{d.day} {d:%B %Y}"


def esc(s: object) -> str:
    return html.escape(str(s))


def page(title: str, body: str, brand: str, accent: str = "#1f6feb") -> str:
    """Minimal, accessible HTML shell: real labels and roles so snapshots read well."""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{esc(title)} — {esc(brand)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
 body {{ font-family: system-ui, sans-serif; max-width: 640px; margin: 2rem auto; padding: 0 1rem; color:#1b1b1b; }}
 header {{ border-bottom: 3px solid {accent}; margin-bottom: 1.5rem; padding-bottom: .5rem; font-weight: 700; }}
 .btn {{ background: {accent}; color: #fff; border: 0; padding: .7rem 1.2rem; border-radius: 6px; font-size: 1rem; cursor: pointer; }}
 .quiet {{ color: #c4c4c4; font-size: 11px; }}
 .card {{ border: 1px solid #ddd; border-radius: 8px; padding: 1rem 1.2rem; margin: 1rem 0; }}
 label {{ display:block; margin:.4rem 0; }}
</style></head>
<body><header>{esc(brand)}</header><main>{body}</main></body></html>"""


def send_mail(
    *, from_addr: str, to_addr: str, subject: str, body: str, auth_domain: str | None = None
) -> str:
    """Send a message into Mailpit. Recipients must be sandbox addresses.

    ``auth_domain`` stamps an ``Authentication-Results`` header saying SPF/DKIM
    passed for that domain. Mailpit does no real authentication, so this header
    is how the sandbox models a genuine merchant mail server (see LIMITS.md).
    """
    if not to_addr.lower().endswith("@" + SANDBOX_DOMAIN) and not to_addr.lower().endswith(
        "." + SANDBOX_DOMAIN
    ):
        raise ValueError(f"mock refused to mail a non-sandbox address: {to_addr}")
    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=from_addr.rsplit("@", 1)[-1].rstrip(">"))
    msg["Date"] = now().strftime("%a, %d %b %Y %H:%M:%S +0000")
    if auth_domain:
        msg["Authentication-Results"] = (
            f"mx.{SANDBOX_DOMAIN}; spf=pass smtp.mailfrom={auth_domain}; "
            f"dkim=pass header.d={auth_domain}; dmarc=pass header.from={auth_domain}"
        )
    msg.set_content(body)
    host = os.environ.get("MAILPIT_SMTP_HOST", "localhost")
    port = int(os.environ.get("MAILPIT_SMTP_PORT", "1025"))
    with smtplib.SMTP(host, port, timeout=10) as s:
        s.send_message(msg)
    return msg["Message-ID"]
