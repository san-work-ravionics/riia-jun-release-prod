"""Technical view of one stock — pure calculation, no I/O.

Takes a daily OHLCV DataFrame (columns Open/High/Low/Close/Volume, DatetimeIndex) and returns
a plain dict of information blocks: price, trend, Dow theory, RSI, other indicators and an
overall summary. Information only — no signals are traded on and nothing is plotted.

Rules (all deterministic, stated so they can be reviewed):
- Trend: price vs 50/200-week averages and the slope of each; 50-vs-200 cross state.
- Dow theory: swing highs/lows on MONTHLY bars (long term), WEEKLY bars (primary) and DAILY bars (recent). Higher highs +
  higher lows = uptrend, lower highs + lower lows = downtrend, anything else = mixed. A single
  stock cannot be confirmed by a second index, so confirmation is by volume (up-week volume vs
  down-week volume).
- RSI: Wilder 14. >= 70 overbought, <= 30 oversold.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

MIN_BARS = 60          # below this nothing meaningful can be said
RSI_PERIOD = 14
OVERBOUGHT = 70.0
OVERSOLD = 30.0
SLOPE_LOOKBACK = 4     # weekly bars (~20 trading days) used for moving-average slope
YEAR_BARS = 52         # weekly bars in a year
DOW_MONTHLY_WINDOW = 240  # months plotted (stored history can be long)
DOW_WEEKLY_WINDOW = 104   # weeks plotted = 24 months
DOW_DAILY_WINDOW = 126    # trading days plotted = 6 months
FLAT_BAND = 0.5        # % — a 20-day average move inside ±this counts as flat (not rising/falling)


# ── helpers ──────────────────────────────────────────────────────────────────

def _f(x: Any) -> float | None:
    """float or None (NaN/inf → None) so the JSON never carries NaN."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if np.isfinite(v) else None


def _pct(a: float | None, b: float | None) -> float | None:
    """Percent change from b to a."""
    if a is None or b is None or b == 0:
        return None
    return (a / b - 1.0) * 100.0


def rsi_series(close: pd.Series, period: int = RSI_PERIOD) -> pd.Series:
    """Wilder RSI. Flat series (no gains and no losses) → 50; only gains → 100."""
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - 100.0 / (1.0 + rs)
    rsi = rsi.where(~((avg_loss == 0.0) & (avg_gain > 0.0)), 100.0)
    rsi = rsi.where(~((avg_loss == 0.0) & (avg_gain == 0.0)), 50.0)
    return rsi


def swing_points(high: pd.Series, low: pd.Series, order: int) -> list[dict[str, Any]]:
    """Confirmed swing highs/lows: a bar that is the extreme of ±order bars around it.

    The last `order` bars cannot be confirmed yet and are never returned. Equal extremes inside
    the window count once (first occurrence wins) so a flat top is not reported twice.
    """
    n = len(high)
    pts: list[dict[str, Any]] = []
    if n < 2 * order + 1:
        return pts
    h = high.to_numpy(dtype=float)
    lo = low.to_numpy(dtype=float)
    for i in range(order, n - order):
        wh = h[i - order:i + order + 1]
        wl = lo[i - order:i + order + 1]
        if h[i] == wh.max() and int(np.argmax(wh)) == order:
            pts.append({"i": i, "date": high.index[i], "price": float(h[i]), "kind": "high"})
        if lo[i] == wl.min() and int(np.argmin(wl)) == order:
            pts.append({"i": i, "date": low.index[i], "price": float(lo[i]), "kind": "low"})
    return pts


