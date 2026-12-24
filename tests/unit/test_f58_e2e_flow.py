"""F58 — end to end over HTTP: inspect -> preview -> save -> list -> analytics -> delete (synthetic rows).

Covers a symbol-column CSV and a split-column .xlsx with a non-NIFTY underlying, checks that the
Console analytics are unchanged by uploads, and that every response field trade-upload.js reads exists.
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from rita.limiter import limiter
from tests.unit import f58_helpers as h
from tests.unit.f42_p3_helpers import fill, seed

UP = "/api/v1/workflow/fno/trade-uploads"
LIST = "/api/experience/fno/trade-analysis/uploads"
AN = "/api/v1/experience/fno/trade-analysis/analytics/"
PANELS = ("foundation", "overtrading", "buildup", "market-turn", "margin-trap", "suggestions",
          "spot-vs-pnl", "rolls")


def _symbol_sheet():
    return h.csv_bytes(h.HEADER, h.rows()), "mine.csv", "NIFTY", "2026-10"


def _split_sheet():
    header = ["Underlying", "Expiry", "Strike", "Type", "Date", "Time", "Side", "Qty", "Price"]
    rows = []
    for day, sell in (("13/01/2025", 12), ("14/01/2025", 8), ("15/01/2025", 14)):
        rows.append(["ABCLTD", "28/01/2025", 1000, "CE", day, "09:31:00", "Buy", 100, 10])
        rows.append(["ABCLTD", "28/01/2025", 1000, "CE", day, "10:00:00", "Sell", 100, sell])
    return h.xlsx_bytes({"Trades": [header, *rows]}), "mine.xlsx", "ABCLTD", "2025-01"


@pytest.fixture()
def user(client, monkeypatch):
    from rita.auth import get_current_user
    from rita.main import app

    u = MagicMock()
    u.id = "u-e2e"
    app.dependency_overrides[get_current_user] = lambda: u
    monkeypatch.setattr(limiter, "enabled", False)
    yield u
    app.dependency_overrides.pop(get_current_user, None)


def _analytics(client, **params):
    out = {}
    for panel in PANELS:
        r = client.get(AN + panel, params={"include_lots": "false", **params})
        assert r.status_code == 200, (panel, r.text)
        out[panel] = r.json()
    return out


def _upload(client, raw, name):
    file = {"file": (name, raw, "application/octet-stream")}

    r = client.post(UP + "/inspect", files=file)
    assert r.status_code == 200, r.text
    ins = r.json()
    # fields read by trade-upload.js _applyInspect / _renderMap / _renderDates
    assert {"file_name", "sheets", "sheet", "header_row", "columns", "guess", "date_analysis",
            "side_values", "row_order_guess", "limits"} <= set(ins)
    assert {"index", "header", "samples"} <= set(ins["columns"][0])
    assert {"columns", "side_values", "contract_mode", "side_mode"} <= set(ins["guess"])
    assert "max_file_bytes" in ins["limits"]
    assert {"status", "examples"} <= set(ins["date_analysis"]["trade_date"])
    mapping = json.dumps({**ins["guess"], "quantity_unit": "units"})

    r = client.post(UP + "/preview", files=file, data={"mapping": mapping})
    assert r.status_code == 200, r.text
    pre = r.json()
    assert pre["ok"] is True, pre["blockers"]
    assert {"preview_token", "counts", "rows", "errors", "errors_truncated", "warnings", "blockers",
            "date_from", "date_to", "underlyings", "lot_keys_needed", "limitations", "date_analysis",
            "side_values", "row_order"} <= set(pre)
    assert {"readable", "rejected"} <= set(pre["counts"])
    assert {"row", "symbol", "expiry_date", "expiry_ym", "trade_date", "trade_time", "trade_type",
            "quantity", "price", "charges"} <= set(pre["rows"][0])
    assert all({"code", "message"} <= set(x) for x in pre["limitations"])

    r = client.post(UP, files=file, data={"mapping": mapping, "preview_token": pre["preview_token"],
                                          "name": name, "accept_rejected": "false"})
    assert r.status_code == 200, r.text
    saved = r.json()
    assert {"status", "message", "dataset"} <= set(saved)
    assert saved["status"] == "saved", saved
    return pre, saved["dataset"]


@pytest.mark.parametrize("sheet", [_symbol_sheet, _split_sheet], ids=["symbol_csv", "split_xlsx"])
def test_upload_to_delete_leaves_console_analytics_unchanged(client, db_session, user, sheet):
    seed(db_session, user.id, [fill("buy", 7, 10.0, "2026-10-05"), fill("sell", 7, 11.0, "2026-10-06")])
    console = _analytics(client)
    assert console["overtrading"]["activity"]["fills_total"] == 2
    raw, name, underlying, month = sheet()

    pre, ds = _upload(client, raw, name)
    assert pre["underlyings"] == [underlying]

    listed = client.get(LIST).json()
    assert {"datasets", "limits"} <= set(listed)
    assert listed["datasets"] == [ds]
    # fields read from a dataset by trade-upload.js and trade-analysis.js
    for key in ("id", "name", "file_name", "rows_saved", "date_from", "date_to", "limitations",
                "underlyings", "expiry_months"):
        assert ds[key] is not None, key
    assert ds["underlyings"] == [underlying] and ds["expiry_months"] == [month]

    out = _analytics(client, dataset_id=ds["id"])
    for panel, data in out.items():
        assert data["available"] is True, (panel, data.get("reason"))
    assert out["overtrading"]["activity"]["fills_total"] == ds["rows_saved"] == pre["counts"]["readable"]
    assert out["margin-trap"]["cash"] is None
    assert out["overtrading"]["charges"]["available"] is False
    assert _analytics(client, dataset_id=ds["id"], underlying=underlying)["overtrading"]["available"] is True
    assert _analytics(client) == console                       # with an upload saved

    r = client.delete(f"{UP}/{ds['id']}", params={"confirm": "true"})
    assert r.status_code == 200 and r.json()["deleted"] == {"sets": 1, "trades": ds["rows_saved"]}
    assert client.get(LIST).json()["datasets"] == []
    for panel in PANELS:
        assert client.get(AN + panel, params={"dataset_id": ds["id"]}).status_code == 404, panel
    assert _analytics(client) == console                       # after the delete


def test_charges_missing_on_one_row_are_not_used(client, user):
    rows = [r + [c] for r, c in zip(h.rows(), (5, "", 5))]
    _, ds = _upload(client, h.csv_bytes(h.HEADER + ["Charges"], rows), "part.csv")
    assert ds["has_charges"] is False and "no_charges" in {x["code"] for x in ds["limitations"]}
    charges = _analytics(client, dataset_id=ds["id"])["overtrading"]["charges"]
    assert charges["available"] is False and charges["reason"] == "no_charges"
