"""Unit tests for the FnO study put hedge (services/fno_study_service.py)."""
from __future__ import annotations

from collections import namedtuple
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from rita.api.experience import fno_study as route
from rita.config import get_settings
from rita.models.nse_option_bhav import NseOptionBhavModel
from rita.repositories.nse_option_bhav import NseOptionBhavRepository
from rita.services.fno_study_service import build_study, quarterly_var, usable_price
from rita.services.hedge_strikes import one_month_sigma_pct

Row = namedtuple("Row", "strike open close settle_price")

_LOOKBACK = 504


def _weekdays(start: date, end: date) -> list[date]:
    out = []
    while start <= end:
        if start.weekday() < 5:
            out.append(start)
        start += timedelta(days=1)
    return out


def _closes(end: date = date(2025, 6, 30)) -> dict[date, float]:
    return {d: 1000.0 + (i % 100) for i, d in enumerate(_weekdays(date(2023, 1, 2), end))}


def _expiry(year: int, month: int) -> date:
    return date(year, month, 25 if date(year, month, 25).weekday() < 5 else 27)


class FakeBhav:
    """Every trading date lists the next four monthly expiries, PE strikes 500..1100."""

    def __init__(self, dates: list[date], row=lambda on, strike: Row(strike, 10.0, 12.0, 11.0)):
        self.dates, self.row = dates, row
        self.expiry_of = _expiry

    def latest_date(self, underlying):
        return self.dates[-1] if self.dates else None

    def date_on_or_before(self, underlying, on):
        return max((d for d in self.dates if d <= on), default=None)

    def expiry_oi_on(self, underlying, on):
        if on not in self.dates:
            return {}
        months = [divmod(on.year * 12 + on.month - 1 + k, 12) for k in range(4)]
        return {e: 100 for y, m in months if (e := self.expiry_of(y, m + 1)) >= on}

    def options_on(self, underlying, on, expiry, option_type):
        if expiry not in self.expiry_oi_on(underlying, on):
            return []
        return [self.row(on, s) for s in range(500, 1101, 25)]


def _study(closes=None, bhav=None):
    closes = closes or _closes()
    bhav = bhav if bhav is not None else FakeBhav(sorted(closes))
    return build_study("NIFTY", closes, bhav, _LOOKBACK, today=max(closes))


def test_monthly_roll_buys_third_month_after_near_expiry():
    contracts = _study().contracts
    assert [c.month_label for c in contracts[:3]] == ["Mar'25", "Apr'25", "May'25"]
    assert contracts[0].buy_date == "2025-01-01"
    assert contracts[1].buy_date == "2025-01-28"  # first day after the 27 Jan expiry
    assert contracts[0].expiry_date == contracts[0].sell_date == "2025-03-25"
    assert contracts[0].status == "closed"
    assert contracts[-1].status == "open"
    assert len({c.month_label for c in contracts}) == len(contracts)


def test_strike_premium_and_hedged_pnl_at_expiry():
    c = _study().contracts[0]
    target = c.buy_spot * (1 - c.sigma_pct / 100)
    assert abs(c.put_strike - target) <= 12.5
    assert (c.put_premium, c.put_price_source) == (12.0, "traded")
    assert c.put_value == max(c.put_strike - c.sell_spot, 0)
    assert c.call_value == max(c.sell_spot - c.call_strike, 0)
    assert c.hedged_pnl == round(c.pnl + (c.put_value - 12.0) + (12.0 - c.call_value), 2)
    assert c.buy_price == round(c.buy_spot * 1.011, 2)


def test_put_value_is_intrinsic_when_index_falls_below_strike():
    closes = _closes()
    closes[date(2025, 3, 25)] = 600.0
    c = _study(closes).contracts[0]
    assert c.put_value == c.put_strike - 600.0 > 0


def test_sigma_uses_only_closes_before_the_buy_date():
    closes = _closes()
    before = _study(closes).contracts[0].sigma_pct
    shocked = {d: (v * 3 if d >= date(2025, 1, 1) else v) for d, v in closes.items()}
    assert _study(shocked).contracts[0].sigma_pct == before


def test_short_history_means_no_sigma_and_no_hedge():
    closes = {d: v for d, v in _closes().items() if d >= date(2024, 10, 1)}
    c = _study(closes).contracts[0]
    assert c.sigma_pct is None and c.put_strike is None and c.hedged_pnl is None
    assert c.pnl is not None


