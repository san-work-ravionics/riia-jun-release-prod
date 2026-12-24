"""F58 — per-user and per-source isolation; Console data and uploads never mix."""
from __future__ import annotations

from datetime import date

import pytest

from rita.models.fno_upload import FnoUploadTradeModel
from rita.services.fno_import_service import FnoImportService
from rita.services.fno_trade_analytics_service import (
    AnalyticsParams, FnoTradeAnalyticsService, UploadNotFound,
)
from rita.services.fno_upload_service import FnoUploadService
from rita.services.fno_upload_service import UploadNotFound as ServiceNotFound
from tests.unit import f58_helpers as h
from tests.unit.f42_p3_helpers import fill, seed

TODAY = date(2026, 12, 24)
BASE = "/api/v1/experience/fno/trade-analysis/analytics/"


def _save(db, user_id, raw=None):
    raw = raw or h.csv_bytes(h.HEADER, h.rows())
    svc = FnoUploadService(db, today=TODAY)
    m = h.mapping(raw)
    token = svc.preview(user_id, raw, "t.csv", m).preview_token
    out = svc.commit(user_id, raw, "t.csv", m, token, "", False)
    assert out.status == "saved", out
    return out.dataset


def _console(db, user_id):
    seed(db, user_id, [fill("buy", 7, 10.0, "2026-10-05"), fill("sell", 7, 11.0, "2026-10-06")])


def test_uploads_never_reach_console_views_and_vice_versa(db_session):
    _console(db_session, "a")
    ds = _save(db_session, "a")
    svc = FnoTradeAnalyticsService(db_session, today=TODAY)
    assert svc.overtrading("a", AnalyticsParams()).activity.fills_total == 2
    assert svc.overtrading("a", AnalyticsParams(dataset_id=ds.id)).activity.fills_total == 3


def test_two_datasets_of_one_user_stay_apart(db_session):
    one = _save(db_session, "a")
    two = _save(db_session, "a", h.csv_bytes(h.HEADER, h.rows()[1:]))
    svc = FnoTradeAnalyticsService(db_session, today=TODAY)
    assert svc.overtrading("a", AnalyticsParams(dataset_id=one.id)).activity.fills_total == 3
    assert svc.overtrading("a", AnalyticsParams(dataset_id=two.id)).activity.fills_total == 2


def test_other_users_dataset_is_not_found(db_session):
    ds = _save(db_session, "a")
    svc = FnoTradeAnalyticsService(db_session, today=TODAY)
    for call in (svc.foundation, svc.overtrading, svc.rolls, svc.spot_vs_pnl):
        with pytest.raises(UploadNotFound):
            call("b", AnalyticsParams(dataset_id=ds.id))
    up = FnoUploadService(db_session, today=TODAY)
    assert up.list_datasets("b").datasets == []
    with pytest.raises(ServiceNotFound):
        up.delete("b", ds.id)
    assert db_session.query(FnoUploadTradeModel).count() == 3
    _save(db_session, "b")                  # the same file is not a duplicate for another user


def test_console_delete_leaves_uploads_and_uploads_do_not_count_as_console_data(db_session):
    _console(db_session, "a")
    ds = _save(db_session, "a")
    importer = FnoImportService(db_session)
    importer.purge("a", None)
    assert [d.id for d in FnoUploadService(db_session).list_datasets("a").datasets] == [ds.id]
    r = FnoTradeAnalyticsService(db_session, today=TODAY).overtrading("a", AnalyticsParams())
    assert r.available is False and r.reason == "no_data"
    assert importer.is_sample_data("a") is False


def test_analytics_routes_404_for_unknown_or_foreign_dataset(client, db_session):
    from unittest.mock import MagicMock

    from rita.auth import get_current_user
    from rita.main import app

    ds = _save(db_session, "a")
    u = MagicMock()
    app.dependency_overrides[get_current_user] = lambda: u
    try:
        for user_id, dataset, code in (("a", ds.id, 200), ("b", ds.id, 404), ("a", "nope", 404)):
            u.id = user_id
            for panel in ("foundation", "overtrading", "buildup", "market-turn", "margin-trap",
                          "suggestions", "spot-vs-pnl", "rolls"):
                r = client.get(f"{BASE}{panel}?dataset_id={dataset}&include_lots=false")
                assert r.status_code == code, (panel, r.text)
        u.id = "a"
        assert client.get(f"{BASE}overtrading?dataset_id={ds.id}&underlying=BANKNIFTY").status_code == 422
    finally:
        app.dependency_overrides.pop(get_current_user, None)
