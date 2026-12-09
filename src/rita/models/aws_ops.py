"""F54 AWS Ops Monitor — ORM models for aws_instance_snapshot and aws_cost_daily tables.

aws_instance_snapshot: snapshot of EC2 instances from the last refresh call.
aws_cost_daily: cost explorer data, one row per billing period.
"""
from __future__ import annotations

from sqlalchemy import Column, Date, DateTime, Float, Integer, String
from sqlalchemy.sql import func

from rita.database import Base


class AwsInstanceSnapshotModel(Base):
    __tablename__ = "aws_instance_snapshot"

    id = Column(Integer, primary_key=True, autoincrement=True)
    instance_id = Column(String(50), nullable=False)
    instance_type = Column(String(50), nullable=False)
    state = Column(String(20), nullable=False)
    name = Column(String(255), nullable=True)
    region = Column(String(50), nullable=False)
    launched_at = Column(DateTime(timezone=True), nullable=True)
    snapshot_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AwsCostDailyModel(Base):
    __tablename__ = "aws_cost_daily"

    id = Column(Integer, primary_key=True, autoincrement=True)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    amount_usd = Column(Float, nullable=False)
    currency = Column(String(10), nullable=False, default="USD")
    fetched_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
