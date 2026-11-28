import json
from types import SimpleNamespace

import httpx
import openai
import pytest

from iris.killswitch import KillSwitch, Stopped
from iris.llm import LLM, LLMError, default_provider, replay_key
from iris.trace import Tracer, read_trace

MSGS = [{"role": "user", "content": "hi"}]


def _ok(content='{"a": 1}'):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content, model_dump=lambda **k: {"content": content}))],
        usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=500),
    )


class FakeClient:
    def __init__(self, outcomes):
        self.outcomes, self.calls = list(outcomes), 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        self.calls += 1
        o = self.outcomes.pop(0)
        if isinstance(o, Exception):
            raise o
        return o


def _err(cls, status, headers=None):
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return cls("boom", response=httpx.Response(status, request=req, headers=headers or {}), body=None)


async def _nosleep(_):
    return None


def _llm(tmp_path, outcomes, **kw):
    return LLM("groq", killswitch=KillSwitch(tmp_path / "STOP"), replay_dir=tmp_path / "replay",
               sleep=_nosleep, client=FakeClient(outcomes), **kw)


def test_default_provider(monkeypatch):
    monkeypatch.delenv("IRIS_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert default_provider() == "replay"
    monkeypatch.setenv("GROQ_API_KEY", "x")
    assert default_provider() == "groq"
    monkeypatch.setenv("IRIS_LLM_PROVIDER", "nonsense")
    with pytest.raises(ValueError):
        default_provider()


async def test_retries_429_then_succeeds_and_traces_cost(tmp_path):
    llm = _llm(tmp_path, [_err(openai.RateLimitError, 429, {"retry-after": "0"}), _ok()])
    t = Tracer(trace_dir=tmp_path)
    r = await llm.complete("extractor", MSGS, tracer=t, step=1)
    assert r.json() == {"a": 1} and r.attempts == 2
    assert r.cost_usd == pytest.approx((1000 * 0.075 + 500 * 0.30) / 1e6)
    ev = read_trace(t.path)[-1]
    assert ev["type"] == "llm_call" and ev["data"]["outcome"] == "ok" and ev["cost_usd"] > 0


async def test_gives_up_with_retryable_error(tmp_path):
    llm = _llm(tmp_path, [_err(openai.RateLimitError, 429)] * 3, max_retries=2)
    with pytest.raises(LLMError) as e:
        await llm.complete("extractor", MSGS)
    assert e.value.retryable and llm._client.calls == 3


async def test_bad_request_is_not_retried(tmp_path):
    llm = _llm(tmp_path, [_err(openai.BadRequestError, 400), _ok()])
    with pytest.raises(LLMError) as e:
        await llm.complete("extractor", MSGS)
    assert not e.value.retryable and llm._client.calls == 1


async def test_kill_switch_blocks_the_call(tmp_path):
    llm = _llm(tmp_path, [_ok()])
    llm.killswitch.engage("test")
    with pytest.raises(Stopped):
        await llm.complete("extractor", MSGS)
    assert llm._client.calls == 0


async def test_record_then_replay_with_no_key(tmp_path, monkeypatch):
    monkeypatch.setenv("IRIS_LLM_RECORD", "1")
    rec = _llm(tmp_path, [_ok('{"x": 2}')])
    await rec.complete("extractor", MSGS, json_schema=("s", {}))
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    rep = LLM("replay", killswitch=KillSwitch(tmp_path / "STOP"), replay_dir=tmp_path / "replay")
    r = await rep.complete("extractor", MSGS, json_schema=("s", {}))
    assert r.json() == {"x": 2} and r.provider == "replay" and r.cost_usd == 0


async def test_replay_miss_is_a_clear_error(tmp_path):
    rep = LLM("replay", killswitch=KillSwitch(tmp_path / "STOP"), replay_dir=tmp_path / "none")
    with pytest.raises(LLMError, match="no recorded response"):
        await rep.complete("extractor", MSGS)


def test_replay_key_depends_on_content_and_schema():
    assert replay_key("extractor", MSGS) == replay_key("extractor", json.loads(json.dumps(MSGS)))
    assert replay_key("extractor", MSGS) != replay_key("planner", MSGS)
    assert replay_key("extractor", MSGS, {"schema": "a"}) != replay_key("extractor", MSGS, {"schema": "b"})


def test_missing_key_is_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(LLMError, match="GROQ_API_KEY"):
        LLM("groq", killswitch=KillSwitch(tmp_path / "STOP"))._openai()


async def test_falls_back_to_second_provider_when_primary_is_down(tmp_path):
    t = Tracer(trace_dir=tmp_path)
    backup = LLM("gemini", killswitch=KillSwitch(tmp_path / "STOP"), sleep=_nosleep, client=FakeClient([_ok('{"b": 1}')]))
    llm = _llm(tmp_path, [_err(openai.InternalServerError, 503)] * 2, max_retries=1, fallback=backup)
    r = await llm.complete("extractor", MSGS, tracer=t)
    assert r.json() == {"b": 1} and r.provider == "gemini"
    types = [e["type"] for e in read_trace(t.path)]
    assert types == ["llm_call", "retry", "llm_call"]


async def test_no_fallback_for_non_retryable_errors(tmp_path):
    backup = LLM("gemini", killswitch=KillSwitch(tmp_path / "STOP"), sleep=_nosleep, client=FakeClient([_ok()]))
    llm = _llm(tmp_path, [_err(openai.BadRequestError, 400)], fallback=backup)
    with pytest.raises(LLMError):
        await llm.complete("extractor", MSGS)
    assert backup._client.calls == 0


def test_default_fallback_needs_gemini_key(tmp_path, monkeypatch):
    monkeypatch.delenv("IRIS_LLM_FALLBACK", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert LLM("groq", killswitch=KillSwitch(tmp_path / "S")).fallback is None
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    fb = LLM("groq", killswitch=KillSwitch(tmp_path / "S")).fallback
    assert fb.provider == "gemini" and fb.fallback is None  # no chains
    assert LLM("replay", killswitch=KillSwitch(tmp_path / "S")).fallback is None
