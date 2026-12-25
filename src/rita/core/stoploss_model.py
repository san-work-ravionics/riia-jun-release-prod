"""Feature 60 — stop-loss model: which support (long) / resistance (short) level will hold.

A short trade is the long problem on mirrored prices (negate, swap high and low), so one set of
candidates and features serves both sides.  Everything at bar ``t`` uses bars ``<= t`` only; the
training target alone looks ``hold_horizon`` bars ahead.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.inspection import permutation_importance

FEATURES = ("candle_body", "lower_wick", "upper_wick", "hammer", "engulfing", "volume_ratio",
            "distance_atr", "level_age", "level_touches", "level_volume_ratio", "level_candle_body",
            "level_is_swing", "level_is_high_volume", "atr_over_close")
_WARMUP = 60
_SWING = 5


@dataclass
class Side:
    """Arrays in "long" space (mirrored for a short)."""

    sign: int
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray  # noqa: E741
    c: np.ndarray
    atr: np.ndarray
    vol: np.ndarray
    swing: np.ndarray


def prepare_side(frame: pd.DataFrame, sign: int) -> Side:
    o, h, lo, c = (frame[k].to_numpy(dtype=float) for k in ("Open", "High", "Low", "Close"))
    if sign < 0:
        o, h, lo, c = -o, -lo, -h, -c
    atr = frame["atr_14"].to_numpy(dtype=float)
    atr = np.where(np.isfinite(atr) & (atr > 0), atr, np.abs(c) * 0.02)
    volume = frame["Volume"].astype(float)
    vol = (volume / volume.rolling(20, min_periods=5).mean()).fillna(1.0).to_numpy()
    rolled = pd.Series(lo).rolling(2 * _SWING + 1, center=True).min().to_numpy()
    return Side(sign, o, h, lo, c, atr, vol, lo == rolled)


def candidates(s: Side, t: int, lookback: int, high_volume_ratio: float) -> list[dict]:
    """Levels below the close of bar ``t``: confirmed swing lows and high-volume candle low/high."""
    out: dict[float, dict] = {}
    first = max(0, t - lookback + 1)
    for j in range(first, t + 1):
        swing = bool(s.swing[j]) and j + _SWING <= t
        heavy = s.vol[j] >= high_volume_ratio
        points = []
        if swing or heavy:
            points.append((s.l[j], "low"))
        if heavy:
            points.append((s.h[j], "high"))
        for level, point in points:
            if level < s.c[t]:
                out[round(float(level), 4)] = {"level": float(level), "j": j, "point": point,
                                               "swing": swing and point == "low", "heavy": bool(heavy)}
    if not out:
        level = s.l[t] if s.l[t] < s.c[t] else s.c[t] - s.atr[t]
        return [{"level": float(level), "j": t, "point": "low", "swing": False, "heavy": False}]
    return list(out.values())


def feature_rows(s: Side, t: int, cands: list[dict], lookback: int) -> np.ndarray:
    def body(k: int) -> float:
        return (s.c[k] - s.o[k]) / max(s.h[k] - s.l[k], 1e-9)

    rng = max(s.h[t] - s.l[t], 1e-9)
    low_body, top_body = min(s.o[t], s.c[t]), max(s.o[t], s.c[t])
    lower, upper, size = low_body - s.l[t], s.h[t] - top_body, top_body - low_body
    hammer = float(size > 0 and lower >= 2 * size and upper <= 0.3 * size)
    engulf = float(t > 0 and s.c[t - 1] < s.o[t - 1] and s.c[t] > s.o[t]
                   and s.o[t] <= s.c[t - 1] and s.c[t] >= s.o[t - 1])
    recent = s.l[max(0, t - lookback + 1): t + 1]
    atr = s.atr[t]
    rows = []
    for c in cands:
        j, level = c["j"], c["level"]
        rows.append([body(t), lower / rng, upper / rng, hammer, engulf, s.vol[t],
                     (s.c[t] - level) / atr, (t - j) / lookback,
                     float((np.abs(recent - level) <= 0.25 * atr).sum()), s.vol[j], body(j),
                     float(c["swing"]), float(c["heavy"]), atr / abs(s.c[t])])
    return np.array(rows, dtype=float)


def training_set(frame: pd.DataFrame, end, lookback: int, high_volume_ratio: float, horizon: int,
                 start=None) -> tuple[np.ndarray, np.ndarray]:
    """Rows whose whole outcome window lies inside ``[start, end]`` (purged)."""
    n_end = int(frame.index.searchsorted(pd.Timestamp(end), side="right"))
    n_start = _WARMUP if start is None else max(_WARMUP, int(frame.index.searchsorted(pd.Timestamp(start))))
    x, y = [], []
    for sign in (1, -1):
        s = prepare_side(frame, sign)
        for t in range(n_start, n_end - horizon):
            cands = candidates(s, t, lookback, high_volume_ratio)
            future_low = s.l[t + 1: t + 1 + horizon].min()
            x.append(feature_rows(s, t, cands, lookback))
            y.extend(int(future_low > c["level"]) for c in cands)
    if not x:
        raise ValueError("not enough price history to train the stop-loss model")
    return np.vstack(x), np.array(y)


def fit(x: np.ndarray, y: np.ndarray) -> HistGradientBoostingClassifier:
    model = HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=200,
                                           min_samples_leaf=200, l2_regularization=1.0,
                                           early_stopping=False, random_state=42)
    model.fit(x, y)
    return model


def importance(model, x: np.ndarray, y: np.ndarray, max_rows: int = 20000) -> list[dict]:
    if len(x) > max_rows:
        pick = np.random.default_rng(42).choice(len(x), max_rows, replace=False)
        x, y = x[pick], y[pick]
    res = permutation_importance(model, x, y, scoring="neg_log_loss", n_repeats=3, random_state=42)
    order = np.argsort(res.importances_mean)[::-1]
    return [{"name": FEATURES[i], "value": round(float(res.importances_mean[i]), 5)} for i in order]


def scored_candidates(model, frame: pd.DataFrame, indices: range, sign: int, lookback: int,
                      high_volume_ratio: float) -> dict[int, list[dict]]:
    """Candidates with the model score ``p`` (chance the level is not touched) for each bar."""
    s = prepare_side(frame, sign)
    cands = {t: candidates(s, t, lookback, high_volume_ratio) for t in indices}
    if not cands:
        return {}
    p = model.predict_proba(np.vstack([feature_rows(s, t, c, lookback) for t, c in cands.items()]))[:, 1]
    k = 0
    for c_list in cands.values():
        for c in c_list:
            c["p"] = float(p[k])
            c["price"] = sign * c["level"]
            k += 1
    return cands


def choose(cands: list[dict], p_min: float) -> dict:
    """Nearest level the model trusts (``p >= p_min``), else the most trusted one."""
    ok = [c for c in cands if c["p"] >= p_min]
    return max(ok, key=lambda c: c["level"]) if ok else max(cands, key=lambda c: c["p"])
