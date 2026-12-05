"""Repository for app_error_events (server and browser errors shown on the Ops dashboard)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from rita.models.app_error_event import AppErrorEventModel

KEEP_PER_KIND = 500  # older rows of the same kind are pruned on insert

_LIMITS = {"method": 10, "path": 500, "error_type": 200, "message": 2000, "detail": 6000}


def _cut(field: str, value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    text = str(value)
    limit = _LIMITS[field]
    # The tail of a traceback holds the failing frame, so keep the end of `detail`.
    return text[-limit:] if field == "detail" else text[:limit]


class AppErrorEventRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def add(
        self,
        kind: str,
        trace_id: Optional[str] = None,
        method: Optional[str] = None,
        path: Optional[str] = None,
        error_type: Optional[str] = None,
        message: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> AppErrorEventModel:
        row = AppErrorEventModel(
            occurred_at=datetime.now(timezone.utc).replace(tzinfo=None),
            kind=kind,
            trace_id=(trace_id or None) and str(trace_id)[:64],
            method=_cut("method", method),
            path=_cut("path", path),
            error_type=_cut("error_type", error_type),
            message=_cut("message", message),
            detail=_cut("detail", detail),
        )
        self.db.add(row)
        self.db.flush()
        cutoff = (
            self.db.query(AppErrorEventModel.id)
            .filter(AppErrorEventModel.kind == kind)
            .order_by(AppErrorEventModel.id.desc())
            .offset(KEEP_PER_KIND)
            .limit(1)
            .scalar()
        )
        if cutoff is not None:
            self.db.query(AppErrorEventModel).filter(
                AppErrorEventModel.kind == kind, AppErrorEventModel.id <= cutoff
            ).delete(synchronize_session=False)
        self.db.commit()
        return row

    def list_recent(self, limit: int = 50, kind: Optional[str] = None,
                    trace_id: Optional[str] = None) -> list[AppErrorEventModel]:
        q = self.db.query(AppErrorEventModel)
        if kind:
            q = q.filter(AppErrorEventModel.kind == kind)
        if trace_id:
            q = q.filter(AppErrorEventModel.trace_id.like(f"{trace_id}%"))
        return q.order_by(AppErrorEventModel.id.desc()).limit(limit).all()
