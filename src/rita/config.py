"""
RITA production configuration.

Loads base.yaml then deep-merges the environment-specific YAML on top.
Secrets are sourced exclusively from environment variables — never from YAML.

Environment selection:
    RITA_ENV=development  (default)
    RITA_ENV=staging
    RITA_ENV=production

Required env vars in staging/production:
    RITA_JWT_SECRET   — min 32-char secret for JWT signing
"""

from __future__ import annotations

import os
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# ---------------------------------------------------------------------------
# Config directory resolution
# ---------------------------------------------------------------------------
# __file__ = riia-aug-release/src/rita/config.py
# .parent = rita/  .parent = src/  .parent = riia-aug-release/
_PROJECT_ROOT: Path = Path(__file__).parent.parent.parent
_CONFIG_DIR: Path = _PROJECT_ROOT / "config"


def _read_version() -> str:
    """Read version from VERSION file at project root."""
    version_file = _PROJECT_ROOT / "VERSION"
    if version_file.exists():
        return version_file.read_text().strip()
    return "0.0.0"


# ---------------------------------------------------------------------------
# Deep-merge helper
# ---------------------------------------------------------------------------

def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge *override* into *base*, returning a new dict."""
    result = dict(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


# ---------------------------------------------------------------------------
# Nested settings models
# ---------------------------------------------------------------------------

class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="forbid")

    name: str = "rita"
    version: str = Field(default_factory=_read_version)


class ServerSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="forbid")

    host: str = "0.0.0.0"
    port: int = 8000
    reload: bool = False
    log_level: str = "info"


class DataSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="forbid")

    raw_dir: str = "data/raw"        # Source CSVs as downloaded — read-only
    input_dir: str = "data/input"    # Processed/merged CSVs ready for model
    output_dir: str = "data/output"  # Backtest results, risk timeline, trade events


class ModelSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="forbid")

    path: str = "models"  # Trained model ZIPs; instrument subfolder added at runtime


class InstrumentConfig(BaseSettings):
    model_config = SettingsConfigDict(extra="forbid")

    lot_size: int


class InstrumentsSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="forbid")

    nifty: InstrumentConfig = InstrumentConfig(lot_size=75)
    banknifty: InstrumentConfig = InstrumentConfig(lot_size=30)


class ChatSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="forbid")

    # Local path to the sentence-transformers/all-MiniLM-L6-v2 snapshot.
    # Override via RITA_CHAT_EMBED_MODEL_PATH env var or base.yaml.
    # When set to a local directory SentenceTransformer() loads offline — no
    # HuggingFace network call is ever made.
    embed_model_path: str = (
        r"C:\Users\Sandeep\.cache\huggingface\hub"
        r"\models--sentence-transformers--all-MiniLM-L6-v2"
        r"\snapshots\c9745ed1d9f207416be6d2e6f8de32d1f16199bf"
    )
    # Directory for chat_monitor.csv. Override in production to a writable
    # volume — data/output is mounted read-only on EC2.
    monitor_dir: str = "data/output"


class OptimizerSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="forbid")

    sharpe_floor: float = 1.0
    mdd_ceiling: float = 10.0


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="forbid")

    database_url: str = "sqlite:///./rita_output/rita.db"


class IntegrationsSettings(BaseSettings):
    """Settings for external integration clients (Kite Connect).

    No credential fields live here — credentials are never Settings fields.
    Only the *file names* of the git-ignored key file and session file live here;
    ``services/kite_credentials.py`` reads KITE_API_KEY / KITE_API_SECRET /
    KITE_REDIRECT_URL from the environment first, then from that key file, on each call.
    """

    model_config = SettingsConfigDict(extra="forbid")

    # F46 Phase 1 — direct Kite Connect REST client + daily login (no secrets here).
    kite_api_base_url: str = "https://api.kite.trade"
    kite_login_url: str = "https://kite.zerodha.com/connect/login"
    kite_credentials_file: str = "zerodha-api-key.env"
    kite_session_file: str = "zerodha-access-token.json"
    kite_timeout_seconds: float = 5.0
    kite_instruments_timeout_seconds: float = 20.0
    kite_login_state_ttl_seconds: int = 300
    kite_session_expiry_hour_ist: int = 6
    kite_post_login_redirect: str = "/dashboard/fno.html"
    kite_callback_path: str = "/api/v1/kite/callback"
    # F52 Phase 2 — kite_gateway standalone service (port 8002). KITE_GATEWAY_KEY comes from env.
    kite_gateway_url: str = "http://localhost:8002"
    kite_gateway_timeout_seconds: float = 10.0
    # F46 Phase 2 — Manoeuvre live view: Kite /quote symbol of each supported underlying's index.
    # Keys are the supported underlyings (upper-case); anything else is ``unsupported_underlying``.
    kite_index_quote_symbols: dict[str, str] = Field(
        default_factory=lambda: {"NIFTY": "NSE:NIFTY 50", "BANKNIFTY": "NSE:NIFTY BANK"})

    @field_validator("kite_index_quote_symbols")
    @classmethod
    def _index_symbols_valid(cls, v: dict[str, str]) -> dict[str, str]:
        """Keys ``^[A-Z]{1,20}$``; values ``EXCHANGE:SYMBOL`` as Kite's /quote accepts them."""
        for k, sym in v.items():
            if not re.fullmatch(r"[A-Z]{1,20}", k):
                raise ValueError(f"invalid underlying key {k!r}")
            if not isinstance(sym, str) or not re.fullmatch(r"[A-Z]+:[A-Z0-9 &\-]+", sym):
                raise ValueError(f"invalid Kite quote symbol for {k}")
        return v

    @field_validator("kite_post_login_redirect", "kite_callback_path")
    @classmethod
    def _relative_path_only(cls, v: str) -> str:
        """Same-origin relative path only: one leading '/', never '//' or '/\\' (no open redirect)."""
        if not v.startswith("/") or v.startswith("//") or v.startswith("/\\") or "://" in v:
            raise ValueError("must be a relative path starting with a single '/'")
        return v

    @field_validator("kite_timeout_seconds", "kite_instruments_timeout_seconds",
                     "kite_gateway_timeout_seconds")
    @classmethod
    def _positive_timeout(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("timeout must be > 0")
        return v

    @field_validator("kite_login_state_ttl_seconds")
    @classmethod
    def _positive_ttl(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("login state TTL must be > 0")
        return v

    @field_validator("kite_session_expiry_hour_ist")
    @classmethod
    def _hour_range(cls, v: int) -> int:
        if not 0 <= v <= 23:
            raise ValueError("expiry hour must be 0..23")
        return v


class ManoeuvreHistorySettings(BaseSettings):
    """F47 Phase 1 — Manoeuvre event history (``manoeuvre_history:`` in the YAML config).

    ``roll_window_trading_days``: a close and the replacing open form a roll when they are at most
    this many NSE trading days apart. ``kite_fetch_ttl_seconds``: how long one Kite read
    (trades / orders / positions / instruments / quote) is shared by the per-tile capture tasks
    of one Refresh. ``console_backfill_enabled`` / ``console_user_ids``: the F42 Console import
    back-fills events only when enabled, and (when the list is not empty) only for those users.

    F47 Phase 2 — behaviour analytics (``GET /api/v1/experience/fno/manoeuvre/behaviour``):
    ``min_rolls`` / ``min_exits`` / ``min_loss_episodes`` / ``min_closed_groups`` are the minimum
    history (Q3) before a pattern returns numbers; below it the pattern is
    ``not_enough_history`` (``no_history`` at 0) with its count and the count it needs.
    ``roll_tested_band_pct``: a rolled leg is ``tested`` when the capture spot is beyond its
    strike or within this fraction of it (CE ``(spot-K)/K``, PE ``(K-spot)/K`` >= -band).
    ``exit_dte_buckets``: inclusive upper bounds of the exit DTE buckets (ascending, >= 0; the
    last bucket is open-ended). ``early_exit_min_dte``: a profitable exit at or above this DTE
    counts as early profit taking. ``loss_trigger_pnl``: a group is red when
    ``pnl_now < -loss_trigger_pnl``. ``loss_response_window_trading_days``: trading days after
    the red day searched for the response. ``close_pnl_max_gap_trading_days``: how many trading
    days before expiry the P&L-at-close row of an expired group may be (0 = expiry day only).
    """

    model_config = SettingsConfigDict(extra="forbid")

    roll_window_trading_days: int = Field(default=5, ge=0, le=60)
    kite_fetch_ttl_seconds: float = Field(default=20.0, ge=0, le=600)
    console_backfill_enabled: bool = True
    console_user_ids: list[str] = Field(default_factory=list)
    # F47 Phase 2 — behaviour analytics thresholds (Q3 resolved, see REQUIREMENTS.md).
    min_rolls: int = Field(default=3, ge=1, le=1000)
    min_exits: int = Field(default=5, ge=1, le=1000)
    min_loss_episodes: int = Field(default=3, ge=1, le=1000)
    min_closed_groups: int = Field(default=5, ge=1, le=1000)
    roll_tested_band_pct: float = Field(default=0.01, ge=0, le=0.2)
    exit_dte_buckets: list[int] = Field(default_factory=lambda: [0, 2, 7, 14])
    early_exit_min_dte: int = Field(default=3, ge=0, le=60)
    loss_trigger_pnl: float = Field(default=0.0, ge=0)
    loss_response_window_trading_days: int = Field(default=5, ge=1, le=30)
    close_pnl_max_gap_trading_days: int = Field(default=0, ge=0, le=5)

    @field_validator("exit_dte_buckets")
    @classmethod
    def _buckets_ascending(cls, v: list[int]) -> list[int]:
        if not v or len(v) > 10:
            raise ValueError("exit_dte_buckets must have 1 to 10 bounds")
        if any(b < 0 for b in v) or any(b2 <= b1 for b1, b2 in zip(v, v[1:])):
            raise ValueError("exit_dte_buckets must be >= 0 and strictly ascending")
        return v


class TradeAnalysisSettings(BaseSettings):
    """F42 FnO Trade Analysis scope: which underlyings / expiry months are analysed."""

    model_config = SettingsConfigDict(extra="forbid")

    underlyings: list[str] = ["NIFTY", "BANKNIFTY"]
    expiry_months: list[int] = [4, 5, 6, 7, 8, 9, 10, 11]
    # Month filter is month-number only; expiry_year pins the year it applies to.
    expiry_year: int = 2026
    # Read-side analysis window start (import itself always keeps everything in the files).
    date_from: date = date(2026, 7, 1)
    # F42 Phase 2 Console import limits (enforced server-side, exposed to the UI via import-status).
    import_max_file_bytes: int = 10 * 1024 * 1024
    import_max_files: int = 10
    import_max_total_bytes: int = 25 * 1024 * 1024
    import_allowed_extensions: list[str] = [".csv", ".xlsx"]
    import_max_rows: int = 200000
    # F58 trade sheet upload (any layout); xlsx zip guards are shared with the Console import.
    upload_max_file_bytes: int = 10 * 1024 * 1024
    upload_max_rows: int = 50000
    upload_max_cols: int = 100
    upload_max_datasets: int = 5
    upload_allowed_extensions: list[str] = [".csv", ".xlsx"]
    upload_preview_rows: int = 200          # readable rows returned by preview (counts cover all)
    upload_max_errors: int = 100            # row errors returned by preview
    upload_rate_limit: str = "30/minute"    # per client, inspect / preview / save
    # XLSX zip-bomb guards (checked before openpyxl opens the workbook).
    import_max_uncompressed_bytes: int = 100 * 1024 * 1024
    import_max_zip_ratio: int = 100
    # Optional underlying-name normalisation, e.g. {"NIFTY BANK": "BANKNIFTY"}.
    symbol_aliases: dict[str, str] = {}
    # F42 Phase 3 analytics thresholds (all analysis numbers are reproducible from these).
    analytics_recon_tolerance_inr: float = 1.0
    expiry_settlement: Literal["spot_intrinsic", "off"] = "spot_intrinsic"
    turn_threshold_pct: float = 1.0
    adverse_spot_pct: float = 0.5
    burst_window_minutes: int = 30
    burst_min_fills: int = 3
    reentry_window_minutes: int = 30
    low_cash_threshold_inr: float = 50000.0
    debit_streak_min_days: int = 3
    loser_mark_max_stale_days: int = 5
    stop_loss_multiples: list[float] = [1.0, 1.5, 2.0]
    suggestion_percentile: int = 75
    suggestion_min_closed_trades: int = 10
    cooling_off_min_minutes: int = 15
    cooling_off_max_minutes: int = 120
    analytics_min_timestamp_coverage: float = 0.8
    analytics_max_rows: int = 200
    observation_high_churn_pct: float = 50.0
    # F42 P6 build-up chain story: chains that carry per-fill steps, and the per-chain step budget.
    chain_story_top_n: int = 3
    chain_steps_max: int = 40
    # F42 P3 advisory: thresholds formerly hard-coded in the analytics modules (defaults unchanged).
    holding_bucket_edges_minutes: list[int] = [5, 30, 120]   # same-day holding bucket edges
    spot_stale_days: int = 5                # spot history older than this (days) => market-turn "stale"
    spot_pad_days: int = 7                  # spot look-back before the first fill / window start
    ledger_sign_tolerance_frac: float = 0.001   # ledger balance-sign match tolerance (fraction of flow)
    ledger_sign_min_tolerance_inr: float = 1.0  # ... floored at this many INR
    ledger_sign_match_cutoff: float = 0.6   # share of ledger days that must agree to accept a sign
    stop_multiple_step: float = 0.25        # rounding step of the suggested stop multiple
    # F42 P4 Spot-vs-P&L view thresholds.
    spot_flat_band_pct: float = 0.25        # |spot return| below this is a flat day
    spot_rel_min_days: int = 20             # min spot days for the all-days correlation
    spot_rel_min_closing_days: int = 10     # min closing days for the closing-days correlation
    spot_rel_min_bucket_days: int = 5       # min days for a direction / big-move / expiry bucket
    spot_rel_min_bias_days: int = 10        # min scored (with + against) days for a bias verdict
    spot_rel_ci_z: float = 1.96             # z for the no-correlation band and the Wilson interval
    sheet_snapshot_stale_days: int = 5      # P&L-sheet unrealised snapshot older than spot by more => stale
    expiry_proximity_days: int = 2          # entries within this many days of expiry (what-if rule)
    spot_series_max_points: int = 400       # chart-array ceiling (stats use the full window)
    spot_obs_max: int = 6                   # max observations per underlying block
    spot_obs_concentration_pct: float = 60.0    # big-move-day share of total loss that is reported
    # F42 P5 bundled synthetic sample data ("Load sample data").  The files are committed under
    # data/input/<sample_dir>/ and shipped by the deploy rsync; nothing is generated at request time.
    sample_enabled: bool = True             # operator kill switch (false hides the card and refuses the POST)
    sample_dir: str = "sample/fno"          # relative to data.input_dir
    sample_file_prefix: str = "SAMPLE_"     # reserved upload-name prefix (only the sample loader may use it)
    # F57 Roll ledger (a roll = close + open in the same underlying / CE-PE / side at a new strike or expiry).
    roll_window_minutes: int = 15           # max gap between the closing and the opening fill (either order)
    roll_cross_day: bool = False            # false: a chain continues within one trade date only
    roll_chain_max_idle_days: int = 5       # cross-day chains: max days between a leg opening and being rolled
    roll_qty_match_tolerance_pct: float = 0.0   # 0 = quantities must match exactly to be a full roll
    roll_min_strike_change_pct: float = 0.0     # same-expiry strike moves smaller than this are not rolls
    roll_chains_max: int = 100              # chain rows returned (worst first)
    roll_win_scratch_abs_inr: float = 1.0   # a net within this of zero counts as scratch / break-even
    roll_min_chains: int = 3                # fewer chains than this => verdict insufficient_sample

    @field_validator("holding_bucket_edges_minutes")
    @classmethod
    def _edges_ascending(cls, v: list[int]) -> list[int]:
        if len(v) != 3 or v[0] <= 0 or not v[0] < v[1] < v[2]:
            raise ValueError("holding_bucket_edges_minutes must be three ascending positive minutes")
        return v

    @field_validator("expiry_months")
    @classmethod
    def _months_valid(cls, v: list[int]) -> list[int]:
        if not v or any(not 1 <= m <= 12 for m in v) or any(a >= b for a, b in zip(v, v[1:])):
            raise ValueError("expiry_months must be a non-empty, strictly ascending, unique list of months 1-12")
        return v

    @field_validator("spot_flat_band_pct", "sheet_snapshot_stale_days", "expiry_proximity_days")
    @classmethod
    def _spot_non_negative(cls, v: float) -> float:
        if v < 0:
            raise ValueError("value must be >= 0")
        return v

    @field_validator("spot_rel_min_days", "spot_rel_min_closing_days")
    @classmethod
    def _spot_min_three(cls, v: int) -> int:
        if v < 3:
            raise ValueError("minimum sample days must be >= 3")
        return v

    @field_validator("spot_rel_min_bucket_days", "spot_rel_min_bias_days", "spot_obs_max")
    @classmethod
    def _spot_min_one(cls, v: int) -> int:
        if v < 1:
            raise ValueError("value must be >= 1")
        return v

    @field_validator("spot_rel_ci_z")
    @classmethod
    def _spot_z_positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("spot_rel_ci_z must be > 0")
        return v

    @field_validator("roll_window_minutes", "roll_chains_max", "roll_min_chains")
    @classmethod
    def _roll_positive_int(cls, v: int) -> int:
        if v < 1:
            raise ValueError("value must be >= 1")
        return v

    @field_validator("roll_chain_max_idle_days")
    @classmethod
    def _roll_idle_days(cls, v: int) -> int:
        if v < 0:
            raise ValueError("roll_chain_max_idle_days must be >= 0")
        return v

    @field_validator("roll_qty_match_tolerance_pct", "roll_min_strike_change_pct", "roll_win_scratch_abs_inr")
    @classmethod
    def _roll_non_negative(cls, v: float) -> float:
        if v < 0:
            raise ValueError("value must be >= 0")
        return v

    @field_validator("sample_dir")
    @classmethod
    def _sample_dir_relative(cls, v: str) -> str:
        parts = [p for p in v.replace("\\", "/").split("/") if p]
        if not parts or v.startswith(("/", "\\")) or ".." in parts or ":" in v:
            raise ValueError("sample_dir must be a non-empty relative path without '..'")
        return v

    @field_validator("sample_file_prefix")
    @classmethod
    def _sample_prefix_plain(cls, v: str) -> str:
        if not v or len(v) > 32 or any(c in v for c in "/\\:") or v != v.strip():
            raise ValueError("sample_file_prefix must be a short plain prefix (no path characters)")
        return v

    @field_validator("spot_series_max_points")
    @classmethod
    def _spot_series_min(cls, v: int) -> int:
        if v < 30:
            raise ValueError("spot_series_max_points must be >= 30")
        return v

    @field_validator("spot_obs_concentration_pct")
    @classmethod
    def _spot_pct_range(cls, v: float) -> float:
        if not 0.0 <= v <= 100.0:
            raise ValueError("spot_obs_concentration_pct must be within 0..100")
        return v

    @field_validator("ledger_sign_match_cutoff")
    @classmethod
    def _cutoff_unit(cls, v: float) -> float:
        if not 0.5 < v <= 1.0:
            raise ValueError("ledger_sign_match_cutoff must be within (0.5, 1]")
        return v

    @field_validator("spot_stale_days", "spot_pad_days")
    @classmethod
    def _days_nonneg(cls, v: int) -> int:
        if v < 0:
            raise ValueError("day counts must be >= 0")
        return v

    @field_validator("ledger_sign_tolerance_frac", "ledger_sign_min_tolerance_inr", "stop_multiple_step")
    @classmethod
    def _positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("value must be > 0")
        return v

    @field_validator("analytics_min_timestamp_coverage")
    @classmethod
    def _coverage_unit(cls, v: float) -> float:
        if not 0.0 <= v <= 1.0:
            raise ValueError("analytics_min_timestamp_coverage must be within [0, 1]")
        return v

    @field_validator("suggestion_percentile")
    @classmethod
    def _percentile_range(cls, v: int) -> int:
        if not 1 <= v <= 99:
            raise ValueError("suggestion_percentile must be within 1..99")
        return v

    @field_validator("stop_loss_multiples")
    @classmethod
    def _multiples_positive(cls, v: list[float]) -> list[float]:
        if not v or any(m <= 0 for m in v):
            raise ValueError("stop_loss_multiples must be a non-empty list of values > 0")
        return v

    @field_validator("burst_min_fills", "debit_streak_min_days", "analytics_max_rows",
                     "suggestion_min_closed_trades")
    @classmethod
    def _count_min_one(cls, v: int) -> int:
        if v < 1:
            raise ValueError("count thresholds must be >= 1")
        return v

    @field_validator("analytics_recon_tolerance_inr", "turn_threshold_pct", "adverse_spot_pct",
                     "burst_window_minutes", "reentry_window_minutes", "low_cash_threshold_inr",
                     "loser_mark_max_stale_days", "cooling_off_min_minutes",
                     "cooling_off_max_minutes", "observation_high_churn_pct")
    @classmethod
    def _threshold_non_negative(cls, v: float) -> float:
        if v < 0:
            raise ValueError("thresholds must be >= 0")
        return v

    @field_validator("chain_story_top_n")
    @classmethod
    def _chain_top_n_bounds(cls, v: int) -> int:
        if not 1 <= v <= 5:
            raise ValueError("chain_story_top_n must be within 1..5")
        return v

    @field_validator("chain_steps_max")
    @classmethod
    def _chain_steps_bounds(cls, v: int) -> int:
        if not 5 <= v <= 100:
            raise ValueError("chain_steps_max must be within 5..100")
        return v

    @model_validator(mode="after")
    def _cooling_order(self) -> "TradeAnalysisSettings":
        if self.cooling_off_min_minutes > self.cooling_off_max_minutes:
            raise ValueError("cooling_off_min_minutes must be <= cooling_off_max_minutes")
        return self


class SecuritySettings(BaseSettings):
    """
    Security settings.

    jwt_secret is sourced exclusively from the RITA_JWT_SECRET environment
    variable and is never loaded from YAML.  In staging/production, the
    absence of this variable raises a ValueError at startup.
    """

    model_config = SettingsConfigDict(extra="forbid", env_prefix="RITA_")

    jwt_secret: SecretStr = Field(
        default=SecretStr("dev-secret-change-in-prod"),
        validation_alias="RITA_JWT_SECRET",
    )
    jwt_algorithm: str = "HS256"
    jwt_expiry_minutes: int = 60
    cors_origins: list[str] = ["http://localhost:8000"]

    google_client_id: str = Field(
        default="",
        validation_alias="RITA_GOOGLE_CLIENT_ID"
    )
    google_client_secret: SecretStr = Field(
        default=SecretStr(""),
        validation_alias="RITA_GOOGLE_CLIENT_SECRET",
    )
    base_url: str = Field(
        default="",
        validation_alias="RITA_BASE_URL",
    )


class RetirementLocationPreset(BaseSettings):
    """F43 "What I Need" location preset: currency + the default plan inputs.

    ``defaults`` is the camelCase ``RetirementPlanInputs`` shape (rates as fractions);
    it is validated by the schema when served, not here (keeps config free of schema imports).
    """

    model_config = SettingsConfigDict(extra="forbid")

    currency: str = "EUR"
    defaults: dict[str, Any] = {}


class ScenarioSpreadSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="forbid")

    pessimistic: float = -0.02
    optimistic: float = 0.02


class RetirementPlanSettings(BaseSettings):
    """F43 retirement plan presets (``retirement_plan:`` in base.yaml)."""

    model_config = SettingsConfigDict(extra="forbid")

    default_location: str = "europe"
    locations: dict[str, RetirementLocationPreset] = {}
    scenario_spread: ScenarioSpreadSettings = ScenarioSpreadSettings()


class ModelLineage(BaseSettings):
    """F44 P3: one registered per-instrument model lineage (``goal_selection.model_lineages``)."""

    model_config = SettingsConfigDict(extra="forbid")

    name: str
    engine: str = "ddqn_v2"
    # zip file name under <model.path>/<INST>/; {inst} = lower id.  A pattern with ``*`` matches several
    # files (a pipeline run id is in the name): the newest wins.
    pattern: str
    source: str = ""                  # training script (repo-relative) the split is parsed from
    # How the model's windows are known.  "dates": fixed dates the training script uses (all four set).
    # "fractions": the DS pipeline's ``temporal_split`` (train / val / test by row count) reproduced on the
    # bars that existed the day the model was trained, so the windows differ per model.
    split_rule: Literal["dates", "fractions"] = "dates"
    train_end: date | None = None
    val_start: date | None = None
    val_end: date | None = None
    backtest_start: date | None = None
    train_frac: float = Field(default=0.70, gt=0, lt=1)
    val_frac: float = Field(default=0.15, gt=0, lt=1)
    # fractions only: the derived training end is pushed this many bars later (a safe side: the
    # reconstruction can be a few bars off if the price history changed since the model was trained)
    margin_bars: int = Field(default=5, ge=0)

    @model_validator(mode="after")
    def _dates_rule_needs_dates(self) -> "ModelLineage":
        if self.split_rule == "dates" and None in (self.train_end, self.val_start, self.val_end,
                                                   self.backtest_start):
            raise ValueError("a 'dates' lineage needs train_end, val_start, val_end and backtest_start")
        return self


class GoalSelectionSettings(BaseSettings):
    """F44 P3 goal-driven selection (``goal_selection:`` in base.yaml)."""

    model_config = SettingsConfigDict(extra="forbid")

    warm_on_startup: bool = True
    max_reselections_per_year: int = Field(default=2, ge=0)
    model_lineages: list[ModelLineage] = []


class JarvisAstaSettings(BaseSettings):
    """F44 P4 (rev 1 B5): ASTA engine for the Jarvis portfolio page.  No dates and no levels:
    the window is derived at runtime from the training dataset (``temporal_split``) and checked
    against the training record."""

    model_config = SettingsConfigDict(extra="forbid")

    enabled: bool = True
    warm_on_startup: bool = True
    model_pattern: str = "rita_ddqn_asta_{inst}_*.zip"   # under <model.path>/<INST>/
    dataset: str = "asta_labeled_dataset.csv"             # under <data.input_dir>/<INST>/
    instruments_from: str = "models present"
    display_months: int = Field(default=12, ge=1, le=60)  # UX: signals-only window (N3)


class JarvisSettings(BaseSettings):
    """F44 P4 Jarvis module (``jarvis:`` in base.yaml).  Classifier + UX settings only."""

    model_config = SettingsConfigDict(extra="forbid")

    # The existing chat classifier's cosine-confidence threshold (classifier.CONFIDENCE_THRESHOLD),
    # reused for the journey seed index — a classifier setting, not a trading level (rev 1 A1).
    intent_threshold: float = Field(default=0.42, gt=0, lt=1)
    session_idle_minutes: int = Field(default=30, ge=1)
    max_message_chars: int = Field(default=500, ge=1, le=4000)
    history_messages: int = Field(default=50, ge=1, le=500)
    asta: JarvisAstaSettings = JarvisAstaSettings()


class FnoStudySettings(BaseSettings):
    """FnO Study page put hedge (``fno_study:`` in base.yaml)."""

    model_config = SettingsConfigDict(extra="forbid")

    # Rolling 63-day returns (closes before the buy date) used for the 1-sigma put strike.
    sigma_lookback: int = Field(default=504, ge=63)


class RiskRewardSettings(BaseSettings):
    """FnO Risk-Reward Setup (Feature 61): hand-entered paper trades."""

    model_config = SettingsConfigDict(extra="forbid")

    instruments: list[str] = ["NIFTY", "BANKNIFTY"]
    start_date: date = date(2024, 12, 31)
    swing_target: bool = True    # buy target = last swing top above the entry price (Dow theory)
    auto_dow: bool = True        # trades are generated from prices by the Dow rules (Day / Week / Month)


class SkillHistorySettings(BaseSettings):
    """Agent Builds skill file history, read from GitHub. Off while ``token`` is empty."""

    model_config = SettingsConfigDict(extra="forbid")

    repo: str = "san-work-ravionics/riia-agentic-firm"
    branch: str = "main"
    token: SecretStr = SecretStr("")  # RITA_SKILL_HISTORY_TOKEN: read-only, that repo only
    cache_seconds: int = Field(default=3600, ge=60)


# ---------------------------------------------------------------------------
# Root Settings
# ---------------------------------------------------------------------------

class DailyStopLoss(BaseSettings):
    bull: float
    bear: float


class FnoScenarioSettings(BaseSettings):
    """Hand-entered daily stop-losses shown beside the calculated one on FnO Scenarios."""

    daily_sl: dict[str, DailyStopLoss] = {}


class StopLossReference(BaseSettings):
    """A bar shown beside today's model stop for comparison only; never a model input."""

    model_config = SettingsConfigDict(extra="forbid")

    date: str
    field: Literal["Low", "High"]


class DataSplitSettings(BaseSettings):
    """The one train / test / validation split every model uses (``data_splits:`` in base.yaml)."""

    model_config = SettingsConfigDict(extra="forbid")

    train_end: str = "2022-12-31"
    test_start: str = "2023-01-01"
    test_end: str = "2024-12-31"
    validation_start: str = "2025-01-01"
    validation_end: str = "2026-12-31"


class StopLossSettings(BaseSettings):
    """Feature 60 stop-loss model (``stoploss:`` in base.yaml)."""

    model_config = SettingsConfigDict(extra="forbid")

    instruments: list[str] = []
    # the stop model picks its threshold on select_start..data_splits.train_end; all other dates
    # come from data_splits
    select_start: str = "2021-01-01"

    @property
    def train_end(self) -> str:
        return get_settings().data_splits.train_end

    @property
    def test_start(self) -> str:
        return get_settings().data_splits.test_start

    @property
    def test_end(self) -> str:
        return get_settings().data_splits.test_end

    @property
    def validation_start(self) -> str:
        return get_settings().data_splits.validation_start

    lookback: int = Field(default=120, ge=20)
    hold_horizon: int = Field(default=5, ge=1)
    high_volume_ratio: float = Field(default=1.2, gt=0)
    p_min_grid: list[float] = [0.5, 0.6, 0.7, 0.8]
    cost_bps: float = Field(default=10, ge=0)
    min_test_trades: int = Field(default=20, ge=1)
    refresh_on_build: bool = True
    refresh_days: int = Field(default=90, ge=5)
    bar_complete_after: str = "18:00"   # Europe/Amsterdam
    reference_levels: dict[str, StopLossReference] = {}


class Settings(BaseSettings):
    """
    Root application settings.

    Constructed by loading base.yaml and deep-merging the environment-specific
    YAML on top.  Secrets are injected from environment variables only.
    """

    model_config = SettingsConfigDict(extra="forbid")

    app: AppSettings = AppSettings()
    server: ServerSettings = ServerSettings()
    data: DataSettings = DataSettings()
    model: ModelSettings = ModelSettings()
    chat: ChatSettings = ChatSettings()
    instruments: InstrumentsSettings = InstrumentsSettings()
    optimizer: OptimizerSettings = OptimizerSettings()
    security: SecuritySettings = SecuritySettings()
    database: DatabaseSettings = DatabaseSettings()
    integrations: IntegrationsSettings = IntegrationsSettings()
    trade_analysis: TradeAnalysisSettings = TradeAnalysisSettings()
    manoeuvre_history: ManoeuvreHistorySettings = ManoeuvreHistorySettings()
    retirement_plan: RetirementPlanSettings = RetirementPlanSettings()
    goal_selection: GoalSelectionSettings = GoalSelectionSettings()
    jarvis: JarvisSettings = JarvisSettings()
    fno_study: FnoStudySettings = FnoStudySettings()
    fno_scenarios: FnoScenarioSettings = FnoScenarioSettings()
    risk_reward: RiskRewardSettings = RiskRewardSettings()
    data_splits: DataSplitSettings = DataSplitSettings()
    skill_history: SkillHistorySettings = SkillHistorySettings()
    stoploss: StopLossSettings = StopLossSettings()

    # The active environment name (informational — used during construction).
    env: str = "development"

    @classmethod
    def _load_yaml_config(cls) -> dict[str, Any]:
        """Load and merge base + environment-specific YAML config."""
        rita_env = os.environ.get("RITA_ENV", "development").lower()

        base_path = _CONFIG_DIR / "base.yaml"
        env_path = _CONFIG_DIR / f"{rita_env}.yaml"

        with base_path.open() as fh:
            merged: dict[str, Any] = yaml.safe_load(fh) or {}

        if env_path.exists():
            with env_path.open() as fh:
                env_cfg: dict[str, Any] = yaml.safe_load(fh) or {}
            merged = _deep_merge(merged, env_cfg)

        # Strip jwt_secret from YAML if it accidentally appears — secrets come
        # from env vars only.
        merged.get("security", {}).pop("jwt_secret", None)

        # ── Data / model path env-var overrides ───────────────────────────────
        # RITA_DATA_INPUT_DIR, RITA_DATA_OUTPUT_DIR, RITA_MODEL_PATH take
        # precedence over both base.yaml and the environment YAML.  Set them
        # in start.py (or your shell) to point at the real data directories
        # without touching any YAML file.
        if (v := os.environ.get("RITA_DATA_RAW_DIR")):
            merged.setdefault("data", {})["raw_dir"] = v
        if (v := os.environ.get("RITA_DATA_INPUT_DIR")):
            merged.setdefault("data", {})["input_dir"] = v
        if (v := os.environ.get("RITA_DATA_OUTPUT_DIR")):
            merged.setdefault("data", {})["output_dir"] = v
        if (v := os.environ.get("RITA_MODEL_PATH")):
            merged.setdefault("model", {})["path"] = v
        if (v := os.environ.get("RITA_CHAT_EMBED_MODEL_PATH")):
            merged.setdefault("chat", {})["embed_model_path"] = v
        # F44 P3: RITA_GOAL_WARM_ON_STARTUP=0 turns the model-run warm-up thread off (tests).
        if (v := os.environ.get("RITA_GOAL_WARM_ON_STARTUP")) is not None:
            merged.setdefault("goal_selection", {})["warm_on_startup"] = v.strip().lower() in (
                "1", "true", "yes", "on")

        if (v := os.environ.get("RITA_SKILL_HISTORY_TOKEN")):
            merged.setdefault("skill_history", {})["token"] = v

        merged["env"] = rita_env
        return merged

    @model_validator(mode="before")
    @classmethod
    def _build_from_yaml(cls, values: Any) -> Any:
        """Pre-populate field values from YAML before env-var overrides apply."""
        if not isinstance(values, dict):
            return values

        yaml_cfg = cls._load_yaml_config()

        # Merge YAML into any explicitly passed values (passed values win).
        merged = _deep_merge(yaml_cfg, values)

        # Explicitly inject security env vars — pydantic-settings doesn't re-read
        # env when a nested BaseSettings is constructed via model_validate from a
        # parent dict (the normal path when Settings() is called).
        # Keys must match validation_alias (not the Python field name) because
        # SecuritySettings uses validation_alias without populate_by_name=True.
        _SEC_ENV_VARS = [
            "RITA_JWT_SECRET",
            "RITA_GOOGLE_CLIENT_ID",
            "RITA_GOOGLE_CLIENT_SECRET",
            "RITA_BASE_URL",
        ]
        sec_overrides = {e: os.environ[e] for e in _SEC_ENV_VARS if e in os.environ}
        if sec_overrides:
            merged.setdefault("security", {}).update(sec_overrides)

        return merged

    @model_validator(mode="after")
    def _validate_secrets(self) -> "Settings":
        """Enforce that RITA_JWT_SECRET is set in non-development environments."""
        if self.env in ("staging", "production"):
            secret_val = self.security.jwt_secret.get_secret_value()
            if not secret_val or secret_val == "dev-secret-change-in-prod":
                raise ValueError(
                    f"RITA_JWT_SECRET environment variable must be set to a strong "
                    f"secret in the '{self.env}' environment."
                )
            if len(secret_val) < 32:
                raise ValueError(
                    "RITA_JWT_SECRET must be at least 32 characters long."
                )
        return self


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

settings: Settings = Settings()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached Settings singleton (use with FastAPI Depends)."""
    return settings
