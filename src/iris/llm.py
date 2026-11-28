"""One OpenAI-compatible LLM client for every role.

Providers (``IRIS_LLM_PROVIDER``):
* ``groq``   — default when ``GROQ_API_KEY`` is set
* ``gemini`` — Gemini's OpenAI-compatible endpoint
* ``ollama`` — local
* ``replay`` — default with no key: answers from ``fixtures/replay/``, costs $0

``IRIS_LLM_FALLBACK=gemini`` (default when ``GEMINI_API_KEY`` is set and the
primary is Groq): if the primary is still failing after its retries, the same
request goes to the fallback provider once before giving up.

``IRIS_LLM_RECORD=1`` with a real provider saves every answer to
``fixtures/replay/`` so the run can be replayed by a judge with no key.

Every call checks the kill switch first, is cancellable mid-flight, retries
429 / 5xx / network errors with exponential backoff + jitter, and is traced.
After the last retry it raises ``LLMError(retryable=True)``: the workflow
pauses the job instead of crashing.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

from .killswitch import KillSwitch
from .trace import EventType, Tracer

Role = Literal["extractor", "planner", "writer"]
Provider = Literal["groq", "gemini", "ollama", "replay"]

ENDPOINTS: dict[str, str] = {
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "ollama": "http://localhost:11434/v1",
}
KEY_ENV = {"groq": "GROQ_API_KEY", "gemini": "GEMINI_API_KEY", "ollama": None}
DEFAULT_MODELS: dict[str, dict[str, str]] = {
    # Verified active on console.groq.com on 27 Nov 2026.
    "groq": {"extractor": "openai/gpt-oss-20b", "planner": "openai/gpt-oss-120b", "writer": "openai/gpt-oss-20b"},
    # gemini-2.5-flash is closed to new keys; 3.x Flash free tier is ~20 req/day. Lite verified 27 Nov 2026.
    "gemini": {"extractor": "gemini-3.5-flash-lite", "planner": "gemini-3.5-flash-lite", "writer": "gemini-3.5-flash-lite"},
    "ollama": {"extractor": "qwen3:8b", "planner": "qwen3:8b", "writer": "qwen3:8b"},
    "replay": {"extractor": "replay", "planner": "replay", "writer": "replay"},
}
# USD per 1M tokens (input, output). Check console.groq.com/pricing; unknown → 0.
PRICES: dict[str, tuple[float, float]] = {
    "openai/gpt-oss-20b": (0.075, 0.30),
    "openai/gpt-oss-120b": (0.15, 0.60),
}


class LLMError(Exception):
    def __init__(self, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass
class LLMResponse:
    content: str
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    attempts: int = 1
    replay_key: str = ""
    raw_message: dict[str, Any] = field(default_factory=dict)

    def json(self) -> Any:
        try:
            return json.loads(self.content)
        except json.JSONDecodeError as e:
            raise LLMError(f"model returned invalid JSON: {e}") from e


def default_provider() -> Provider:
    p = os.environ.get("IRIS_LLM_PROVIDER", "").lower()
    if p:
        if p not in ENDPOINTS and p != "replay":
            raise ValueError(f"unknown IRIS_LLM_PROVIDER {p!r}")
        return p  # type: ignore[return-value]
    return "groq" if os.environ.get("GROQ_API_KEY") else "replay"


def replay_key(role: str, messages: list[dict[str, Any]], extra: dict[str, Any] | None = None) -> str:
    blob = json.dumps({"role": role, "messages": messages, "extra": extra or {}}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()[:24]


def _cost(model: str, tin: int, tout: int) -> float:
    pin, pout = PRICES.get(model, (0.0, 0.0))
    return (tin * pin + tout * pout) / 1_000_000


class LLM:
    def __init__(
        self,
        provider: Provider | None = None,
        *,
        killswitch: KillSwitch | None = None,
        replay_dir: Path | str | None = None,
        max_retries: int | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        client: Any = None,
        fallback: "LLM | None" = None,
    ) -> None:
        self.provider: Provider = provider or default_provider()
        self.killswitch = killswitch or KillSwitch()
        self.replay_dir = Path(replay_dir or os.environ.get("IRIS_REPLAY_DIR", "fixtures/replay"))
        self.record = os.environ.get("IRIS_LLM_RECORD") == "1" and self.provider != "replay"
        self.max_retries = max_retries if max_retries is not None else int(os.environ.get("IRIS_LLM_MAX_RETRIES", "5"))
        self.timeout = float(os.environ.get("IRIS_LLM_TIMEOUT", "30"))
        self._sleep = sleep
        self._client = client
        self.fallback: LLM | None = (
            None if isinstance(fallback, _NoFallback) else fallback if fallback is not None else self._default_fallback()
        )

    def _default_fallback(self) -> "LLM | None":
        name = os.environ.get("IRIS_LLM_FALLBACK")
        if name is None:
            name = "gemini" if self.provider == "groq" and os.environ.get("GEMINI_API_KEY") else ""
        if not name or name == self.provider or name == "none":
            return None
        return LLM(name, killswitch=self.killswitch, replay_dir=self.replay_dir,  # type: ignore[arg-type]
                   max_retries=1, sleep=self._sleep, fallback=_NO_FALLBACK)

    def model_for(self, role: Role) -> str:
        return os.environ.get(f"IRIS_{role.upper()}_MODEL") or DEFAULT_MODELS[self.provider][role]

    def _openai(self) -> Any:
        if self._client is None:
            from openai import AsyncOpenAI  # imported lazily: replay needs no client

            key_env = KEY_ENV[self.provider]
            key = os.environ.get(key_env, "") if key_env else "ollama"
            if not key:
                raise LLMError(f"{key_env} is not set (or use IRIS_LLM_PROVIDER=replay)")
            base = os.environ.get(f"{self.provider.upper()}_BASE_URL", ENDPOINTS[self.provider])
            self._client = AsyncOpenAI(api_key=key, base_url=base, timeout=self.timeout, max_retries=0)
        return self._client

    async def complete(
        self,
        role: Role,
        messages: list[dict[str, Any]],
        *,
        json_schema: tuple[str, dict[str, Any]] | None = None,
        tools: list[dict[str, Any]] | None = None,
        tracer: Tracer | None = None,
        step: int | None = None,
    ) -> LLMResponse:
        """One model call. ``json_schema=(name, schema)`` requests strict structured output."""
        self.killswitch.check()
        extra = {"schema": json_schema[0] if json_schema else None, "tools": [t["function"]["name"] for t in tools or []]}
        key = replay_key(role, messages, extra)
        model = self.model_for(role)
        start = time.monotonic()
        try:
            if self.provider == "replay":
                resp = self._replay(key, model)
            else:
                resp = await self._call_with_retries(model, messages, json_schema, tools)
                if self.record:
                    self._save_replay(key, role, resp)
        except LLMError as e:
            if tracer:
                tracer.emit(EventType.LLM_CALL, step=step, role=role, provider=self.provider, model=model,
                            replay_key=key, outcome="error", error=str(e), retryable=e.retryable)
            if e.retryable and self.fallback is not None:
                if tracer:
                    tracer.emit(EventType.RETRY, step=step, role=role, reason=str(e),
                                from_provider=self.provider, to_provider=self.fallback.provider)
                return await self.fallback.complete(role, messages, json_schema=json_schema, tools=tools,
                                                    tracer=tracer, step=step)
            raise
        resp.replay_key = key
        resp.latency_ms = int((time.monotonic() - start) * 1000)
        if tracer:
            tracer.emit(
                EventType.LLM_CALL, step=step, cost_usd=resp.cost_usd, role=role, provider=resp.provider,
                model=resp.model, input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                latency_ms=resp.latency_ms, attempts=resp.attempts, replay_key=key, outcome="ok",
            )
        return resp

    # ---------------------------------------------------------------- providers

    def _replay(self, key: str, model: str) -> LLMResponse:
        path = self.replay_dir / f"{key}.json"
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            raise LLMError(f"no recorded response for this input (replay key {key}); "
                           "run once with a real provider and IRIS_LLM_RECORD=1") from None
        return LLMResponse(content=data["content"], provider="replay", model=data.get("model", model),
                           input_tokens=data.get("input_tokens", 0), output_tokens=data.get("output_tokens", 0),
                           raw_message=data.get("message", {}))

    def _save_replay(self, key: str, role: str, r: LLMResponse) -> None:
        self.replay_dir.mkdir(parents=True, exist_ok=True)
        (self.replay_dir / f"{key}.json").write_text(json.dumps({
            "key": key, "role": role, "provider": r.provider, "model": r.model, "content": r.content,
            "input_tokens": r.input_tokens, "output_tokens": r.output_tokens, "message": r.raw_message,
        }, indent=2, ensure_ascii=False))

    async def _call_with_retries(self, model, messages, json_schema, tools) -> LLMResponse:
        import openai

        kwargs: dict[str, Any] = {"model": model, "messages": messages, "temperature": 0}
        if json_schema:
            name, schema = json_schema
            kwargs["response_format"] = {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}}
        if tools:
            kwargs["tools"] = tools
        client = self._openai()
        for attempt in range(1, self.max_retries + 2):
            try:
                r = await self.killswitch.guard(client.chat.completions.create(**kwargs))
            except (openai.RateLimitError, openai.APIConnectionError, openai.APITimeoutError,
                    openai.InternalServerError) as e:
                if attempt > self.max_retries:
                    raise LLMError(f"{type(e).__name__} after {attempt} attempts", retryable=True) from e
                await self._sleep(self._backoff(attempt, e))
                continue
            except openai.APIStatusError as e:  # 400/401/403/404: retrying won't help
                raise LLMError(f"{type(e).__name__} {e.status_code}: {e.message}") from e
            msg = r.choices[0].message
            tin = getattr(r.usage, "prompt_tokens", 0) or 0
            tout = getattr(r.usage, "completion_tokens", 0) or 0
            return LLMResponse(content=msg.content or "", provider=self.provider, model=model,
                               input_tokens=tin, output_tokens=tout, cost_usd=_cost(model, tin, tout),
                               attempts=attempt, raw_message=msg.model_dump(exclude_none=True))
        raise AssertionError("unreachable")

    @staticmethod
    def _backoff(attempt: int, err: Exception) -> float:
        retry_after = None
        resp = getattr(err, "response", None)
        if resp is not None:
            try:
                retry_after = float(resp.headers.get("retry-after", ""))
            except (TypeError, ValueError):
                retry_after = None
        base = min(30.0, 0.5 * 2 ** (attempt - 1))
        return min(60.0, retry_after if retry_after is not None else base) + random.uniform(0, 0.5)


class _NoFallback(LLM):
    """Sentinel: 'explicitly no fallback' (stops a fallback from chaining)."""

    def __init__(self) -> None:  # noqa: D107 - never used as a client
        pass


_NO_FALLBACK = _NoFallback()
