"""FnO rolling futures study with a put + call hedge (pure calculation, no I/O).

Each month the third-month future is bought (spot x 1.011), a put is bought and a
call is sold, all with the same expiry, and held to it. Strikes follow the Hedge
Advisor rule (services/hedge_strikes.py): 1-month 1 sigma below / above spot.
Option prices come from the bhav data passed in; a missing price stays missing.
"""
from __future__ import annotations

import calendar
import statistics
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date
from typing import Any, Protocol, Sequence

from rita.services.hedge_strikes import VOL_WINDOW, one_month_sigma_pct, realised_vol_pct
from rita.schemas.fno_study import (
    CumulativePoint,
    FuturesContract,
    InstrumentStudy,
    QuarterSummary,
)

START_DATE = date(2025, 1, 1)
BASIS_PREMIUM = 0.011  # third-month future over spot
HORIZON_DAYS = 63  # one quarter of trading days
_MONTHLY_FROM_DAY = 20  # a monthly expiry never falls earlier in its month
_PROBE_DAY = 12  # about two weeks before expiry


class OptionLookup(Protocol):
    """Option bhav reads used by the study (see NseOptionBhavRepository)."""

    def latest_date(self, underlying: str) -> date | None: ...

    def date_on_or_before(self, underlying: str, on: date) -> date | None: ...

    def expiry_oi_on(self, underlying: str, on: date) -> dict[date, int]: ...

    def options_on(
        self, underlying: str, on: date, expiry: date, option_type: str
    ) -> list[Any]: ...


def quarterly_var(closes: Sequence[float], lookback: int) -> tuple[float | None, float | None]:
    """1-sigma of the last `lookback` rolling 63-day % returns, and how often it was breached."""
    tail = closes[-(lookback + HORIZON_DAYS):]
    returns = [
        (tail[i] - tail[i - HORIZON_DAYS]) / tail[i - HORIZON_DAYS] * 100
        for i in range(HORIZON_DAYS, len(tail))
    ]
    if len(returns) < HORIZON_DAYS:
        return None, None
    sigma = round(statistics.stdev(returns), 2)
    breaches = sum(1 for r in returns if r < -sigma)
    return sigma, round(breaches / len(returns) * 100, 1)


def usable_price(row: Any) -> tuple[float, str] | None:
    """Close if the option traded that day, else settlement price, else nothing."""
    if (row.open or 0) > 0 and (row.close or 0) > 0:
        return float(row.close), "traded"
    if (row.settle_price or 0) > 0:
        return float(row.settle_price), "settlement"
    return None


def _add_months(year: int, month: int, n: int) -> tuple[int, int]:
    idx = year * 12 + (month - 1) + n
    return idx // 12, idx % 12 + 1


def _quarter_label(d: date) -> str:
    return f"Q{(d.month - 1) // 3 + 1}'{str(d.year)[-2:]}"


def _monthly_expiry(expiry_oi: dict[date, int], year: int, month: int) -> date | None:
    """The monthly expiry of a contract month among the expiries listed on one date.

    Not simply the latest one: a weekly moved back by a holiday on the 1st can fall
    after the monthly (NIFTY 30 Apr 2025 vs monthly 24 Apr). The monthly is the one
    in the last part of the month with the most open interest.
    """
    listed = [e for e in expiry_oi if (e.year, e.month) == (year, month)]
    late = [e for e in listed if e.day >= _MONTHLY_FROM_DAY]
    return max(late or listed, key=lambda e: (expiry_oi[e], e), default=None)


def _settlement_expiry(bhav: OptionLookup, underlying: str, year: int, month: int) -> date | None:
    """Monthly expiry of a contract month as last listed.

    NSE moved expiry weekdays in 2025, so the date listed months earlier can differ:
    read it from the rows about two weeks before expiry (or the latest rows before that).
    """
    probe = bhav.date_on_or_before(underlying, date(year, month, _PROBE_DAY))
    if probe is None:
        return None
    return _monthly_expiry(bhav.expiry_oi_on(underlying, probe), year, month)


def _expiry_and_sell_date(
    bhav: OptionLookup, underlying: str, year: int, month: int, dates: list[date]
) -> tuple[date | None, date | None]:
    """(listed expiry, day the position is closed). The second is None while still open.

    Without option data for the month the future is closed on the month's last trading
    day and no expiry is reported.
    """
    expiry = _settlement_expiry(bhav, underlying, year, month)
    month_end = date(year, month, calendar.monthrange(year, month)[1])
    cutoff = expiry or month_end
    complete = dates[-1] >= cutoff if expiry else dates[-1] > month_end
    if not complete:
        return expiry, None
    i = bisect_right(dates, cutoff)
    return expiry, dates[i - 1] if i else None


