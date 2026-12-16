"""Hedge strike rule shared by the Hedge Advisor (Hedge Workflow) and the FnO Study.

Both legs sit one 1-month standard deviation from spot: put below, call above.
"""
from __future__ import annotations

import math
import statistics
from typing import Sequence

VOL_WINDOW = 253  # closes (252 daily returns)
MAX_SIGMA_PCT = 15.0
_FALLBACK_VOL_PCT = 25.0


def realised_vol_pct(closes: Sequence[float]) -> float:
    """Annualised volatility (%) of the daily log returns of the last VOL_WINDOW closes."""
    tail = [float(c) for c in closes[-VOL_WINDOW:]]
    returns = [math.log(b / a) for a, b in zip(tail, tail[1:])]
    if len(returns) < 2:
        return _FALLBACK_VOL_PCT
    return statistics.stdev(returns) * math.sqrt(252) * 100


def one_month_sigma_pct(ann_vol_pct: float) -> float:
    """1-month 1-sigma move as % of spot, capped."""
    return min(ann_vol_pct / math.sqrt(12), MAX_SIGMA_PCT)
