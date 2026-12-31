"""Indicator calculations shared by the daily (RITA) and intraday (FnO) Technical Analysis.

Pure functions, no I/O. The bar size is whatever the caller passes in.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd


def compute_indicator_rows(
    bar_dates: list[str],
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    volume: pd.Series,
) -> list[dict[str, Any]]:
    """RSI-14, MACD, Bollinger Bands, ATR-14, EMA-5/13/26/50, trend score and Heikin Ashi per bar."""
    # RSI(14)
    delta    = close.diff()
    gain     = delta.clip(lower=0)
    loss     = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=13, adjust=False).mean()
    avg_loss = loss.ewm(com=13, adjust=False).mean()
    rs       = avg_gain / avg_loss.replace(0, np.nan)
    rsi      = 100 - (100 / (1 + rs))

    # MACD
    ema12            = close.ewm(span=12, adjust=False).mean()
    ema26_raw        = close.ewm(span=26, adjust=False).mean()
    macd_line        = ema12 - ema26_raw
    macd_signal_line = macd_line.ewm(span=9, adjust=False).mean()
    macd_hist_s      = macd_line - macd_signal_line

    # Bollinger Bands (20, 2σ)
    sma20      = close.rolling(20).mean()
    std20      = close.rolling(20).std()
    bb_upper_s = sma20 + 2 * std20
    bb_lower_s = sma20 - 2 * std20
    bb_range   = (bb_upper_s - bb_lower_s).replace(0, np.nan)
    bb_pct_b_s = ((close - bb_lower_s) / bb_range).clip(0, 1)

    # ATR(14)
    tr  = pd.concat([high - low, (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(com=13, adjust=False).mean()

    # EMAs
    ema5_s  = close.ewm(span=5,  adjust=False).mean()
    ema13_s = close.ewm(span=13, adjust=False).mean()
    ema26_s = close.ewm(span=26, adjust=False).mean()
    ema50_s = close.ewm(span=50, adjust=False).mean()

    # Trend score → [-1, 1]
    raw_trend    = (0.4 * (ema5_s > ema13_s).astype(float)
                    + 0.3 * (ema13_s > ema26_s).astype(float)
                    + 0.3 * (close > ema26_s).astype(float))
    trend_score_s = (raw_trend - 0.5) * 2

    # Heikin Ashi, seeded at the first bar of the full history
    ha_close = (open_.values + high.values + low.values + close.values) / 4
    ha_open = np.empty(len(ha_close))
    for i in range(len(ha_close)):
        ha_open[i] = ((open_.values[0] + close.values[0]) / 2 if i == 0
                      else (ha_open[i - 1] + ha_close[i - 1]) / 2)
    ha_high = np.maximum.reduce([high.values, ha_open, ha_close])
    ha_low  = np.minimum.reduce([low.values, ha_open, ha_close])

    def _v(val: Any) -> Any:
        if val is None:
            return None
        try:
            f = float(val)
        except (TypeError, ValueError):
            return None
        return None if (pd.isna(f) or not np.isfinite(f)) else round(f, 4)

    rows: list[dict[str, Any]] = []
    for i in range(len(close)):
        rows.append({
            "date":        bar_dates[i],
            "Close":       _v(close.iloc[i]),
            "ha_open":     _v(ha_open[i]),
            "ha_high":     _v(ha_high[i]),
            "ha_low":      _v(ha_low[i]),
            "ha_close":    _v(ha_close[i]),
            "Volume":      int(volume.iloc[i]) if volume.iloc[i] else 0,
            "rsi_14":      _v(rsi.iloc[i]),
            "macd":        _v(macd_line.iloc[i]),
            "macd_signal": _v(macd_signal_line.iloc[i]),
            "macd_hist":   _v(macd_hist_s.iloc[i]),
            "bb_upper":    _v(bb_upper_s.iloc[i]),
            "bb_lower":    _v(bb_lower_s.iloc[i]),
            "bb_pct_b":    _v(bb_pct_b_s.iloc[i]),
            "atr_14":      _v(atr.iloc[i]),
            "ema_5":       _v(ema5_s.iloc[i]),
            "ema_13":      _v(ema13_s.iloc[i]),
            "ema_26":      _v(ema26_s.iloc[i]),
            "ema_50":      _v(ema50_s.iloc[i]),
            "trend_score": _v(trend_score_s.iloc[i]),
        })

    return rows


def build_technical_commentary(
    close: pd.Series,
    high: pd.Series,
    low: pd.Series,
    label_atr: bool,
) -> tuple[str, list[dict[str, str]]]:
    """Commentary string and signal summary items from the latest bar.

    ``label_atr`` is True for daily bars only: the ATR% bands are daily-bar levels, so other
    bar sizes show the value alone.
    """
    # ── Compute indicators ─────────────────────────────────────────────────────
    # RSI-14
    delta    = close.diff()
    gain     = delta.clip(lower=0)
    loss     = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=13, adjust=False).mean()
    avg_loss = loss.ewm(com=13, adjust=False).mean()
    rs       = avg_gain / avg_loss.replace(0, np.nan)
    rsi_series = 100 - (100 / (1 + rs))

    # ATR-14
    tr       = pd.concat([high - low, (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1).max(axis=1)
    atr_series = tr.ewm(com=13, adjust=False).mean()

    # Trend score (simple EMA crossover composite)
    ema5_s  = close.ewm(span=5,  adjust=False).mean()
    ema13_s = close.ewm(span=13, adjust=False).mean()
    ema26_s = close.ewm(span=26, adjust=False).mean()
    raw_trend = (0.4 * (ema5_s > ema13_s).astype(float)
                 + 0.3 * (ema13_s > ema26_s).astype(float)
                 + 0.3 * (close > ema26_s).astype(float))
    trend_score_series = (raw_trend - 0.5) * 2

    # ── Latest values ──────────────────────────────────────────────────────────
    rsi_val    = float(rsi_series.iloc[-1])   if not rsi_series.empty    else float("nan")
    atr_val    = float(atr_series.iloc[-1])   if not atr_series.empty    else float("nan")
    price_val  = float(close.iloc[-1])        if not close.empty         else float("nan")
    trend_val  = float(trend_score_series.iloc[-1]) if not trend_score_series.empty else float("nan")

    atr_pct = (atr_val / price_val * 100) if (math.isfinite(atr_val) and math.isfinite(price_val) and price_val) else float("nan")

    # Bollinger position, on the same (20, 2σ) bands the chart draws
    sma20 = close.rolling(20).mean()
    std20 = close.rolling(20).std()
    mid = float(sma20.iloc[-1]) if not sma20.empty else float("nan")
    half = 2 * float(std20.iloc[-1]) if not std20.empty else float("nan")
    bb_valid = math.isfinite(mid) and math.isfinite(half) and half > 0 and math.isfinite(price_val)

    # ── Derive labels ──────────────────────────────────────────────────────────
    rsi_valid  = math.isfinite(rsi_val)
    atr_valid  = math.isfinite(atr_pct)
    trend_valid = math.isfinite(trend_val)

    rsi_state  = ("bearish" if rsi_val > 70 else "bullish" if rsi_val < 30 else "neutral") if rsi_valid else "neutral"
    atr_state  = ("bearish" if atr_pct > 1.5 else "bullish" if atr_pct < 0.8 else "normal") if atr_valid else "normal"
    trend_state = ("up" if trend_val > 0.2 else "down" if trend_val < -0.2 else "neutral") if trend_valid else "neutral"

    rsi_label  = "Overbought" if rsi_val > 70 else "Oversold" if rsi_val < 30 else "Neutral"
    atr_label  = "High volatility" if atr_pct > 1.5 else "Compressed" if atr_pct < 0.8 else "Normal range"
    if not label_atr:
        atr_state = "neutral"
    trend_label = "Strong uptrend" if trend_val > 0.5 else "Mild uptrend" if trend_val > 0.2 else "Strong downtrend" if trend_val < -0.5 else "Mild downtrend" if trend_val < -0.2 else "Sideways"

    # ── Commentary string ──────────────────────────────────────────────────────
    parts = []
    if rsi_valid:
        parts.append(f"RSI at {rsi_val:.1f} — {rsi_label}.")
    if atr_valid:
        parts.append(f"ATR% at {atr_pct:.2f}% — {atr_label}." if label_atr else f"ATR% at {atr_pct:.2f}%.")
    if trend_valid:
        parts.append(f"Trend score {trend_val:.2f} — {trend_label}.")
    if bb_valid:
        side = "Upper" if price_val > mid else "Lower"
        if abs(price_val - mid) > half:
            bb_label = f"{'Above' if side == 'Upper' else 'Below'} {side} BB"
        else:
            bb_label = f"In {side} BB"
        parts.append(f"Price {bb_label[0].lower()}{bb_label[1:]}.")
    commentary = " ".join(parts) if parts else "Insufficient data for commentary."

    # ── Signal summary items ───────────────────────────────────────────────────
    signal_summary = []
    if rsi_valid:
        signal_summary.append(dict(label="RSI-14", value=f"{rsi_val:.1f}", state=rsi_state))
    if atr_valid:
        signal_summary.append(dict(label="ATR%", value=f"{atr_pct:.2f}%", state=atr_state))
    if trend_valid:
        signal_summary.append(dict(label="Trend", value=f"{trend_val:.2f}", state=trend_state))

    if bb_valid:
        signal_summary.append(dict(label="BB", value=bb_label, state="neutral"))

    return commentary, signal_summary