_LEGS = (("put", "PE", -1), ("call", "CE", 1))  # (field prefix, option type, side of spot)


def _open_leg(
    contract: FuturesContract,
    bhav: OptionLookup,
    underlying: str,
    buy_date: date,
    expiry: date,
    leg: str,
    option_type: str,
    side: int,
) -> None:
    """Strike nearest 1 sigma from spot, and its premium, from the rows of the buy date."""
    target = contract.buy_spot * (1 + side * contract.sigma_pct / 100)
    priced = [
        (row.strike, price)
        for row in bhav.options_on(underlying, buy_date, expiry, option_type)
        if (price := usable_price(row)) is not None
    ]
    if not priced:
        return
    strike, (premium, source) = min(priced, key=lambda p: (abs(p[0] - target), p[0]))
    setattr(contract, f"{leg}_strike", int(strike))
    setattr(contract, f"{leg}_premium", round(premium, 2))
    setattr(contract, f"{leg}_price_source", source)


def _value_leg(
    contract: FuturesContract,
    bhav: OptionLookup,
    underlying: str,
    leg: str,
    option_type: str,
    side: int,
) -> None:
    """Intrinsic value at expiry, or the latest listed price while the contract is open."""
    strike = getattr(contract, f"{leg}_strike")
    if strike is None:
        return
    if contract.status == "closed":
        setattr(contract, f"{leg}_value", round(max(side * (contract.sell_spot - strike), 0.0), 2))
        return
    mark_date = bhav.latest_date(underlying)
    if mark_date is None or str(mark_date) < contract.buy_date:
        return
    expiry = date.fromisoformat(contract.expiry_date)
    for row in bhav.options_on(underlying, mark_date, expiry, option_type):
        if row.strike == strike and (price := usable_price(row)):
            # From expiry day on, settle_price of an untraded option holds the index level.
            if mark_date >= expiry and price[1] == "settlement":
                return
            setattr(contract, f"{leg}_value", round(price[0], 2))
            setattr(contract, f"{leg}_mark_source", price[1])
            setattr(contract, f"{leg}_mark_date", str(mark_date))
            return


def _hedge(
    contract: FuturesContract,
    bhav: OptionLookup,
    underlying: str,
    buy_date: date,
    year: int,
    month: int,
) -> None:
    """Buy the put, sell the call, and combine them with the future."""
    if contract.sigma_pct is None or contract.expiry_date is None:
        return
    expiry = _monthly_expiry(bhav.expiry_oi_on(underlying, buy_date), year, month)
    if expiry is None:
        return
    for leg, option_type, side in _LEGS:
        _open_leg(contract, bhav, underlying, buy_date, expiry, leg, option_type, side)
        _value_leg(contract, bhav, underlying, leg, option_type, side)
    c = contract
    if c.pnl is not None and c.put_value is not None and c.call_value is not None:
        c.hedged_pnl = round(
            c.pnl + (c.put_value - c.put_premium) + (c.call_premium - c.call_value), 2
        )


def _build_contracts(
    underlying: str,
    dates: list[date],
    closes: list[float],
    bhav: OptionLookup,
) -> list[FuturesContract]:
    contracts: list[FuturesContract] = []
    i = bisect_left(dates, START_DATE)
    if i == len(dates):
        return contracts

    # near = the month whose expiry triggers the next purchase
    near = (dates[i].year, dates[i].month)
    while i < len(dates):
        buy_date, spot = dates[i], closes[i]
        year, month = _add_months(*near, 2 if not contracts else 3)
        if contracts:
            near = _add_months(*near, 1)
        expiry, sell_date = _expiry_and_sell_date(bhav, underlying, year, month, dates)
        closed = sell_date is not None
        sell_spot = closes[bisect_left(dates, sell_date)] if closed else closes[-1]
        buy_price = spot * (1 + BASIS_PREMIUM)
        # Closes before the buy date only; a full volatility window is required.
        vol = sigma = None
        if i >= VOL_WINDOW:
            vol = realised_vol_pct(closes[:i])
            sigma = round(one_month_sigma_pct(round(vol, 2)), 2)
        contract = FuturesContract(
            month_label=date(year, month, 1).strftime("%b'%y"),
            buy_date=str(buy_date),
            buy_spot=round(spot, 2),
            buy_price=round(buy_price, 2),
            sell_date=str(sell_date) if closed else None,
            sell_spot=round(sell_spot, 2),
            sell_price=round(sell_spot, 2),
            pnl=round(sell_spot - buy_price, 2),
            pnl_pct=round((sell_spot / buy_price - 1) * 100, 2),
            status="closed" if closed else "open",
            ann_vol_pct=None if vol is None else round(vol, 2),
            sigma_pct=sigma,
            expiry_date=str(expiry) if expiry else None,
        )
        _hedge(contract, bhav, underlying, buy_date, year, month)
        contracts.append(contract)

        # The next purchase follows the near month's expiry.
        _, near_sell = _expiry_and_sell_date(bhav, underlying, *near, dates)
        if near_sell is None:
            break
        i = bisect_right(dates, near_sell)
    return contracts


