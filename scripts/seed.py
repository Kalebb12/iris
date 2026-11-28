"""Send fixture emails into Mailpit over SMTP, exactly as written (headers included).

    python scripts/seed.py                       # every fixtures/emails/*.eml
    python scripts/seed.py streamco_trial_start  # just these
"""

import os
import smtplib
import sys
from email import message_from_bytes, policy
from email.utils import getaddresses
from pathlib import Path

FIX = Path("fixtures/emails")


def main(names: list[str]) -> int:
    files = [FIX / f"{n.removesuffix('.eml')}.eml" for n in names] if names else sorted(FIX.glob("*.eml"))
    host = os.environ.get("MAILPIT_SMTP_HOST", "localhost")
    port = int(os.environ.get("MAILPIT_SMTP_PORT", "1025"))
    with smtplib.SMTP(host, port, timeout=10) as s:
        for f in files:
            raw = f.read_bytes()
            msg = message_from_bytes(raw, policy=policy.default)
            to = [a for _, a in getaddresses(msg.get_all("To", []))]
            if not all(a.lower().endswith(".mock.local") or a.lower().endswith("@mock.local") for a in to):
                print(f"skip {f.name}: non-sandbox recipient", file=sys.stderr)
                continue
            s.sendmail("seed@iris.mock.local", to, raw)
            print(f"sent {f.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
