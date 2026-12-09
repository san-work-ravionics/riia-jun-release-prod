"""F54 AWS Ops Monitor — experience tier endpoint (READ-ONLY, no db.commit()).

GET /api/experience/ops/aws-status
  Reads last-stored EC2 snapshot + cost record from DB; never touches AWS directly.
  JWT required.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.database import get_db
from rita.models.user import UserModel
from rita.repositories.aws_ops_repository import AwsOpsRepository
from rita.schemas.aws_ops import AwsCostSummary, AwsInstanceItem, AwsStatusResponse

router = APIRouter(prefix="/api/experience/ops", tags=["experience:ops"])


def _alert_level(usd: float) -> str:
    if usd >= 10.0:
        return "red"
    if usd >= 8.0:
        return "amber"
    return "green"


@router.get("/aws-status", response_model=AwsStatusResponse)
def get_aws_status(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AwsStatusResponse:
    """Return cached EC2 instance states and monthly cost summary (no live AWS calls)."""
    repo = AwsOpsRepository(db)
    raw_instances = repo.get_latest_instances()
    raw_cost = repo.get_latest_cost()

    instances = [
        AwsInstanceItem(
            instance_id=r.instance_id,
            instance_type=r.instance_type,
            state=r.state,
            name=r.name,
            region=r.region,
            launched_at=r.launched_at.isoformat() if r.launched_at else None,
        )
        for r in raw_instances
    ]

    cost: Optional[AwsCostSummary] = None
    if raw_cost:
        cost = AwsCostSummary(
            current_month_usd=raw_cost.amount_usd,
            budget_threshold_usd=10.0,
            alert_level=_alert_level(raw_cost.amount_usd),
            last_updated=raw_cost.fetched_at.isoformat() if raw_cost.fetched_at else None,
        )

    last_refreshed_at: Optional[str] = None
    if raw_instances:
        last_refreshed_at = (
            raw_instances[0].snapshot_at.isoformat() if raw_instances[0].snapshot_at else None
        )
    elif raw_cost and raw_cost.fetched_at:
        last_refreshed_at = raw_cost.fetched_at.isoformat()

    return AwsStatusResponse(
        instances=instances,
        cost=cost,
        last_refreshed_at=last_refreshed_at,
    )