def _build_quarters(
    contracts: list[FuturesContract], dates: list[date], closes: list[float], lookback: int
) -> list[QuarterSummary]:
    grouped: dict[str, list[FuturesContract]] = defaultdict(list)
    for c in contracts:
        if c.status == "closed":
            grouped[_quarter_label(date.fromisoformat(c.sell_date))].append(c)

    quarters: list[QuarterSummary] = []
    for label in sorted(grouped, key=lambda q: q[-2:] + q[1]):
        group = grouped[label]
        start = min(date.fromisoformat(c.buy_date) for c in group)
        end = max(date.fromisoformat(c.sell_date) for c in group)
        start_i = bisect_left(dates, start)
        start_spot, end_spot = closes[start_i], closes[bisect_left(dates, end)]
        actual = round((end_spot / start_spot - 1) * 100, 2) if start_spot else None
        var, breach_prob = quarterly_var(closes[:start_i], lookback)
        hedged = [c.hedged_pnl for c in group]
        quarters.append(QuarterSummary(
            quarter=label,
            start_date=str(start),
            end_date=str(end),
            contracts_closed=len(group),
            total_pnl=round(sum(c.pnl for c in group), 2),
            quarterly_var_pct=var,
            actual_return_pct=actual,
            var_breached=None if var is None or actual is None else actual < -var,
            hist_breach_prob_pct=breach_prob,
            hedged_pnl=None if None in hedged else round(sum(hedged), 2),
        ))
    return quarters


def _cumulative(contracts: list[FuturesContract]) -> list[CumulativePoint]:
    points: list[CumulativePoint] = []
    total = 0.0
    hedged: float | None = 0.0
    for c in sorted((c for c in contracts if c.status == "closed"), key=lambda c: c.sell_date):
        total += c.pnl
        # Once one price is missing the running hedged total is unknown from there on.
        hedged = None if hedged is None or c.hedged_pnl is None else hedged + c.hedged_pnl
        points.append(CumulativePoint(
            date=c.sell_date,
            pnl=round(total, 2),
            hedged_pnl=None if hedged is None else round(hedged, 2),
            contract=c.month_label,
        ))
    return points


def build_study(
    underlying: str,
    closes_by_date: dict[date, float],
    bhav: OptionLookup,
    sigma_lookback: int,
    today: date | None = None,
) -> InstrumentStudy | None:
    """Rolling futures + put study for one instrument; None if there is nothing to show."""
    today = today or date.today()
    dates = sorted(d for d in closes_by_date if d <= today)
    closes = [float(closes_by_date[d]) for d in dates]
    contracts = _build_contracts(underlying, dates, closes, bhav)
    if not contracts:
        return None

    hedged = [c for c in contracts if c.hedged_pnl is not None]
    var, breach_prob = quarterly_var(closes, sigma_lookback)
    return InstrumentStudy(
        instrument=underlying,
        start_date=str(START_DATE),
        basis_premium_pct=round(BASIS_PREMIUM * 100, 2),
        contracts=contracts,
        quarters=_build_quarters(contracts, dates, closes, sigma_lookback),
        cumulative_pnl=_cumulative(contracts),
        total_pnl=round(sum(c.pnl for c in contracts), 2),
        total_contracts=len(contracts),
        quarterly_var_pct=var,
        hist_breach_prob_pct=breach_prob,
        quarter_label=_quarter_label(today),
        hedge_effect_pts=round(sum(c.hedged_pnl - c.pnl for c in hedged), 2) if hedged else None,
        hedged_contracts=len(hedged),
    )
