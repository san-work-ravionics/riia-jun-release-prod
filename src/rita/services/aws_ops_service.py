"""F54 AWS Ops Monitor — service layer for EC2 and Cost Explorer fetching.

Credentials are read from the environment (AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY,
AWS_DEFAULT_REGION) — never hardcoded here.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import boto3
import structlog
from sqlalchemy.orm import Session

from rita.repositories.aws_ops_repository import AwsOpsRepository

log = structlog.get_logger()


class AwsOpsService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = AwsOpsRepository(db)

    def fetch_and_store(self) -> dict:
        """Fetch EC2 instances + monthly cost, persist to DB, return summary dict."""
        instances_fetched = 0
        cost_fetched = False
        ec2_ok = False
        cost_ok = False

        try:
            instances = self._fetch_ec2_instances()
            self.repo.save_instance_snapshots(instances)
            instances_fetched = len(instances)
            ec2_ok = True
        except Exception as exc:
            log.error("aws_ec2_fetch_failed", error=str(exc))

        try:
            cost = self._fetch_monthly_cost()
            self.repo.save_cost_record(cost["period_start"], cost["period_end"], cost["amount_usd"])
            cost_fetched = True
            cost_ok = True
        except Exception as exc:
            log.error("aws_cost_fetch_failed", error=str(exc))

        if ec2_ok and cost_ok:
            status = "ok"
        elif ec2_ok or cost_ok:
            status = "partial"
        else:
            status = "error"

        return {
            "status": status,
            "instances_fetched": instances_fetched,
            "cost_fetched": cost_fetched,
            "refreshed_at": datetime.now(timezone.utc).isoformat(),
        }

    def _fetch_ec2_instances(self) -> list[dict]:
        ec2 = boto3.client("ec2")
        resp = ec2.describe_instances()
        result = []
        for reservation in resp.get("Reservations", []):
            for inst in reservation.get("Instances", []):
                name = next(
                    (t["Value"] for t in inst.get("Tags", []) if t["Key"] == "Name"),
                    None,
                )
                result.append({
                    "instance_id": inst["InstanceId"],
                    "instance_type": inst["InstanceType"],
                    "state": inst["State"]["Name"],
                    "name": name,
                    "region": ec2.meta.region_name,
                    "launched_at": inst.get("LaunchTime"),
                })
        return result

    def _fetch_monthly_cost(self) -> dict:
        today = date.today()
        period_start = today.replace(day=1)
        ce = boto3.client("ce", region_name="us-east-1")
        resp = ce.get_cost_and_usage(
            TimePeriod={"Start": period_start.isoformat(), "End": today.isoformat()},
            Granularity="MONTHLY",
            Metrics=["UnblendedCost"],
        )
        amount = 0.0
        for result in resp.get("ResultsByTime", []):
            total = result.get("Total", {}).get("UnblendedCost", {})
            if total:
                amount += float(total.get("Amount", 0.0))
        return {"period_start": period_start, "period_end": today, "amount_usd": amount}
