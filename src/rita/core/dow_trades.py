"""Feature 61 — Dow-theory paper trades: swing points and the levels they give.

A top (bottom) is a day whose high (low) is beyond both the day before and the day after; it is
known only once that next day has closed (its confirm day), so no level uses a future price.
Buy: stop-loss at the latest bottom below the entry price, raised by each higher bottom that
forms during the trade; target at the latest top above the entry price. Sell is the mirror.
"""
from __future__ import annotations

from datetime import date
from typing import Mapping, Optional

Swing = tuple[date, float]   # (confirm day, price)


def swing_points(bars: Mapping[date, object]) -> tuple[list[Swing], list[Swing]]:
    """(tops, bottoms) of daily bars with ``high`` / ``low``, oldest first."""
    days = sorted(bars)
    tops: list[Swing] = []
    bottoms: list[Swing] = []
    for before, day, after in zip(days, days[1:], days[2:]):
        if bars[before].high < bars[day].high > bars[after].high:
            tops.append((after, bars[day].high))
        if bars[before].low > bars[day].low < bars[after].low:
            bottoms.append((after, bars[day].low))
    return tops, bottoms


def latest_beyond(points: list[Swing], price: float, day: date, entry_day: bool,
                  above: bool) -> Optional[float]:
    """The most recent point above (below) ``price`` known on ``day``.

    The entry is at the close, so a point confirmed that day counts; later days need it
    confirmed before the day.
    """
    for confirmed, value in reversed(points):
        known = confirmed <= day if entry_day else confirmed < day
        if known and (value > price if above else value < price):
            return value
    return None


def stop_path(side: str, price: float, entry: date, days: list[date],
              tops: list[Swing], bottoms: list[Swing]) -> dict[date, Optional[float]]:
    """Stop-loss in force on each of ``days`` (all >= entry); it only moves toward the price."""
    buy = side == "buy"
    points = bottoms if buy else tops
    stop = latest_beyond(points, price, entry, True, above=not buy)
    later = [(c, v) for c, v in points if c > entry]
    out: dict[date, Optional[float]] = {}
    i = 0
    for day in sorted(days):
        while i < len(later) and later[i][0] < day:
            value = later[i][1]
            if stop is None or (value > stop if buy else value < stop):
                stop = value
            i += 1
        out[day] = stop
    return out
