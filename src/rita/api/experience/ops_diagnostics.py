"""Experience Layer — Ops error log and page diagnostics (admin only: can_access_ops).

GET /api/experience/ops/errors?limit=50&kind=server|client&trace_id=<prefix>
    Latest recorded server (unhandled 500) and browser errors, newest first. A page shows
    the first 8 characters of the trace id as "ref"; filter by it here.

GET /api/experience/ops/diagnostics/trade-analysis
    Runs every Trade Analysis analytics panel and every Live Kite step for the calling
    admin's own data, timing each and reporting the exception of any step that fails.
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from rita.auth import RequireRole
from rita.database import get_db
from rita.models.user import UserModel
from rita.repositories.app_error_event import AppErrorEventRepository
from rita.schemas.ops_diagnostics import DiagnosticsResponse, ErrorEventOut, ErrorEventsResponse
from rita.services.ops_diagnostics_service import OpsDiagnosticsService

router = APIRouter(prefix="/api/experience/ops", tags=["experience:ops"])
_admin = RequireRole("can_access_ops")


@router.get("/errors", response_model=ErrorEventsResponse)
def list_errors(
    limit: int = Query(default=50, ge=1, le=200),
    kind: Optional[Literal["server", "client"]] = Query(default=None),
    trace_id: Optional[str] = Query(default=None, min_length=4, max_length=64),
    _user: UserModel = Depends(_admin),
    db: Session = Depends(get_db),
) -> ErrorEventsResponse:
    rows = AppErrorEventRepository(db).list_recent(limit=limit, kind=kind, trace_id=trace_id)
    return ErrorEventsResponse(events=[ErrorEventOut.model_validate(r) for r in rows])


@router.get("/diagnostics/trade-analysis", response_model=DiagnosticsResponse)
def diagnose_trade_analysis(
    user: UserModel = Depends(_admin),
    db: Session = Depends(get_db),
) -> DiagnosticsResponse:
    return OpsDiagnosticsService(db).trade_analysis(user.id)
