"""Feature 60 — causal ASTA frame, pinned split and BUY/SELL replay for the stop-loss instruments.

``compute_asta_indicators`` marks swing points with a centred window, so a bar "knows" the next
5 bars.  For instruments listed in ``stoploss.instruments`` the swing-derived columns are shifted
to the bar where they become known.  Other instruments are unchanged.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from rita.config import get_settings
from rita.core.asta_indicators import _fibonacci_levels, _trend_structure, compute_asta_indicators
from rita.core.asta_labeler import _compute_target, label_asta_signals
from rita.core.asta_trading_env import (_ASTA_NUMERIC_COLS, _STRUCTURAL_BASE_COLS, _ema_ratio_enabled,
                                        _prepare_asta_columns)
from rita.core.instrument_config import InstrumentEnvConfig
from rita.core.jarvis_rationale import EpisodeState, advance, asta_observation_at
from rita.core.trading_env_v2 import temporal_split

SWING_CONFIRM = 5
_ALLOC = {0: (0.0, 0.0), 1: (0.5, 0.0), 2: (1.0, 0.0), 3: (1.0, 1.0)}
_SWING_FLAGS = ("rsi_bullish_div", "rsi_bearish_div", "stoch_bullish_div", "stoch_bearish_div",
                "pattern_double_bottom", "pattern_double_top")


def is_stoploss_instrument(instrument: str | None) -> bool:
    return bool(instrument) and instrument.upper() in get_settings().stoploss.instruments


def causal_asta_frame(raw: pd.DataFrame) -> pd.DataFrame:
    """Indicators + labeller signals using only data up to each bar."""
    out = compute_asta_indicators(raw)
    for col in _SWING_FLAGS:
        out[col] = out[col].shift(SWING_CONFIRM, fill_value=False)
    out["swing_high"] = out["swing_high"].shift(SWING_CONFIRM)
    out["swing_low"] = out["swing_low"].shift(SWING_CONFIRM)
    out = _fibonacci_levels(_trend_structure(out))
    out["fib_below_618"] = out["fib_pct"].fillna(1.0) < 0.618
    return label_asta_signals(out)


def asta_frame(instrument: str | None, raw: pd.DataFrame) -> pd.DataFrame:
    if is_stoploss_instrument(instrument):
        return causal_asta_frame(raw)
    return label_asta_signals(compute_asta_indicators(raw))


def asta_split(instrument: str | None, df: pd.DataFrame):
    """(train, validation, test): pinned dates for stop-loss instruments, else 70/15/15 by rows."""
    if not is_stoploss_instrument(instrument):
        return temporal_split(df)
    s = get_settings().stoploss
    train = df[df.index <= pd.Timestamp(s.train_end)]
    val = df[(df.index > pd.Timestamp(s.train_end)) & (df.index <= pd.Timestamp(s.validation_end))]
    test = df[df.index >= pd.Timestamp(s.test_start)]
    return train, val, test


def replay_signals(model: Any, frame: pd.DataFrame, cfg: InstrumentEnvConfig, start,
                   tolerance: str = "medium") -> pd.DataFrame:
    """Model position and signal per bar from ``start``.

    The running state restarts every ``episode_length`` bars (as in training), so appending new
    bars never changes past signals.  Cash -> invested = BUY, invested -> cash = SELL.
    """
    data = _prepare_asta_columns(frame[frame.index >= pd.Timestamp(start)])
    use_ema = _ema_ratio_enabled(data, cfg) and int(model.observation_space.shape[0]) >= 21
    required = list(_STRUCTURAL_BASE_COLS) + list(_ASTA_NUMERIC_COLS) + (["ema_ratio"] if use_ema else [])
    data = data.dropna(subset=required)
    ep = cfg.episode_length
    state = EpisodeState()
    invested = False
    rows = []
    for i in range(len(data)):
        if i and i % ep == 0:
            state = EpisodeState(prev_alloc=state.prev_alloc, prev_hedged=state.prev_hedged)
        action, _ = model.predict(asta_observation_at(data.iloc[i], state, cfg, tolerance, ep, use_ema),
                                  deterministic=True)
        alloc, hedged = _ALLOC[int(action)]
        signal = ""
        if (alloc > 0) != invested:
            invested = alloc > 0
            signal = "BUY" if invested else "SELL"
        rows.append((alloc, signal))
        if i < len(data) - 1:
            advance(state, alloc, hedged, float(data.iloc[i + 1]["daily_return"]), cfg, False)
    return pd.DataFrame(rows, index=data.index, columns=["allocation", "signal"])


def signal_targets(frame: pd.DataFrame, signals: pd.Series) -> dict:
    """Labeller target price for each signal bar, keyed by timestamp."""
    return {ts: _compute_target(frame.loc[ts], sig) for ts, sig in signals.items() if sig}


def finite(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if np.isfinite(f) else None