def test_price_rule_traded_then_settlement_then_none():
    assert usable_price(Row(1, 5.0, 6.0, 7.0)) == (6.0, "traded")
    assert usable_price(Row(1, 0.0, 6.0, 7.0)) == (7.0, "settlement")
    assert usable_price(Row(1, 0.0, 6.0, 0.0)) is None


def test_unpriced_strikes_are_skipped():
    closes = _closes()
    bhav = FakeBhav(sorted(closes), lambda on, s: Row(s, 0.0, 9.0, 0.0 if s > 700 else 3.0))
    c = _study(closes, bhav).contracts[0]
    assert (c.put_strike, c.put_premium, c.put_price_source) == (700, 3.0, "settlement")


def test_no_option_data_keeps_futures_and_leaves_hedge_null():
    study = _study(bhav=FakeBhav([]))
    first = study.contracts[0]
    assert first.expiry_date is None and first.sell_date == "2025-03-31"
    assert all(c.hedged_pnl is None and c.put_premium is None for c in study.contracts)
    assert study.hedge_effect_pts is None and study.hedged_contracts == 0
    assert all(q.hedged_pnl is None for q in study.quarters)
    assert all(p.hedged_pnl is None for p in study.cumulative_pnl)
    # The running month is not closed just because it is the last month with data.
    assert [c.status for c in study.contracts if c.month_label == "Jun'25"] == ["open"]


def test_one_missing_price_nulls_quarter_and_cumulative_from_there():
    closes = _closes()

    def row(on, strike):
        return Row(strike, 0.0, 0.0, 0.0) if on == date(2025, 1, 28) else Row(strike, 1.0, 2.0, 2.0)

    study = _study(closes, FakeBhav(sorted(closes), row))
    march, april, may = study.contracts[:3]
    assert march.hedged_pnl is not None and april.hedged_pnl is None and may.hedged_pnl is not None
    assert [p.hedged_pnl is None for p in study.cumulative_pnl[:3]] == [False, True, True]
    assert next(q for q in study.quarters if q.quarter == "Q2'25").hedged_pnl is None
    priced = [c for c in study.contracts if c.hedged_pnl is not None]
    assert study.hedged_contracts == len(priced) == study.total_contracts - 1
    assert study.hedge_effect_pts == round(sum(c.hedged_pnl - c.pnl for c in priced), 2)


def test_open_contract_marked_on_latest_bhav_date():
    closes = _closes()
    study = _study(closes)
    c = study.contracts[-1]
    assert c.status == "open" and c.sell_date is None
    assert c.put_mark_date == str(max(closes)) and c.put_value == 12.0
    assert c.hedged_pnl == round(c.pnl + 12.0 - c.put_premium, 2)


def test_expiry_moved_after_purchase_uses_the_later_listing():
    closes = _closes()

    class Moved(FakeBhav):
        def expiry_oi_on(self, underlying, on):
            def moved(y, m):
                if (y, m) == (2025, 3) and on >= date(2025, 2, 1):
                    return date(2025, 3, 20)
                return _expiry(y, m)

            self.expiry_of = moved
            return super().expiry_oi_on(underlying, on)

    c = _study(closes, Moved(sorted(closes))).contracts[0]
    assert c.expiry_date == c.sell_date == "2025-03-20"
    assert c.put_premium == 12.0  # bought under the date listed on the buy day


def test_holiday_weekly_after_the_monthly_is_not_taken_as_expiry():
    closes = _closes()

    class Weekly(FakeBhav):
        def expiry_oi_on(self, underlying, on):
            listed = super().expiry_oi_on(underlying, on)
            if date(2025, 3, 3) <= on <= date(2025, 3, 31):
                listed[date(2025, 3, 31)] = 5
            return listed

    c = _study(closes, Weekly(sorted(closes))).contracts[0]
    assert c.expiry_date == c.sell_date == "2025-03-25"


def test_expiry_day_close_closes_the_contract():
    closes = _closes(end=date(2025, 3, 25))
    assert _study(closes).contracts[0].status == "closed"
    closes = _closes(end=date(2025, 3, 24))
    assert _study(closes).contracts[0].status == "open"


def test_quarterly_var_needs_a_quarter_of_returns():
    assert quarterly_var([100.0] * 125, _LOOKBACK) == (None, None)
    assert quarterly_var([100.0] * 126, _LOOKBACK) == (0.0, 0.0)


