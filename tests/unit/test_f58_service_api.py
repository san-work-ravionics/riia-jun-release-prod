"""F58 — upload routes: inspect / preview / save / list / delete, refusals and limits."""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from rita.config import get_settings
from rita.limiter import limiter
from rita.schemas import fno_trade_upload as S
from tests.unit import f58_helpers as h

UP = "/api/v1/workflow/fno/trade-uploads"
LIST = "/api/experience/fno/trade-analysis/uploads"
CSV = h.csv_bytes(h.HEADER, h.rows())


@pytest.fixture()
def user(client, monkeypatch):
    from rita.auth import get_current_user
    from rita.main import app

    u = MagicMock()
    u.id = "u-api"
    app.dependency_overrides[get_current_user] = lambda: u
    monkeypatch.setattr(limiter, "enabled", False)
    yield u
    app.dependency_overrides.pop(get_current_user, None)


def _file(raw=CSV, name="t.csv"):
    return {"file": (name, raw, "application/octet-stream")}


def _mapping(raw=CSV, name="t.csv", **kw) -> str:
    return h.mapping(raw, name, **kw).model_dump_json()


def _preview(client, raw=CSV, mapping=None):
    return client.post(UP + "/preview", files=_file(raw), data={"mapping": mapping or _mapping(raw)})


def _save(client, raw=CSV, mapping=None, token=None, **data):
    mapping = mapping or _mapping(raw)
    token = token or _preview(client, raw, mapping).json()["preview_token"]
    return client.post(UP, files=_file(raw), data={"mapping": mapping, "preview_token": token, **data})


def test_requires_auth(client):
    assert client.post(UP + "/inspect", files=_file()).status_code == 401
    assert client.post(UP + "/preview", files=_file(), data={"mapping": "{}"}).status_code == 401
    assert client.post(UP, files=_file(), data={"mapping": "{}", "preview_token": "x"}).status_code == 401
    assert client.delete(UP + "/x?confirm=true").status_code == 401
    assert client.get(LIST).status_code == 401


def test_inspect_preview_save_list_delete(client, user):
    r = client.post(UP + "/inspect", files=_file())
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == set(S.InspectResponse.model_fields)
    assert body["sheets"] == ["csv"] and body["header_row"] == 1
    assert body["columns"][0] == {"index": 0, "header": "Scrip", "samples": [h.SYM] * 3}
    assert body["guess"]["quantity_unit"] is None
    assert body["limits"]["max_datasets"] == 5
    m = json.dumps({**body["guess"], "quantity_unit": "units"})

    p = _preview(client, mapping=m).json()
    assert p["ok"] is True and p["blockers"] == [] and len(p["preview_token"]) == 64
    assert p["counts"] == {"total": 3, "readable": 3, "rejected": 0, "not_analysed": 0,
                           "exact_duplicates": 0}
    assert p["date_from"] == "2026-10-01" and p["underlyings"] == ["NIFTY"]
    assert {"no_pnl_sheet", "no_cash", "no_charges", "no_spot_history", "no_lot_sizes",
            "history_starts", "no_expiry_day", "live_kite_unavailable"} <= {
        x["code"] for x in p["limitations"]}
    assert p["rows"][0]["trade_time"] == "09:31:00"
    assert client.get(LIST).json()["datasets"] == []            # preview saves nothing

    s = _save(client, mapping=m, token=p["preview_token"], name="My sheet").json()
    assert s["status"] == "saved", s
    ds = s["dataset"]
    assert ds["name"] == "My sheet" and ds["rows_saved"] == 3 and ds["expiry_months"] == ["2026-10"]
    assert ds["has_time"] is True and ds["has_charges"] is False and ds["has_lot_sizes"] is False
    listed = client.get(LIST).json()
    assert listed["datasets"] == [ds] and listed["max_datasets"] == 5

    assert client.delete(f"{UP}/{ds['id']}").status_code == 422
    d = client.delete(f"{UP}/{ds['id']}?confirm=true").json()
    assert d == {"deleted": {"sets": 1, "trades": 3}}
    assert client.delete(f"{UP}/{ds['id']}?confirm=true").status_code == 404
    assert client.get(LIST).json()["datasets"] == []


def test_refusals_are_200_and_save_nothing(client, user, monkeypatch):
    r = _save(client, token="0" * 64)
    assert r.status_code == 200 and r.json()["reason"] == "token_mismatch" and r.json()["dataset"] is None
    token = _preview(client).json()["preview_token"]
    other = _mapping(row_order="newest_first")
    assert _save(client, mapping=other, token=token).json()["reason"] == "token_mismatch"

    blocked = _mapping(quantity_unit=None)
    assert _save(client, mapping=blocked).json()["reason"] == "blocked_mapping"

    junk = h.csv_bytes(h.HEADER, [["junk", "13/10/2026", "", "Buy", 1, 1]])
    assert _save(client, junk).json()["reason"] == "no_readable_rows"

    partial = h.csv_bytes(h.HEADER, h.rows() + [["junk", "13/10/2026", "", "Buy", 1, 1]])
    assert _save(client, partial).json()["reason"] == "rejected_rows_not_accepted"
    assert client.get(LIST).json()["datasets"] == []
    ok = _save(client, partial, accept_rejected="true").json()
    assert ok["status"] == "saved" and ok["dataset"]["rows_rejected"] == 1
    assert _save(client, partial, accept_rejected="true").json()["reason"] == "duplicate_file"

    monkeypatch.setattr(get_settings().trade_analysis, "upload_max_datasets", 1)
    assert _save(client).json()["reason"] == "dataset_limit"


def test_transport_errors(client, user, monkeypatch):
    assert client.post(UP + "/inspect", files=_file(name="t.pdf")).status_code == 415
    assert client.post(UP + "/inspect", files=_file(b"PK\x03\x04zz", "t.csv")).status_code == 415
    assert client.post(UP + "/inspect", files=_file(b"plain", "t.xlsx")).status_code == 415
    r = client.post(UP + "/inspect", files=_file(b"PKbroken", "t.xlsx"))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unreadable"
    r = client.post(UP + "/preview", files=_file(), data={"mapping": '{"nope": 1}'})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "bad_mapping"
    monkeypatch.setattr(get_settings().trade_analysis, "upload_max_file_bytes", 50)
    assert client.post(UP + "/inspect", files=_file()).status_code == 413
    assert client.post(UP + "/inspect", files=_file(b"x" * 200_000)).status_code == 413


def test_rate_limit(client, user, monkeypatch):
    monkeypatch.setattr(limiter, "enabled", True)
    monkeypatch.setattr(get_settings().trade_analysis, "upload_rate_limit", "2/minute")
    limiter.reset()
    codes = [client.post(UP + "/inspect", files=_file()).status_code for _ in range(3)]
    limiter.reset()
    assert codes == [200, 200, 429]
