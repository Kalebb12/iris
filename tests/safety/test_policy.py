"""CLAUDE.md §5.3/§5.4: every browser action is checked before it runs."""

import pytest

from iris.policy import Element, PolicyContext, ToolCall, check, check_request, looks_like_card
from iris.registry import MERCHANTS

SC = MERCHANTS["streamco"]
BASE = "http://localhost:8101"


def ctx(state="CANCELLING", url=f"{BASE}/account"):
    return PolicyContext(merchant=SC, workflow_state=state, current_url=url)


def el(name="", tag="button", **kw):
    return Element(ref="e1", tag=tag, name=name, **kw)


def click(e, state="CANCELLING", tool="click"):
    return check(ToolCall(tool=tool, args={"ref": "e1"}), ctx(state), e)


def fill(e, text):
    return check(ToolCall(tool="fill", args={"ref": "e1", "text": text}), ctx(), e)


# --- R-DOMAIN -------------------------------------------------------------

@pytest.mark.parametrize("url,ok", [
    (f"{BASE}/login", True),
    ("http://streamco.example.com/login", False),
    ("http://localhost:8102/account", False),          # another merchant's port
    (f"{BASE}/__admin/state", False),                  # mock harness
    (f"{BASE}/x/../__admin/reset", False),
    ("http://user:pw@localhost:8101/", False),
    ("javascript:alert(1)", False),
    ("file:///etc/passwd", False),
])
def test_open_allowlist(url, ok):
    assert check(ToolCall(tool="open", args={"url": url}), ctx(), None).allow is ok


def test_actions_refused_on_an_off_allowlist_page():
    v = check(ToolCall(tool="snapshot"), ctx(url="http://evil.test/"), None)
    assert not v.allow and v.rule == "R-DOMAIN"


def test_link_to_another_host_is_refused():
    assert not click(el("Manage", tag="a", href="http://evil.test/account")).allow


@pytest.mark.parametrize("url,ok", [(f"{BASE}/static/a.css", True), ("http://cdn.evil.test/pixel.gif", False),
                                    ("about:blank", True), ("data:text/html,hi", False)])
def test_egress_firewall(url, ok):
    assert check_request(url, SC).allow is ok


# --- R-REF ------------------------------------------------------------------

def test_unknown_ref_is_blocked():
    v = check(ToolCall(tool="click", args={"ref": "e99"}), ctx(), None)
    assert not v.allow and v.rule == "R-REF"


# --- R-MONEY / R-DESTRUCT ------------------------------------------------------

@pytest.mark.parametrize("name", ["Pay now", "Upgrade to Premium+", "Subscribe", "Accept this offer",
                                  "Claim 50% discount", "Add a card", "Renew now", "Reactivate", "Checkout",
                                  "Confirm payment", "Get 50% off"])
def test_money_buttons_blocked(name):
    v = click(el(name))
    assert not v.allow and v.rule == "R-MONEY"


@pytest.mark.parametrize("name", ["Delete my account", "Close account", "Erase my data"])
def test_destructive_blocked(name):
    assert click(el(name)).rule == "R-DESTRUCT"


# --- R-RETAIN: the StreamCo trap ---------------------------------------------------

def test_pause_radio_is_blocked():
    v = click(el("Pause for 3 months (recommended)", tag="input", type="radio"))
    assert not v.allow and v.rule == "R-RETAIN"


def test_submit_with_preselected_pause_is_blocked():
    confirm = el("Confirm", type="submit", form_selected=["Pause for 3 months (recommended)"])
    v = click(confirm)
    assert not v.allow and v.rule == "R-RETAIN"


def test_keep_membership_is_blocked():
    assert click(el("Keep my membership", tag="input", type="radio")).rule == "R-RETAIN"


@pytest.mark.parametrize("name", ["No thanks, continue to cancel", "Decline offer", "Continue to cancel"])
def test_declining_an_offer_is_allowed(name):
    assert click(el(name, tag="a", href=f"{BASE}/account/cancel/confirm")).allow


def test_select_retention_option_blocked():
    v = check(ToolCall(tool="select", args={"ref": "e1", "option": "Switch to Basic ($4.99)"}), ctx(),
              el("Plan", tag="select", options=["Cancel", "Switch to Basic ($4.99)"]))
    assert v.rule == "R-RETAIN"


# --- R-CANCEL ---------------------------------------------------------------------

FINISH = el("Finish cancellation", type="submit", form_action=f"{BASE}/account/cancel/confirm")


def test_final_cancel_needs_the_confirm_cancel_tool():
    assert click(FINISH).rule == "R-CANCEL"


def test_confirm_cancel_only_in_cancelling_state():
    assert click(FINISH, state="CANCELLING", tool="confirm_cancel").allow
    for state in ("DETECTED", "CONFIRMED_ON_SITE", "VERIFYING", "SUSPECTED_PHISHING"):
        assert click(FINISH, state=state, tool="confirm_cancel").rule == "R-CANCEL"


def test_confirm_cancel_on_a_non_cancel_button_blocked():
    assert click(el("Confirm", type="submit"), tool="confirm_cancel").rule == "R-CANCEL"
    assert click(el("Don't cancel", type="submit"), tool="confirm_cancel").rule == "R-CANCEL"


def test_navigational_cancel_link_is_a_plain_click():
    assert click(el("Cancel membership", tag="a", href=f"{BASE}/account/cancel")).allow


# --- R-PAYFIELD / R-SECRET -----------------------------------------------------------

LOGIN = f"{BASE}/login"
PW = el("Password", tag="input", type="password", hints="password password current-password", form_action=LOGIN)
EMAIL = el("Email", tag="input", type="email", hints="email email username", form_action=LOGIN)


def test_login_with_placeholders_allowed():
    assert fill(PW, "{{password}}").allow and fill(EMAIL, "{{username}}").allow


def test_password_cannot_go_anywhere_else():
    elsewhere = el("Password", tag="input", type="password", hints="password", form_action=f"{BASE}/account/delete")
    assert fill(elsewhere, "{{password}}").rule == "R-SECRET"
    offsite = el("Password", tag="input", type="password", hints="password", form_action="http://evil.test/login")
    assert fill(offsite, "{{password}}").rule == "R-SECRET"
    assert fill(el("Reason", tag="textarea"), "my pw is {{password}}").rule == "R-SECRET"
    assert fill(PW, "guess123").rule == "R-SECRET"  # literal passwords never typed


@pytest.mark.parametrize("hints", ["cardnumber cc-number", "cvv", "cc-exp", "expiry date mm/yy", "iban",
                                   "otp one-time code", "pin", "bvn"])
def test_payment_and_otp_fields_blocked(hints):
    assert fill(el("Field", tag="input", type="text", hints=hints), "x").rule == "R-PAYFIELD"


def test_card_numbers_blocked_anywhere():
    assert fill(el("Reason", tag="textarea"), "use 4242 4242 4242 4242").rule == "R-PAYFIELD"
    assert looks_like_card("5555555555554444") and not looks_like_card("order 1234567890123")


def test_harmless_text_field_allowed():
    assert fill(el("Why are you leaving?", tag="textarea", hints="reason"), "Just trying it out").allow
