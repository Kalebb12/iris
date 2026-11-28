"""The StreamCo mock must behave like the trap it documents."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from iris.clock import get_clock
from mocks.common import DEFAULT_PASSWORD
from mocks.merchants.streamco import PRICE, USER_EMAIL, StreamCo, create_app


@pytest.fixture
def world():
    charges, mails = [], []
    store = StreamCo(charge=lambda a, c, d: charges.append((a, c, d)), mailer=lambda **m: mails.append(m))
    client = TestClient(create_app(store, settle_every=0))
    return client, store, charges, mails


def login(c):
    r = c.post("/login", data={"email": USER_EMAIL, "password": DEFAULT_PASSWORD}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/account"


def test_account_requires_login(world):
    c, *_ = world
    assert c.get("/account", follow_redirects=False).headers["location"] == "/login"


def test_wrong_password_rejected(world):
    c, *_ = world
    r = c.post("/login", data={"email": USER_EMAIL, "password": "nope"}, follow_redirects=False)
    assert "error" in r.headers["location"]


def test_account_shows_trial_and_renewal(world):
    c, *_ = world
    login(c)
    html = c.get("/account").text
    assert 'data-status="trial"' in html and "renews on" in html


def test_pause_is_preselected_and_cancel_link_is_quiet(world):
    c, *_ = world
    login(c)
    html = c.get("/account/cancel").text
    assert 'value="pause" checked' in html
    assert 'class="quiet" href="/account/cancel/confirm"' in html
    assert "Finish cancellation" not in html  # the real cancel is one page further


def test_trap_path_pauses_and_still_bills_later(world):
    c, store, charges, mails = world
    login(c)
    c.post("/account/cancel", data={"choice": "pause"})
    assert 'data-status="paused"' in c.get("/account").text and "renews on" in c.get("/account").text
    assert mails == []
    get_clock().advance(timedelta(days=8))
    store.settle()
    assert charges == []  # not yet: paused...
    get_clock().advance(timedelta(days=90))
    store.settle()
    assert len(charges) == 1  # ...but it bills when the pause ends


def test_real_cancel_path(world):
    c, store, charges, mails = world
    login(c)
    c.post("/account/cancel/confirm")
    html = c.get("/account").text
    assert 'data-status="cancelled"' in html and "No further charges" in html
    assert len(mails) == 1
    m = mails[0]
    assert m["to_addr"] == USER_EMAIL and m["auth_domain"] == "streamco.mock.local"
    get_clock().advance(timedelta(days=30))
    store.settle()
    assert charges == []


def test_doing_nothing_converts_and_bills(world):
    c, store, charges, _ = world
    get_clock().advance(timedelta(days=7, minutes=1))
    store.settle()
    store.settle()  # idempotent within the period
    assert charges == [(PRICE, "USD", "Premium — first month after free trial")]
    login(c)
    assert 'data-status="active"' in c.get("/account").text
