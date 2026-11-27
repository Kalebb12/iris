"""Send one harmless test email into Mailpit over SMTP (Phase 0 checkpoint)."""

import os
import smtplib
from email.message import EmailMessage

msg = EmailMessage()
msg["From"] = "StreamCo <no-reply@streamco.mock.local>"
msg["To"] = "you@iris.mock.local"
msg["Subject"] = "Welcome to StreamCo — your 7-day free trial has started"
msg.set_content("Your free trial ends in 7 days. After that you'll be billed $9.99/month.")

host = os.environ.get("MAILPIT_SMTP_HOST", "localhost")
port = int(os.environ.get("MAILPIT_SMTP_PORT", "1025"))
with smtplib.SMTP(host, port, timeout=10) as s:
    s.send_message(msg)
print(f"sent test email via {host}:{port}")
