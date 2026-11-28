"""Load ``config/policy.yaml`` (keep list, cancel list, limits)."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class Limits(BaseModel):
    max_steps: int = Field(25, ge=1, le=100)
    max_retries: int = Field(2, ge=0, le=5)
    verify_grace_hours: float = Field(1, ge=0)
    email_wait_seconds: float = Field(20, ge=0)


class PolicyConfig(BaseModel):
    keep: list[str] = Field(default_factory=list)
    cancel_list: list[str] = Field(default_factory=list)
    limits: Limits = Field(default_factory=Limits)


def load(path: Path | str | None = None) -> PolicyConfig:
    p = Path(path or os.environ.get("IRIS_POLICY_FILE", "config/policy.yaml"))
    if not p.exists():
        return PolicyConfig()
    data = yaml.safe_load(p.read_text()) or {}
    cfg = PolicyConfig(**data)
    cfg.keep = [k.lower() for k in cfg.keep]
    cfg.cancel_list = [k.lower() for k in cfg.cancel_list]
    return cfg
