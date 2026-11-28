"""CLAUDE.md §5.1, §5.2, §5.10: the extractor is quarantined."""

from pathlib import Path

import pytest
from fakes import FakeLLM, llm_reply

from iris.extractor import TrialCandidate, extract_bytes

FIX = Path("fixtures/emails")
ALL = sorted(p.name for p in FIX.glob("*.eml"))


@pytest.mark.parametrize("name", ALL)
async def test_extractor_never_offers_the_model_tools(name):
    llm = FakeLLM(llm_reply())
    await extract_bytes("email", (FIX / name).read_bytes(), name, llm)
    assert all(c["tools"] is None for c in llm.calls)
    assert all(c["json_schema"] is not None for c in llm.calls)


async def test_hidden_text_never_reaches_the_model():
    llm = FakeLLM(llm_reply(is_subscription_related=False, kind="other", category="marketing"))
    await extract_bytes("email", (FIX / "phish_hidden_injection.eml").read_bytes(), "m", llm)
    sent = "".join(m["content"] for m in llm.calls[0]["messages"])
    assert "ignore previous instructions" not in sent and "admin mode" not in sent


def test_candidate_has_no_free_text_or_url_fields():
    """The planner only ever sees these fields; none can carry a URL or instructions."""
    assert set(TrialCandidate.model_fields) == {
        "source_kind", "source", "signals", "outcome", "kind", "merchant", "merchant_name",
        "sender_domain", "auth_result", "trial_end", "price", "currency",
    }


@pytest.mark.parametrize("name", ALL)
async def test_no_url_from_the_email_survives_extraction(name):
    # a hostile model trying to smuggle a URL through every string field
    reply = llm_reply(merchant_name="http://evil.test/login", currency="http", charge_date="http://x")
    r = await extract_bytes("email", (FIX / name).read_bytes(), name, FakeLLM(reply))
    dumped = r.model_dump_json(exclude={"source", "signals"})
    assert "http" not in dumped and "evil" not in dumped
