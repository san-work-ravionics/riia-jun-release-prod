"""F54 AWS Ops Monitor — Pydantic schemas for EC2 and Cost Explorer endpoints."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel


class AwsInstanceItem(BaseModel):
    instance_id: str
    instance_type: str
    state: str
    name: Optional[str] = None
    region: str
    launched_at: Optional[str] = None


class AwsCostSummary(BaseModel):
    current_month_usd: float
    budget_threshold_usd: float = 10.0
    alert_level: str  # "green" | "amber" | "red"
    last_updated: Optional[str] = None


class AwsStatusResponse(BaseModel):
    instances: list[AwsInstanceItem]
    cost: Optional[AwsCostSummary] = None
    last_refreshed_at: Optional[str] = None


class AwsRefreshResponse(BaseModel):
    status: str
    instances_fetched: int
    cost_fetched: bool
    refreshed_at: str
