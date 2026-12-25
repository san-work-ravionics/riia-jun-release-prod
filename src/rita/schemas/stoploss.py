"""Schemas for the stop-loss feature (Feature 60)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class StopLossStatus(BaseModel):
    instrument: str
    state: str = "never built"   # never built | running | complete | failed
    stage: str | None = None
    message: str | None = None
    started_at: str | None = None
    finished_at: str | None = None


class StopLossView(BaseModel):
    instrument: str
    instruments: list[str]
    status: StopLossStatus
    snapshot: dict[str, Any] | None = None     # prices, today's stop, open paper trade
    own_test: dict[str, Any] | None = None     # the stop model alone, test set
    applied: dict[str, Any] | None = None      # on the signal model's test trades
    validation: dict[str, Any] | None = None   # None while locked
    rounds: list[dict[str, Any]] = []          # fine-tune log


class StopLossBuildRequest(BaseModel):
    note: str = Field(default="", max_length=300)   # what changed in this round
