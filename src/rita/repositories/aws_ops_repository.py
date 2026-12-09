"""F54 AWS Ops Monitor — repository for aws_instance_snapshot and aws_cost_daily tables.

ADR-002: all DB access goes through this repository; no direct DB calls elsewhere.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from rita.models.aws_ops import AwsCostDailyModel, AwsInstanceSnapshotModel


class AwsOpsRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    # ------------------------------------------------------------------
    # Write operations (called only from workflow tier)
    # ------------------------------------------------------------------

    def save_instance_snapshots(self, instances: list[dict]) -> int:
        """Replace all snapshot rows with fresh data; return count inserted."""
        self._db.query(AwsInstanceSnapshotModel).delete()
        for inst in instances:
            self._db.add(AwsInstanceSnapshotModel(
                instance_id=inst["instance_id"],
                instance_type=inst["instance_type"],
                state=inst["state"],
                name=inst.get("name"),
                region=inst["region"],
                launched_at=inst.get("launched_at"),
            ))
        self._db.commit()
        return len(instances)

    def save_cost_record(self, period_start: date, period_end: date, amount_usd: float) -> None:
        """Replace any existing row for the same period_start, then insert new one."""
        self._db.query(AwsCostDailyModel).filter(
            AwsCostDailyModel.period_start == period_start
        ).delete()
        self._db.add(AwsCostDailyModel(
            period_start=period_start,
            period_end=period_end,
            amount_usd=amount_usd,
        ))
        self._db.commit()

    # ------------------------------------------------------------------
    # Read operations (called from experience tier — no commit)
    # ------------------------------------------------------------------

    def get_latest_instances(self) -> list[AwsInstanceSnapshotModel]:
        """Return all snapshot rows ordered by id."""
        return (
            self._db.query(AwsInstanceSnapshotModel)
            .order_by(AwsInstanceSnapshotModel.id)
            .all()
        )

    def get_latest_cost(self) -> Optional[AwsCostDailyModel]:
        """Return the most recently fetched cost row, or None."""
        return (
            self._db.query(AwsCostDailyModel)
            .order_by(AwsCostDailyModel.fetched_at.desc())
            .first()
        )