def _with_pending(pts: list[dict[str, Any]], high: pd.Series, low: pd.Series) -> list[dict[str, Any]]:
    """Append the not-yet-confirmed swings that follow the last confirmed one.

    A fractal swing needs `order` bars after it, so the newest turns are always missing — a stock
    can make a new high this week and the chart would still end on an old low. Following the last
    confirmed swing, the running extreme of the OPPOSITE kind is added as a *pending* swing
    (e.g. after a confirmed low: the highest high since), then the extreme of the other kind after
    that one. Pending swings move or disappear as new bars arrive and are shown hollow.
    """
    if not pts:
        return pts
    h = high.to_numpy(dtype=float)
    lo = low.to_numpy(dtype=float)
    n = len(h)
    out = list(pts)
    kind, i = pts[-1]["kind"], pts[-1]["i"]
    while i < n - 1:
        kind = "high" if kind == "low" else "low"
        seg = h[i + 1:] if kind == "high" else lo[i + 1:]
        j = i + 1 + int(np.argmax(seg) if kind == "high" else np.argmin(seg))
        idx = high.index if kind == "high" else low.index
        out.append({"i": j, "date": idx[j], "price": float(h[j] if kind == "high" else lo[j]),
                    "kind": kind, "pending": True})
        i = j
    return out


