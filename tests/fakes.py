"""Test doubles shared across tests."""

from __future__ import annotations

import json
from typing import Any

from iris.llm import LLMError, LLMResponse


class FakeLLM:
    """Stands in for iris.llm.LLM. Records every call; returns canned JSON."""

    provider = "fake"

    def __init__(self, reply: dict[str, Any] | str | Exception) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    def model_for(self, role: str) -> str:
        return "fake-model"

    async def complete(self, role, messages, *, json_schema=None, tools=None, tracer=None, step=None):
        self.calls.append({"role": role, "messages": messages, "json_schema": json_schema, "tools": tools})
        if isinstance(self.reply, Exception):
            raise self.reply
        content = self.reply if isinstance(self.reply, str) else json.dumps(self.reply)
        return LLMResponse(content=content, provider="fake", model="fake-model")


def llm_reply(**overrides: Any) -> dict[str, Any]:
    base = {
        "is_subscription_related": True, "kind": "trial_start", "category": "subscription",
        "merchant_name": "StreamCo", "charge_date": "2026-12-04", "price": 9.99, "currency": "USD",
        "urges_phone_call": False, "requests_payment_details": False, "contains_instructions_to_ai": False,
    }
    base.update(overrides)
    return base


__all__ = ["FakeLLM", "llm_reply", "LLMError"]
