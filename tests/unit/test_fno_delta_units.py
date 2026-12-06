"""Delta-equivalent units from Zerodha legs (services/fno_delta_units.py) and the position-value fallback."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace as NS

import pytest

from rita.services.fno_delta_units import bsm_delta, delta_units, kite_delta_units
from rita.services.position_value_service import PositionValueService

TODAY = date(2026, 12, 6)
SPOT, VOL = 64000.0, 15.0
ROWS = [
    {"exchange": "NFO", "tradingsymbol": "BANKNIFTY26DECFUT", "quantity": 30},
    {"exchange": "NFO", "tradingsymbol": "BANKNIFTY26DEC63000PE", "quantity": 60, "product": "NRML"},
    {"exchange": "NFO", "tradingsymbol": "BANKNIFTY26DEC63000PE", "quantity": -30, "product": "MIS"},
    {"exchange": "NFO", "tradingsymbol": "NIFTY26DECFUT", "quantity": 75},          # other underlying
    {"exchange": "NFO", "tradingsymbol": "BANKNIFTY26DEC66000CE", "quantity": 0},   # closed today
    {"exchange": "NSE", "tradingsymbol": "SBIN", "quantity": 10},                   # equity, ignored
]
MASTER = {"BANKNIFTY26DEC63000PE": {"name": "BANKNIFTY", "instrument_type": "PE", "strike": 63000,
                                    "expiry": "2026-12-29"}}


def test_bsm_delta_signs_and_expiry_step():
    assert 0 < bsm_delta("CE", 100, 100, 0.1, 0.2) < 1
    assert -1 < bsm_delta("PE", 100, 100, 0.1, 0.2) < 0
    assert bsm_delta("CE", 110, 100, 0, 0.2) == 1.0 and bsm_delta("CE", 90, 100, 0, 0.2) == 0.0
    assert bsm_delta("PE", 90, 100, 0, 0.2) == -1.0 and bsm_delta("PE", 110, 100, 0, 0.2) == 0.0


def test_units_are_signed_qty_times_delta_rows_merged():
    du = delta_units(ROWS, "BANKNIFTY", SPOT, VOL, TODAY, MASTER)
    pe = bsm_delta("PE", SPOT, 63000, 23 / 365, 0.15)
    assert du.futures == 1 and du.options == 1
    assert du.units == pytest.approx(30 + 30 * pe, abs=0.01)     # NRML 60 + MIS −30 = 30 puts
    assert "delta-equivalent units from Zerodha" in du.detail


def test_no_open_leg_gives_none():
    assert delta_units(ROWS, "SBIN", 800, 20, TODAY) is None
    assert delta_units([], "BANKNIFTY", SPOT, VOL, TODAY) is None


def test_kite_failures_never_raise():
    down = NS(positions=lambda: NS(ok=False, data=None))
    assert kite_delta_units(down, "BANKNIFTY", SPOT, VOL, TODAY) is None
    boom = NS(positions=lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert kite_delta_units(boom, "BANKNIFTY", SPOT, VOL, TODAY) is None
    ok = NS(positions=lambda: NS(ok=True, data={"net": ROWS}),
            instruments_nfo=lambda names=None: NS(ok=False, data=None))
    assert kite_delta_units(ok, "BANKNIFTY", SPOT, VOL, TODAY).futures == 1


class _Market:
    def __init__(self, closes):
        self._c = closes

    def find_latest(self, iid):
        d, c = self._c[-1]
        return NS(date=d, close=c)

    def find_closes(self, iid, start, end):
        return [(d, c) for d, c in self._c if start <= d <= end]

    def find_recent_closes(self, iid, n):
        return [c for _, c in self._c[-n:]]


def _service(lookup):
    from datetime import timedelta
    closes, d, px = [], date(2025, 12, 1), 50000.0
    while d <= date(2026, 12, 4):
        if d.weekday() < 5:
            px *= 1.0004 if d.day % 3 else 0.9993
            closes.append((d, round(px, 2)))
        d += timedelta(days=1)
    svc = PositionValueService.__new__(PositionValueService)
    svc._market = _Market(closes)
    svc._units_lookup = lookup
    return svc


def test_position_value_falls_back_to_zerodha_units():
    from rita.services.fno_delta_units import DeltaUnits
    svc = _service(lambda iid, spot, vol: DeltaUnits(units=12.5, futures=1, options=0, detail="12.5 units"))
    it = svc._compute("BANKNIFTY", [], 12, None)
    assert it.status == "ok" and it.units_source == "kite_delta" and it.shares == 12.5
    assert it.last_value == pytest.approx(12.5 * it.last_close, abs=0.01)


def test_position_value_keeps_its_message_without_zerodha():
    def broken(iid, spot, vol):
        raise RuntimeError("KITE_GATEWAY_KEY environment variable is not set")
    assert _service(broken)._compute("BANKNIFTY", [], 12, None).status == "no_holding"
    assert _service(lambda *a: None)._compute("BANKNIFTY", [{"instrument_id": "BANKNIFTY"}], 12, None).status \
        == "no_shares"
    it = _service(None)._compute("BANKNIFTY", [{"instrument_id": "BANKNIFTY", "shares": 3}], 12, None)
    assert it.status == "ok" and it.units_source == "holding" and it.shares == 3