def _label_swings(pts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tag each swing HH/LH (highs) or HL/LL (lows) against the previous swing of the same kind."""
    last = {"high": None, "low": None}
    out = []
    for p in pts:
        prev = last[p["kind"]]
        if prev is None:
            label = None
        elif p["kind"] == "high":
            label = "HH" if p["price"] > prev else ("LH" if p["price"] < prev else "EH")
        else:
            label = "HL" if p["price"] > prev else ("LL" if p["price"] < prev else "EL")
        last[p["kind"]] = p["price"]
        out.append({**p, "label": label})
    return out


def _dow_verdict(labelled: list[dict[str, Any]]) -> tuple[str, str]:
    """(verdict, reason) from the last two highs and last two lows."""
    highs = [p for p in labelled if p["kind"] == "high" and p["label"]]
    lows = [p for p in labelled if p["kind"] == "low" and p["label"]]
    if not highs or not lows:
        return "unclear", "Not enough swing highs and lows to compare yet."
    h, lw = highs[-1]["label"], lows[-1]["label"]
    note = " (the newest swing is not yet confirmed)" if highs[-1].get("pending") or lows[-1].get("pending") else ""
    if h == "HH" and lw == "HL":
        return "uptrend", "Latest swing high is higher and latest swing low is higher." + note
    if h == "LH" and lw == "LL":
        return "downtrend", "Latest swing high is lower and latest swing low is lower." + note
    if h == "HH" and lw == "LL":
        return "mixed", "Highs are rising but lows are falling — the range is widening." + note
    if h == "LH" and lw == "HL":
        return "mixed", "Highs are falling but lows are rising — the range is narrowing." + note
    return "mixed", "Latest swings are flat or do not agree." + note


def _swing_block(high: pd.Series, low: pd.Series, close: pd.Series, order: int, window: int) -> dict[str, Any]:
    """Verdict + the data to plot it: the last *window* closes and the swings inside that window."""
    labelled = _label_swings(_with_pending(swing_points(high, low, order), high, low))
    verdict, reason = _dow_verdict(labelled)
    tail = close.iloc[-window:]
    start = tail.index[0]
    return {
        "verdict": verdict,
        "reason": reason,
        "series": {
            "dates": [d.strftime("%Y-%m-%d") for d in tail.index],
            "close": [_f(v) for v in tail.to_numpy()],
        },
        "swings": [
            {"date": p["date"].strftime("%Y-%m-%d"), "kind": p["kind"],
             "price": _f(p["price"]), "label": p["label"], "pending": bool(p.get("pending"))}
            for p in labelled if p["date"] >= start
        ],
    }


def _last_cross(diff: pd.Series) -> tuple[int, int] | None:
    """(position, new_sign) of the last sign change in *diff*, ignoring zeros and NaN.

    Zero values (a flat start, or exactly equal lines) are skipped so they are never mistaken for
    a crossing; a cross needs a real move from one side to the other.
    """
    d = diff.dropna()
    sign = np.sign(d.to_numpy())
    nz = np.where(sign != 0)[0]
    if len(nz) < 2:
        return None
    ss = sign[nz]
    flips = np.where(ss[1:] != ss[:-1])[0]
    if not len(flips):
        return None
    pos = int(nz[flips[-1] + 1])
    return pos, int(ss[flips[-1] + 1])


# ── blocks ───────────────────────────────────────────────────────────────────

def _price_block(df: pd.DataFrame) -> dict[str, Any]:
    close = df["Close"]
    last = _f(close.iloc[-1])
    yr = close.iloc[-252:]
    first = close.iloc[0]
    return {
        "last": last,
        "asOf": df.index[-1].strftime("%Y-%m-%d"),
        "bars": int(len(df)),
        "from": df.index[0].strftime("%Y-%m-%d"),
        "change1d": _pct(last, _f(close.iloc[-2])),
        "change1m": _pct(last, _f(close.iloc[-22])) if len(close) > 22 else None,
        "change6m": _pct(last, _f(close.iloc[-127])) if len(close) > 127 else None,
        "change1y": _pct(last, _f(close.iloc[-253])) if len(close) > 253 else None,
        "changeAll": _pct(last, _f(first)),
        "high52w": _f(yr.max()),
        "low52w": _f(yr.min()),
        "fromHigh52wPct": _pct(last, _f(yr.max())),
        "highAll": _f(close.max()),
        "lowAll": _f(close.min()),
    }


def _slope_state(slope: float | None) -> str:
    if slope is None:
        return "n/a"
    if slope > FLAT_BAND:
        return "rising"
    if slope < -FLAT_BAND:
        return "falling"
    return "flat"


def _ema_block(close: pd.Series) -> dict[str, Any]:
    last = float(close.iloc[-1])
    e20 = close.ewm(span=20, adjust=False).mean()
    e50 = close.ewm(span=50, adjust=False).mean()
    v20, v50 = _f(e20.iloc[-1]), _f(e50.iloc[-1])
    ok = len(close) >= 50
    return {
        "ema20": v20 if ok else None, "ema50": v50 if ok else None,
        "vsEma20Pct": _pct(last, v20) if ok else None, "vsEma50Pct": _pct(last, v50) if ok else None,
        "state": ("n/a" if not ok else "20 above 50" if v20 > v50 else "20 below 50"),
        "ema20Rising": bool(ok and e20.iloc[-1] > e20.iloc[-6]),
    }


def _atr_block(df: pd.DataFrame) -> dict[str, Any]:
    close, high, low = df["Close"], df["High"], df["Low"]
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean().iloc[14:]
    if atr.empty:
        return {"value": None, "pctOfPrice": None, "vs1yAvg": None, "state": "n/a"}
    v = float(atr.iloc[-1])
    avg1y = _f(atr.iloc[-YEAR_BARS:].mean())
    ratio = _f(v / avg1y) if avg1y else None
    state = ("n/a" if ratio is None else "expanding" if ratio > 1.15 else "contracting" if ratio < 0.85 else "normal")
    return {"value": _f(v), "pctOfPrice": _f(v / float(close.iloc[-1]) * 100), "vs1yAvg": ratio, "state": state}


def _volume_obs(df: pd.DataFrame) -> dict[str, Any]:
    close, vol = df["Close"], df["Volume"].fillna(0)
    if len(close) < 40 or float(vol.iloc[-YEAR_BARS:].sum()) <= 0:
        return {"available": False}
    chg = close.diff()
    last20_c, last20_v = chg.iloc[-20:], vol.iloc[-20:]
    up, dn = last20_v[last20_c > 0], last20_v[last20_c < 0]
    ud = _f(up.mean() / dn.mean()) if len(up) and len(dn) and dn.mean() > 0 else None
    obv = (np.sign(chg).fillna(0) * vol).cumsum()
    d_obv = float(obv.iloc[-1] - obv.iloc[-21])
    scale = float(vol.iloc[-20:].mean()) or 1.0
    obv_state = "flat" if abs(d_obv) < 0.5 * scale else ("rising" if d_obv > 0 else "falling")
    avg20 = float(vol.iloc[-21:-1].mean())
    return {
        "available": True,
        "upDownRatio20": ud,
        "obvState": obv_state,
        "lastVsAvg20": _f(float(vol.iloc[-1]) / avg20) if avg20 > 0 else None,
        "priceUp20": bool(close.iloc[-1] > close.iloc[-21]),
    }


def _weekly(df: pd.DataFrame) -> pd.DataFrame:
    """Weekly OHLCV bars (week ending Sunday, like the Dow weekly view)."""
    return df.resample("W").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}).dropna(subset=["Close"])


def _trend_block(df: pd.DataFrame) -> dict[str, Any]:
    close = df["Close"]
    last = float(close.iloc[-1])
    sma50 = close.rolling(50).mean()
    sma200 = close.rolling(200).mean()
    s50, s200 = _f(sma50.iloc[-1]), _f(sma200.iloc[-1])
    slope50 = _pct(s50, _f(sma50.iloc[-1 - SLOPE_LOOKBACK])) if len(close) > 50 + SLOPE_LOOKBACK else None
    slope200 = _pct(s200, _f(sma200.iloc[-1 - SLOPE_LOOKBACK])) if len(close) > 200 + SLOPE_LOOKBACK else None

    # Long-term (primary): price vs 200 DMA and its slope. Needs 200 bars.
    if s200 is None:
        primary, primary_why = "unclear", "Fewer than 200 daily bars — the 200-week average is not available."
    elif last > s200 and (slope200 or 0) > -FLAT_BAND:
        primary, primary_why = "uptrend", "Price is above a rising (or flat) 200-week average."
    elif last < s200 and (slope200 or 0) < FLAT_BAND:
        primary, primary_why = "downtrend", "Price is below a falling (or flat) 200-week average."
    else:
        primary, primary_why = "sideways", "Price and the 200-week average point in different directions."

    # Medium-term (secondary): price vs 50 DMA and its slope.
    if s50 is None:
        secondary, secondary_why = "unclear", "Fewer than 50 weekly bars."
    elif last > s50 and (slope50 or 0) > -FLAT_BAND:
        secondary, secondary_why = "up", "Price is above a rising (or flat) 50-week average."
    elif last < s50 and (slope50 or 0) < FLAT_BAND:
        secondary, secondary_why = "down", "Price is below a falling (or flat) 50-week average."
    else:
        secondary, secondary_why = "sideways", "Price and the 50-week average point in different directions."

    # 50 vs 200 cross
    cross = None
    cross_state = "n/a"
    if s50 is not None and s200 is not None:
        cross_state = "50 above 200" if s50 > s200 else "50 below 200"
        lc = _last_cross(sma50 - sma200)
        if lc:
            j, sg = lc
            d = (sma50 - sma200).dropna()
            cross = {
                "date": d.index[j].strftime("%Y-%m-%d"),
                "kind": "golden" if sg > 0 else "death",
                "barsAgo": int(len(d) - 1 - j),
            }
    return {
        "primary": primary, "primaryWhy": primary_why,
        "secondary": secondary, "secondaryWhy": secondary_why,
        "sma50": s50, "sma200": s200,
        "vsSma50Pct": _pct(last, s50), "vsSma200Pct": _pct(last, s200),
        "slope50Pct": slope50, "slope200Pct": slope200,
        "slope50State": _slope_state(slope50), "slope200State": _slope_state(slope200),
        "crossState": cross_state, "lastCross": cross,
        "ema": _ema_block(close), "atr": _atr_block(df), "volumeObs": _volume_obs(df),
    }


def _dow_block(df: pd.DataFrame) -> dict[str, Any]:
    weekly = df.resample("W").agg({"High": "max", "Low": "min", "Close": "last", "Volume": "sum"}).dropna()
    monthly = df.resample("ME").agg({"High": "max", "Low": "min", "Close": "last"}).dropna()
    long_term = _swing_block(monthly["High"], monthly["Low"], monthly["Close"], order=2, window=DOW_MONTHLY_WINDOW)
    primary = _swing_block(weekly["High"], weekly["Low"], weekly["Close"], order=3, window=DOW_WEEKLY_WINDOW)
    recent = _swing_block(df["High"], df["Low"], df["Close"], order=5, window=DOW_DAILY_WINDOW)

    # Volume confirmation over the last 26 weeks: average volume in up weeks vs down weeks.
    w = weekly.iloc[-27:].copy()
    w["ret"] = w["Close"].diff()
    w = w.iloc[1:]
    up_v = _f(w.loc[w["ret"] > 0, "Volume"].mean())
    dn_v = _f(w.loc[w["ret"] < 0, "Volume"].mean())
    vol = {"upWeekAvg": up_v, "downWeekAvg": dn_v, "ratio": None, "state": "n/a"}
    if up_v and dn_v:
        ratio = up_v / dn_v
        vol["ratio"] = _f(ratio)
        vol["state"] = "up-weeks heavier" if ratio > 1.1 else ("down-weeks heavier" if ratio < 0.9 else "balanced")
    elif not (up_v or dn_v):
        vol["state"] = "no volume data"

    confirm = "not confirmed"
    pv, vs = primary["verdict"], vol["state"]
    if pv == "uptrend" and vs == "up-weeks heavier":
        confirm = "confirmed by volume"
    elif pv == "downtrend" and vs == "down-weeks heavier":
        confirm = "confirmed by volume"
    elif pv in ("unclear", "mixed") or vs in ("n/a", "no volume data"):
        confirm = "no confirmation either way"
    agree = "agree" if primary["verdict"] == recent["verdict"] else "differ"
    return {
        "monthly": long_term, "primary": primary, "recent": recent, "volume": vol,
        "confirmation": confirm, "primaryVsRecent": agree,
        "note": "A single stock has no second index to confirm against, so volume is used instead.",
    }


def _rsi_block(df: pd.DataFrame) -> dict[str, Any]:
    rsi = rsi_series(df["Close"]).dropna()
    if rsi.empty:
        return {"value": None, "zone": "n/a"}
    v = float(rsi.iloc[-1])
    zone = "overbought" if v >= OVERBOUGHT else "oversold" if v <= OVERSOLD else (
        "bullish side" if v >= 50 else "bearish side")
    yr = rsi.iloc[-YEAR_BARS:]

    def bars_since(mask: pd.Series) -> int | None:
        idx = np.where(mask.to_numpy())[0]
        return int(len(mask) - 1 - idx[-1]) if len(idx) else None

    return {
        "value": _f(v), "zone": zone,
        "change5d": _f(v - rsi.iloc[-6]) if len(rsi) > 6 else None,
        "high1y": _f(yr.max()), "low1y": _f(yr.min()),
        "daysSinceOverbought": bars_since(rsi >= OVERBOUGHT),
        "daysSinceOversold": bars_since(rsi <= OVERSOLD),
        "overboughtDays1y": int((yr >= OVERBOUGHT).sum()),
        "oversoldDays1y": int((yr <= OVERSOLD).sum()),
        "period": RSI_PERIOD, "overbought": OVERBOUGHT, "oversold": OVERSOLD,
    }


def _macd_block(close: pd.Series) -> dict[str, Any]:
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    sig = macd.ewm(span=9, adjust=False).mean()
    hist = macd - sig
    last_cross = None
    lc = _last_cross(hist)
    if lc:
        j, sg = lc
        last_cross = {"kind": "bullish" if sg > 0 else "bearish", "barsAgo": int(len(hist.dropna()) - 1 - j)}
    return {
        "macd": _f(macd.iloc[-1]), "signal": _f(sig.iloc[-1]), "hist": _f(hist.iloc[-1]),
        "state": "above signal" if hist.iloc[-1] > 0 else "below signal",
        "aboveZero": bool(macd.iloc[-1] > 0),
        "histRising": bool(len(hist) > 3 and hist.iloc[-1] > hist.iloc[-4]),
        "lastCross": last_cross,
    }


def _other_block(df: pd.DataFrame, wk: pd.DataFrame) -> dict[str, Any]:
    close = df["Close"]
    wclose = wk["Close"]   # MACD and Bollinger run on weekly closes; volatility/drawdown/volume stay daily
    ma20 = wclose.rolling(20).mean()
    sd20 = wclose.rolling(20).std(ddof=0)
    upper, lower = ma20 + 2 * sd20, ma20 - 2 * sd20
    width = (upper - lower).iloc[-1]
    pct_b = _f((wclose.iloc[-1] - lower.iloc[-1]) / width) if width and np.isfinite(width) else None
    bw = ((upper - lower) / ma20 * 100).dropna()
    bw_now = _f(bw.iloc[-1]) if len(bw) else None
    bw_rank = _f((bw.iloc[-YEAR_BARS:] <= bw.iloc[-1]).mean() * 100) if len(bw) >= 30 else None
    rets = np.log(close).diff().dropna()
    vol20 = _f(rets.iloc[-20:].std(ddof=1) * np.sqrt(252) * 100) if len(rets) >= 20 else None
    vol_1y = _f(rets.iloc[-252:].std(ddof=1) * np.sqrt(252) * 100) if len(rets) >= 60 else None
    peak = close.cummax()
    dd = (close / peak - 1.0) * 100.0
    vol_avg20 = _f(df["Volume"].iloc[-20:].mean())
    vol_avg1y = _f(df["Volume"].iloc[-252:].mean())
    return {
        "macd": _macd_block(wclose),
        "bollinger": {
            "percentB": pct_b,
            "upper": _f(upper.iloc[-1]), "middle": _f(ma20.iloc[-1]), "lower": _f(lower.iloc[-1]),
            "bandwidthPct": bw_now, "bandwidthRankPct": bw_rank,
            "squeeze": bool(bw_rank is not None and bw_rank <= 20),
            "state": ("above upper band" if pct_b is not None and pct_b > 1 else
                      "below lower band" if pct_b is not None and pct_b < 0 else
                      "inside bands" if pct_b is not None else "n/a"),
        },
        "volatility": {"annual20dPct": vol20, "annual1yPct": vol_1y},
        "drawdown": {"currentPct": _f(dd.iloc[-1]), "maxPct": _f(dd.min())},
        "volume": {
            "avg20d": vol_avg20, "avg1y": vol_avg1y,
            "ratio": _f(vol_avg20 / vol_avg1y) if vol_avg20 and vol_avg1y else None,
        },
    }


def _summary(trend: dict, dow: dict, rsi: dict, other: dict) -> dict[str, Any]:
    """A short, factual read-out. Each point is +1 (bullish), -1 (bearish) or 0 (neutral)."""
    pts: list[dict[str, Any]] = []

    def add(name: str, score: int, text: str) -> None:
        pts.append({"name": name, "score": score, "text": text})

    p = trend["primary"]
    add("Trend (weekly)", 1 if p == "uptrend" else -1 if p == "downtrend" else 0, trend["primaryWhy"])
    d = dow["primary"]["verdict"]
    add("Dow theory", 1 if d == "uptrend" else -1 if d == "downtrend" else 0, dow["primary"]["reason"])
    z = rsi.get("zone")
    if rsi.get("value") is not None:
        add("RSI (weekly)", -1 if z == "overbought" else 1 if z == "oversold" else 0,
            f"RSI {rsi['value']:.0f} — {z}.")
    m = other["macd"]
    add("MACD (weekly)", 1 if m["state"] == "above signal" else -1, f"MACD is {m['state']}.")
    total = sum(x["score"] for x in pts)
    lean = "bullish" if total >= 2 else "bearish" if total <= -2 else "mixed"
    return {"lean": lean, "score": total, "of": len(pts), "points": pts}


# ── entry point ──────────────────────────────────────────────────────────────

def analyse(df: pd.DataFrame) -> dict[str, Any]:
    """Build the technical view from a daily OHLCV frame. Raises ValueError if too short."""
    need = {"Open", "High", "Low", "Close", "Volume"}
    if not need.issubset(df.columns):
        raise ValueError(f"Missing columns: {sorted(need - set(df.columns))}")
    df = df.sort_index()
    df = df[~df.index.duplicated(keep="last")].dropna(subset=["High", "Low", "Close"])
    df = df.assign(Volume=df["Volume"].fillna(0.0))
    if len(df) < MIN_BARS:
        raise ValueError(f"Only {len(df)} daily bars — need at least {MIN_BARS}")
    wk = _weekly(df)   # trend, RSI, MACD and Bollinger are read on weekly bars
    trend, dow, rsi, other = _trend_block(wk), _dow_block(df), _rsi_block(wk), _other_block(df, wk)
    return {
        "price": _price_block(df),
        "trend": trend,
        "dow": dow,
        "rsi": rsi,
        "other": other,
        "summary": _summary(trend, dow, rsi, other),
    }