def test_repository_per_date_reads():
    engine = create_engine("sqlite://")
    NseOptionBhavModel.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    base = dict(open=1.0, high=1.0, low=1.0, close=2.0, settle_price=3.0, oi=0, underlying="NIFTY")
    for on, expiry, kind in [
        (date(2025, 1, 1), date(2025, 3, 27), "PE"),
        (date(2025, 1, 1), date(2025, 3, 27), "CE"),
        (date(2025, 1, 2), date(2025, 1, 30), "PE"),
    ]:
        db.add(NseOptionBhavModel(date=on, expiry=expiry, option_type=kind, strike=100, **base))
    db.commit()
    repo = NseOptionBhavRepository(db)
    assert repo.latest_date("NIFTY") == date(2025, 1, 2)
    assert repo.latest_date("BANKNIFTY") is None
    assert repo.date_on_or_before("NIFTY", date(2025, 1, 1)) == date(2025, 1, 1)
    assert repo.expiry_oi_on("NIFTY", date(2025, 1, 1)) == {date(2025, 3, 27): 0}
    rows = repo.options_on("NIFTY", date(2025, 1, 1), date(2025, 3, 27), "PE")
    assert [(r.strike, r.close) for r in rows] == [(100, 2.0)]
    db.close()


# ── Gap tests (review of 2026-12-16) ─────────────────────────────────────────


def test_month_labels_and_quarters_roll_over_the_year():
    study = _study(_closes(end=date(2026, 6, 30)))
    labels = [c.month_label for c in study.contracts]
    assert labels[9:12] == ["Dec'25", "Jan'26", "Feb'26"]
    quarters = [q.quarter for q in study.quarters]
    assert quarters == sorted(quarters, key=lambda q: (q[-2:], q[1]))
    assert quarters.index("Q4'25") < quarters.index("Q1'26")


def test_open_contract_without_its_strike_on_the_mark_date_is_not_valued():
    closes = _closes()
    last = max(closes)

    def row(on, strike):
        return Row(strike, 0.0, 0.0, 0.0) if on == last else Row(strike, 10.0, 12.0, 11.0)

    c = _study(closes, FakeBhav(sorted(closes), row)).contracts[-1]
    assert c.status == "open" and c.put_premium == 12.0
    assert c.put_value is None and c.put_mark_date is None and c.hedged_pnl is None


def test_option_data_ending_before_the_buy_date_gives_no_hedge():
    closes = _closes()
    bhav = FakeBhav([d for d in sorted(closes) if d <= date(2025, 4, 15)])
    last = _study(closes, bhav).contracts[-1]
    assert last.put_premium is None and last.put_value is None and last.hedged_pnl is None


def test_open_contract_marked_on_expiry_day_does_not_use_the_index_as_put_price():
    """Option data one day ahead of the index closes, latest bhav date = expiry day."""
    closes = _closes(end=date(2025, 3, 24))
    expiry = _expiry(2025, 3)

    def row(on, strike):
        if on == expiry:
            return Row(strike, 0.0, 0.05, 1050.0)
        return Row(strike, 10.0, 12.0, 11.0)

    bhav = FakeBhav(sorted(closes) + [expiry], row)
    c = _study(closes, bhav).contracts[0]
    assert c.status == "open"
    assert c.put_value is None or c.put_value < 100


def test_route_skips_an_instrument_without_index_history(monkeypatch):
    closes = _closes()

    def load(symbol):
        if symbol == "BANKNIFTY":
            raise FileNotFoundError(symbol)
        return pd.DataFrame({"Close": list(closes.values())}, index=pd.to_datetime(list(closes)))

    monkeypatch.setattr(route, "load_instrument_data", load)
    monkeypatch.setattr(route, "NseOptionBhavRepository", lambda db: FakeBhav(sorted(closes)))
    response = route.get_fno_study(db=None, settings=get_settings())
    assert [s.instrument for s in response.studies] == ["NIFTY"]
    assert response.studies[0].hedged_contracts > 0


def test_sigma_lookback_is_configured():
    assert get_settings().fno_study.sigma_lookback == 504


def test_both_strikes_follow_the_hedge_workflow_rule():
    c = _study().contracts[0]
    assert c.sigma_pct == round(one_month_sigma_pct(c.ann_vol_pct), 2)
    assert abs(c.put_strike - c.buy_spot * (1 - c.sigma_pct / 100)) <= 12.5
    assert abs(c.call_strike - c.buy_spot * (1 + c.sigma_pct / 100)) <= 12.5
