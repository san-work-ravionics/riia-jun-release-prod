"""F54 AWS Ops Monitor — workflow tier endpoint.

POST /api/v1/workflow/aws/refresh
  Calls boto3 to fetch EC2 instances and monthly cost, stores in DB, returns summary.
  JWT required.
"""
from __future__ import annotations

import structlog
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.database import get_db
from rita.models.user import UserModel
from rita.schemas.aws_ops import AwsRefreshResponse
from rita.services.aws_ops_service import AwsOpsService

log = structlog.get_logger()

router = APIRouter(prefix="/api/v1/workflow/aws", tags=["workflow:aws"])


@router.post("/refresh", response_model=AwsRefreshResponse)
def post_aws_refresh(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AwsRefreshResponse:
    """Fetch current EC2 instance states + monthly cost from AWS and persist to DB."""
    result = AwsOpsService(db).fetch_and_store()
    return AwsRefreshResponse(**result)
