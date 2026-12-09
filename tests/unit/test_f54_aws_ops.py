"""F54 AWS Ops Monitor — unit tests.

Coverage
--------
- GET /api/experience/ops/aws-status  (happy path, empty DB, alert levels, null cost)
- POST /api/v1/workflow/aws/refresh   (success, error)
- API-frontend contract: schema fields vs JS reads

Patch strategy
--------------
Both handlers construct their repo/service directly from the db parameter
(not via Depends), so we:
  1. Override get_db and get_current_user through app.dependency_overrides.
  2. Patch the class at its import path in the handler module so the
     constructor receives our mock.
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient


# ── import the app and deps once so the module-level pandas.read_csv patch
#    in conftest.py has already fired before we get here. ──────────────────
from rita.main import app
from rita.auth import get_current_user
from rita.database import get_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_NOW = datetime(2026, 12, 9, 10, 0, 0, tzinfo=timezone.utc)


def _mock_instance(
    instance_id="i-0abc123",
    instance_type="t3.micro",
    state="running",
    name="prod-server",
    region="ap-south-1",
    launched_at=_NOW,
    snapshot_at=_NOW,
):
    inst = MagicMock()
    inst.instance_id = instance_id
    inst.instance_type = instance_type
    inst.state = state
    inst.name = name
    inst.region = region
    inst.launched_at = launched_at
    inst.snapshot_at = snapshot_at
    return inst


def _mock_cost(amount_usd=5.0, fetched_at=_NOW):
    cost = MagicMock()
    cost.amount_usd = amount_usd
    cost.fetched_at = fetched_at
    return cost


def _make_client(mock_repo_instances, mock_repo_cost):
    """Return a TestClient with auth + get_db bypassed and AwsOpsRepository patched."""
    mock_db = MagicMock()
    app.dependency_overrides[get_db] = lambda: mock_db
    app.dependency_overrides[get_current_user] = lambda: "test-user"
    return mock_db  # caller patches the class separately


def _clear():
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)


# ---------------------------------------------------------------------------
# GET /api/experience/ops/aws-status
# ---------------------------------------------------------------------------

class TestGetAwsStatus:

    def test_happy_path_returns_200(self):
        """Happy path: instances + cost in DB → 200."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.experience.ops_aws.AwsOpsRepository") as MockRepo:
                inst = _mock_instance()
                cost = _mock_cost(amount_usd=5.0)
                MockRepo.return_value.get_latest_instances.return_value = [inst]
                MockRepo.return_value.get_latest_cost.return_value = cost

                client = TestClient(app, raise_server_exceptions=False)
                response = client.get("/api/experience/ops/aws-status")
            assert response.status_code == 200
        finally:
            _clear()

    def test_happy_path_response_shape(self):
        """Happy path: response has instances, cost, last_refreshed_at keys."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.experience.ops_aws.AwsOpsRepository") as MockRepo:
                inst = _mock_instance()
                cost = _mock_cost(amount_usd=5.0)
                MockRepo.return_value.get_latest_instances.return_value = [inst]
                MockRepo.return_value.get_latest_cost.return_value = cost

                client = TestClient(app, raise_server_exceptions=False)
                response = client.get("/api/experience/ops/aws-status")
            body = response.json()
            assert "instances" in body
            assert "cost" in body
            assert "last_refreshed_at" in body
        finally:
            _clear()

    def test_happy_path_instance_fields(self):
        """Happy path: instance item has all required fields."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.experience.ops_aws.AwsOpsRepository") as MockRepo:
                inst = _mock_instance()
                cost = _mock_cost(amount_usd=5.0)
                MockRepo.return_value.get_latest_instances.return_value = [inst]
                MockRepo.return_value.get_latest_cost.return_value = cost

                client = TestClient(app, raise_server_exceptions=False)
                response = client.get("/api/experience/ops/aws-status")
            item = response.json()["instances"][0]
            for field in ("instance_id", "instance_type", "state", "name", "region", "launched_at"):
                assert field in item, f"instance item missing field: {field}"
        finally:
            _clear()

    # ── Empty DB / first run ─────────────────────────────────────────────────

    def test_empty_db_returns_200(self):
        """First run with no data: returns 200."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.experience.ops_aws.AwsOpsRepository") as MockRepo:
                MockRepo.return_value.get_latest_instances.return_value = []
                MockRepo.return_value.get_latest_cost.return_value = None

                client = TestClient(app, raise_server_exceptions=False)
                response = client.get("/api/experience/ops/aws-status")
            assert response.status_code == 200
        finally:
            _clear()

    def test_empty_db_instances_empty_list(self):
        """First run: instances is empty list."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.experience.ops_aws.AwsOpsRepository") as MockRepo:
                MockRepo.return_value.get_latest_instances.return_value = []
                MockRepo.return_value.get_latest_cost.return_value = None

                client = TestClient(app, raise_server_exceptions=False)
                response = client.get("/api/experience/ops/aws-status")
            body = response.json()
            assert body["instances"] == []
            assert body["cost"] is None
            assert body["last_refreshed_at"] is None
        finally:
            _clear()

    # ── Alert level logic ────────────────────────────────────────────────────

    def test_alert_level_green_below_8(self):
        """Amount < $8 → alert_level = green."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.experience.ops_aws.AwsOpsRepository") as MockRepo:
                MockRepo.return_value.get_latest_instances.return_value = []
                MockRepo.return_value.get_latest_cost.return_value = _mock_cost(amount_usd=5.0)

                client = TestClient(app, raise_server_exceptions=False)
                response = client.get("/api/experience/ops/aws-status")
            assert response.json()["cost"]["alert_level"] == "green"
        finally:
            _clear()

    def test_alert_level_amber_between_8_and_10(self):
        """$8 <= amount < $10 → alert_level = amber."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.experience.ops_aws.AwsOpsRepository") as MockRepo:
                MockRepo.return_value.get_latest_instances.return_value = []
                MockRepo.return_value.get_latest_cost.return_value = _mock_cost(amount_usd=9.0)

                client = TestClient(app, raise_server_exceptions=False)
                response = client.get("/api/experience/ops/aws-status")
            assert response.json()["cost"]["alert_level"] == "amber"
        finally:
            _clear()

    def test_alert_level_red_at_or_above_10(self):
        """amount >= $10 → alert_level = red."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.experience.ops_aws.AwsOpsRepository") as MockRepo:
                MockRepo.return_value.get_latest_instances.return_value = []
                MockRepo.return_value.get_latest_cost.return_value = _mock_cost(amount_usd=10.0)

                client = TestClient(app, raise_server_exceptions=False)
                response = client.get("/api/experience/ops/aws-status")
            assert response.json()["cost"]["alert_level"] == "red"
        finally:
            _clear()

    def test_alert_level_amber_exactly_at_8(self):
        """amount == $8.00 → amber (boundary)."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.experience.ops_aws.AwsOpsRepository") as MockRepo:
                MockRepo.return_value.get_latest_instances.return_value = []
                MockRepo.return_value.get_latest_cost.return_value = _mock_cost(amount_usd=8.0)

                client = TestClient(app, raise_server_exceptions=False)
                response = client.get("/api/experience/ops/aws-status")
            assert response.json()["cost"]["alert_level"] == "amber"
        finally:
            _clear()

    # ── Null cost when no cost record ────────────────────────────────────────

    def test_cost_null_when_no_cost_record(self):
        """Instances present but no cost row → cost = null in response."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.experience.ops_aws.AwsOpsRepository") as MockRepo:
                inst = _mock_instance()
                MockRepo.return_value.get_latest_instances.return_value = [inst]
                MockRepo.return_value.get_latest_cost.return_value = None

                client = TestClient(app, raise_server_exceptions=False)
                response = client.get("/api/experience/ops/aws-status")
            body = response.json()
            assert body["cost"] is None
            assert len(body["instances"]) == 1
            # last_refreshed_at comes from instance snapshot_at when instances exist
            assert body["last_refreshed_at"] is not None
        finally:
            _clear()

    def test_launched_at_null_when_instance_has_no_launch_time(self):
        """Instance with launched_at=None → field is null in response."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.experience.ops_aws.AwsOpsRepository") as MockRepo:
                inst = _mock_instance(launched_at=None)
                MockRepo.return_value.get_latest_instances.return_value = [inst]
                MockRepo.return_value.get_latest_cost.return_value = None

                client = TestClient(app, raise_server_exceptions=False)
                response = client.get("/api/experience/ops/aws-status")
            assert response.json()["instances"][0]["launched_at"] is None
        finally:
            _clear()

    def test_budget_threshold_always_10(self):
        """budget_threshold_usd is always 10.0 regardless of actual cost."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.experience.ops_aws.AwsOpsRepository") as MockRepo:
                MockRepo.return_value.get_latest_instances.return_value = []
                MockRepo.return_value.get_latest_cost.return_value = _mock_cost(amount_usd=3.5)

                client = TestClient(app, raise_server_exceptions=False)
                response = client.get("/api/experience/ops/aws-status")
            assert response.json()["cost"]["budget_threshold_usd"] == 10.0
        finally:
            _clear()


# ---------------------------------------------------------------------------
# POST /api/v1/workflow/aws/refresh
# ---------------------------------------------------------------------------

class TestPostAwsRefresh:

    def test_refresh_returns_200(self):
        """POST /api/v1/workflow/aws/refresh → 200."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.v1.workflow.aws_ops.AwsOpsService") as MockSvc:
                MockSvc.return_value.fetch_and_store.return_value = {
                    "status": "ok",
                    "instances_fetched": 2,
                    "cost_fetched": True,
                    "refreshed_at": "2026-12-09T10:00:00+00:00",
                }
                client = TestClient(app, raise_server_exceptions=False)
                response = client.post("/api/v1/workflow/aws/refresh")
            assert response.status_code == 200
        finally:
            _clear()

    def test_refresh_response_shape(self):
        """POST /refresh response has status, instances_fetched, cost_fetched, refreshed_at."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.v1.workflow.aws_ops.AwsOpsService") as MockSvc:
                MockSvc.return_value.fetch_and_store.return_value = {
                    "status": "ok",
                    "instances_fetched": 2,
                    "cost_fetched": True,
                    "refreshed_at": "2026-12-09T10:00:00+00:00",
                }
                client = TestClient(app, raise_server_exceptions=False)
                response = client.post("/api/v1/workflow/aws/refresh")
            body = response.json()
            for field in ("status", "instances_fetched", "cost_fetched", "refreshed_at"):
                assert field in body, f"AwsRefreshResponse missing field: {field}"
        finally:
            _clear()

    def test_refresh_ok_status(self):
        """POST /refresh returns status='ok' when service succeeds."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.v1.workflow.aws_ops.AwsOpsService") as MockSvc:
                MockSvc.return_value.fetch_and_store.return_value = {
                    "status": "ok",
                    "instances_fetched": 3,
                    "cost_fetched": True,
                    "refreshed_at": "2026-12-09T10:00:00+00:00",
                }
                client = TestClient(app, raise_server_exceptions=False)
                response = client.post("/api/v1/workflow/aws/refresh")
            body = response.json()
            assert body["status"] == "ok"
            assert body["instances_fetched"] == 3
            assert body["cost_fetched"] is True
        finally:
            _clear()

    def test_refresh_error_status_when_service_returns_error(self):
        """POST /refresh returns status='error' when service catches AWS exception."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.v1.workflow.aws_ops.AwsOpsService") as MockSvc:
                MockSvc.return_value.fetch_and_store.return_value = {
                    "status": "error",
                    "instances_fetched": 0,
                    "cost_fetched": False,
                    "refreshed_at": "2026-12-09T10:00:00+00:00",
                }
                client = TestClient(app, raise_server_exceptions=False)
                response = client.post("/api/v1/workflow/aws/refresh")
            body = response.json()
            assert body["status"] == "error"
            assert body["instances_fetched"] == 0
            assert body["cost_fetched"] is False
        finally:
            _clear()

    def test_refresh_partial_status(self):
        """POST /refresh returns status='partial' when only one boto3 call succeeds."""
        mock_db = MagicMock()
        app.dependency_overrides[get_db] = lambda: mock_db
        app.dependency_overrides[get_current_user] = lambda: "test-user"
        try:
            with patch("rita.api.v1.workflow.aws_ops.AwsOpsService") as MockSvc:
                MockSvc.return_value.fetch_and_store.return_value = {
                    "status": "partial",
                    "instances_fetched": 2,
                    "cost_fetched": False,
                    "refreshed_at": "2026-12-09T10:00:00+00:00",
                }
                client = TestClient(app, raise_server_exceptions=False)
                response = client.post("/api/v1/workflow/aws/refresh")
            assert response.json()["status"] == "partial"
        finally:
            _clear()


# ---------------------------------------------------------------------------
# API-frontend contract verification
# ---------------------------------------------------------------------------

class TestApiFrontendContract:
    """Verify every field the JS reads from data.* exists in the Pydantic schema."""

    # Fields the JS reads from data.instances[i]
    JS_INSTANCE_FIELDS = [
        "instance_id",
        "instance_type",
        "state",
        "name",
        "region",
        "launched_at",
    ]

    # Fields the JS reads from data.cost
    JS_COST_FIELDS = [
        "current_month_usd",
        "alert_level",
    ]

    # Top-level fields the JS reads from data
    JS_STATUS_FIELDS = [
        "instances",
        "cost",
        "last_refreshed_at",
    ]

    # Fields the JS reads from the refresh response (not consumed directly but
    # the endpoint must return them)
    JS_REFRESH_FIELDS = [
        "status",
        "instances_fetched",
        "cost_fetched",
        "refreshed_at",
    ]

    def test_aws_instance_item_has_all_js_fields(self):
        """AwsInstanceItem schema contains every field the JS reads."""
        from rita.schemas.aws_ops import AwsInstanceItem
        schema_fields = AwsInstanceItem.model_fields.keys()
        for field in self.JS_INSTANCE_FIELDS:
            assert field in schema_fields, f"JS reads '{field}' but AwsInstanceItem is missing it"

    def test_aws_cost_summary_has_all_js_fields(self):
        """AwsCostSummary schema contains every field the JS reads."""
        from rita.schemas.aws_ops import AwsCostSummary
        schema_fields = AwsCostSummary.model_fields.keys()
        for field in self.JS_COST_FIELDS:
            assert field in schema_fields, f"JS reads '{field}' but AwsCostSummary is missing it"

    def test_aws_status_response_has_all_js_fields(self):
        """AwsStatusResponse schema contains every top-level field the JS reads."""
        from rita.schemas.aws_ops import AwsStatusResponse
        schema_fields = AwsStatusResponse.model_fields.keys()
        for field in self.JS_STATUS_FIELDS:
            assert field in schema_fields, f"JS reads '{field}' but AwsStatusResponse is missing it"

    def test_aws_refresh_response_has_all_js_fields(self):
        """AwsRefreshResponse schema contains every field the JS/POST response needs."""
        from rita.schemas.aws_ops import AwsRefreshResponse
        schema_fields = AwsRefreshResponse.model_fields.keys()
        for field in self.JS_REFRESH_FIELDS:
            assert field in schema_fields, f"AwsRefreshResponse missing field: {field}"

    def test_aws_cost_summary_has_budget_threshold(self):
        """AwsCostSummary also has budget_threshold_usd (read by badge render)."""
        from rita.schemas.aws_ops import AwsCostSummary
        assert "budget_threshold_usd" in AwsCostSummary.model_fields

    def test_aws_cost_summary_has_last_updated(self):
        """AwsCostSummary also has last_updated (nullable timestamp)."""
        from rita.schemas.aws_ops import AwsCostSummary
        assert "last_updated" in AwsCostSummary.model_fields

    def test_all_schema_fields_are_contract_complete(self):
        """Full field enumeration — all schema fields cross-checked."""
        from rita.schemas.aws_ops import (
            AwsInstanceItem, AwsCostSummary, AwsStatusResponse, AwsRefreshResponse
        )
        expected = {
            "AwsInstanceItem": {"instance_id", "instance_type", "state", "name", "region", "launched_at"},
            "AwsCostSummary": {"current_month_usd", "budget_threshold_usd", "alert_level", "last_updated"},
            "AwsStatusResponse": {"instances", "cost", "last_refreshed_at"},
            "AwsRefreshResponse": {"status", "instances_fetched", "cost_fetched", "refreshed_at"},
        }
        for cls_name, fields in expected.items():
            cls = locals()[cls_name]
            schema_fields = set(cls.model_fields.keys())
            missing = fields - schema_fields
            assert not missing, f"{cls_name} missing fields: {missing}"
