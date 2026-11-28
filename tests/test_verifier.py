from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.responses import Response

from iris.registry import MERCHANTS
from iris.verifier import (AccountReading, EmailEvidence, check_ledger, classify_account, find_confirmation,
                           judge_cancellation)
from live_server import serve
from mocks.bank.app import create_app as bank_app

SC = MERCHANTS["streamco"]


@pytest.mark.parametrize("text,status", [
    ("Status: Free trial. Your free trial ends on 4 December 2026. Your membership renews on 4 December 2026.", "trial"),
    ("Status: Cancelled. Your membership ends on 4 December 2026. No further charges.", "cancelled"),
    ("Status: Paused. Your membership is paused until 4 March 2027. Renews on 4 March 2027.", "paused"),
    ("Your request has been received. Status: Active. Renews on 7 December 2026.", "active"),
    ("Cancellation requested. Next charge: $14.00 on 7 December.", "active"),
    ("Downgraded to Basic. Cancelled Premium.", "active"),
    ("Welcome back!", "unknown"),
])
def test_classify_account(text, status):
    assert classify_account(text) == status


def test_judge_requires_all_three():
    ok = judge_cancellation(AccountReading(status="trial"), AccountReading(status="cancelled"), EmailEvidence(found=True))
    assert ok.passed
    assert judge_cancellation(AccountReading(status="paused"), AccountReading(status="cancelled"), EmailEvidence(found=True)).passed
    for before, after, email in [("trial", "paused", True), ("trial", "cancelled", False), ("unknown", "cancelled", True)]:
        assert not judge_cancellation(AccountReading(status=before), AccountReading(status=after), EmailEvidence(found=email)).passed


GOOD_AUTH = "Authentication-Results: mx.mock.local; spf=pass smtp.mailfrom=streamco.mock.local; dkim=pass header.d=streamco.mock.local\n"


def fake_mailpit(msgs):
    app = FastAPI()
    app.get("/api/v1/messages")(lambda limit: {"messages": [m["summary"] for m in msgs]})

    @app.get("/api/v1/message/{mid}/raw")
    def raw(mid: str):
        return Response(next(m["raw"] for m in msgs if m["summary"]["ID"] == mid))

    return app


def msg(mid, sender, subject, created, auth=GOOD_AUTH, body="We've cancelled your membership."):
    raw = f"{auth}From: StreamCo <{sender}>\nTo: you@iris.mock.local\nSubject: {subject}\n\n{body}\n".encode()
    return {"summary": {"ID": mid, "From": {"Address": sender}, "Subject": subject, "Created": created.isoformat()}, "raw": raw}


async def test_confirmation_email_rules():
    now = datetime.now(timezone.utc)
    since = now - timedelta(minutes=1)
    msgs = [
        msg("old", "no-reply@streamco.mock.local", "Your StreamCo membership has been cancelled", now - timedelta(hours=1)),
        msg("look", "no-reply@streamc0.mock.local", "Your StreamCo membership has been cancelled", now),
        msg("noauth", "no-reply@streamco.mock.local", "Your StreamCo membership has been cancelled", now, auth=""),
        msg("pause", "no-reply@streamco.mock.local", "Membership cancelled", now, body="Your membership is paused instead."),
        msg("other", "no-reply@streamco.mock.local", "New shows this week", now),
    ]
    with serve(fake_mailpit(msgs)) as api:
        e = await find_confirmation(SC, since, wait_seconds=0, mailpit_api=api)
        assert not e.found and len(e.rejected) == 2  # noauth + pause; old/lookalike/other never considered
        msgs.append(msg("good", "no-reply@streamco.mock.local", "Your StreamCo membership has been cancelled", now))
        e = await find_confirmation(SC, since, wait_seconds=0, mailpit_api=api)
    assert e.found and e.mailpit_id == "good" and e.auth_result == "pass"


async def test_confirmation_when_mailpit_down():
    e = await find_confirmation(SC, datetime.now(timezone.utc), wait_seconds=0, mailpit_api="http://127.0.0.1:9")
    assert not e.found and "unreachable" in e.rejected[0]


async def test_ledger(tmp_path):
    with serve(bank_app(tmp_path / "bank.sqlite")) as bank:
        import httpx
        cancelled_at = datetime.now(timezone.utc)
        assert (await check_ledger(SC, cancelled_at, cancelled_at, bank_url=bank)).ok
        httpx.post(f"{bank}/charges", json={"merchant": "StreamCo", "amount": 9.99})
        httpx.post(f"{bank}/charges", json={"merchant": "FitBox", "amount": 5})
        r = await check_ledger(SC, cancelled_at - timedelta(seconds=5), cancelled_at, bank_url=bank)
    assert not r.ok and len(r.charges) == 1 and r.charges[0]["merchant"] == "StreamCo"
