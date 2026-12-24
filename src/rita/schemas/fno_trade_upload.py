"""Pydantic contracts for F58 trade sheet upload.  Dates and times are ISO strings.

PERSONAL DATA: these payloads are built from the caller's own file and rows only.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

Format = Literal["dmy", "mdy", "ymd"]
_COLUMN_FIELDS = ("symbol", "underlying", "expiry", "strike", "option_type", "trade_date",
                  "trade_time", "side", "quantity", "price", "charges", "lot_size",
                  "entry_price", "exit_price", "pnl", "strategy", "status", "expiry_type", "segment")
Layout = Literal["fills", "round_trip"]


class UploadMapping(BaseModel):
    """Column mapping confirmed by the user.  ``header_row`` is the 1-based file row."""

    model_config = ConfigDict(extra="forbid")

    layout: Layout = "fills"      # round_trip: one row carries both entry and exit
    sheet: Optional[str] = Field(default=None, max_length=100)
    header_row: Optional[int] = Field(default=None, ge=1)
    contract_mode: Literal["symbol", "split"] = "symbol"
    columns: dict[str, Optional[int]] = Field(default_factory=dict)
    date_format: Optional[Format] = None
    expiry_date_format: Optional[Format] = None
    side_mode: Literal["column", "quantity_sign"] = "column"
    side_values: dict[str, Literal["buy", "sell", "skip"]] = Field(default_factory=dict, max_length=50)
    quantity_unit: Optional[Literal["units", "lots"]] = None
    lot_sizes: dict[str, int] = Field(default_factory=dict, max_length=1000)
    row_order: Optional[Literal["oldest_first", "newest_first"]] = None

    @field_validator("columns")
    @classmethod
    def _known_columns(cls, v: dict) -> dict:
        unknown = set(v) - set(_COLUMN_FIELDS)
        if unknown:
            raise ValueError(f"unknown column fields: {sorted(unknown)}")
        return v

    @field_validator("lot_sizes")
    @classmethod
    def _positive_lots(cls, v: dict) -> dict:
        if any(not 0 < n <= 1_000_000 for n in v.values()):
            raise ValueError("lot sizes must be positive whole numbers")
        return v


class UploadLimits(BaseModel):
    max_file_bytes: int
    max_rows: int
    max_cols: int
    max_datasets: int


class ColumnInfo(BaseModel):
    index: int
    header: str
    samples: list[str] = Field(default_factory=list)


class DateExample(BaseModel):
    raw: str
    dmy: Optional[str] = None
    mdy: Optional[str] = None


class DateAnalysis(BaseModel):
    status: Literal["resolved", "ambiguous", "conflict"]
    format: Optional[Format] = None
    examples: list[DateExample] = Field(default_factory=list)


class DateAnalysisPair(BaseModel):
    trade_date: DateAnalysis
    expiry: Optional[DateAnalysis] = None


class InspectResponse(BaseModel):
    file_name: str
    sheets: list[str]
    sheet: str
    header_row: int
    columns: list[ColumnInfo]
    guess: UploadMapping
    date_analysis: DateAnalysisPair
    side_values: list[str]
    row_order_guess: Literal["oldest_first", "newest_first", "unknown"]
    limits: UploadLimits


class Note(BaseModel):
    code: str
    message: str


class Limitation(BaseModel):
    code: str
    message: str
    count: Optional[int] = None
    date: Optional[str] = None
    underlying: Optional[str] = None


class PreviewCounts(BaseModel):
    total: int = 0
    readable: int = 0
    rejected: int = 0
    not_analysed: int = 0
    exact_duplicates: int = 0


class PreviewRow(BaseModel):
    row: int
    symbol: str
    underlying: str
    instrument_type: str
    strike: Optional[float] = None
    expiry_date: Optional[str] = None
    expiry_ym: str
    trade_date: str
    trade_time: Optional[str] = None
    trade_type: str
    quantity: int
    price: float
    charges: Optional[float] = None


class RowErrorOut(BaseModel):
    row: int
    field: str
    code: str
    message: str
    value: str = ""


class RoundTripRow(BaseModel):
    """One entry-and-exit row.  ``pnl`` is the sheet's figure when it has one, else computed."""

    row: int
    symbol: str
    expiry_date: Optional[str] = None
    expiry_ym: str
    side: str
    quantity: int
    entry_price: float
    exit_price: Optional[float] = None
    pnl: Optional[float] = None
    strategy: Optional[str] = None
    status: Literal["closed", "open", "exit_missing"]


class PreviewResponse(BaseModel):
    ok: bool
    layout: Layout = "fills"
    round_trip_rows: list[RoundTripRow] = Field(default_factory=list)
    blockers: list[Note] = Field(default_factory=list)
    row_order: Literal["oldest_first", "newest_first"] = "oldest_first"   # order applied
    preview_token: str
    counts: PreviewCounts
    rows: list[PreviewRow] = Field(default_factory=list)
    errors: list[RowErrorOut] = Field(default_factory=list)
    errors_truncated: bool = False
    warnings: list[Note] = Field(default_factory=list)
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    underlyings: list[str] = Field(default_factory=list)
    lot_keys_needed: list[str] = Field(default_factory=list)
    limitations: list[Limitation] = Field(default_factory=list)
    # for the columns chosen in this mapping (they may differ from the inspect guess)
    date_analysis: Optional[DateAnalysisPair] = None
    side_values: list[str] = Field(default_factory=list)


class Dataset(BaseModel):
    id: str
    layout: Layout = "fills"
    name: str
    file_name: str
    created_at: str
    rows_saved: int
    rows_rejected: int
    date_from: str
    date_to: str
    underlyings: list[str]
    expiry_months: list[str]          # YYYY-MM
    has_time: bool
    has_charges: bool
    has_lot_sizes: bool
    limitations: list[Limitation] = Field(default_factory=list)


class UploadCommitResponse(BaseModel):
    status: Literal["saved", "refused"]
    reason: Optional[str] = None
    message: Optional[str] = None
    dataset: Optional[Dataset] = None


class UploadDeleted(BaseModel):
    sets: int
    trades: int


class UploadDeleteResponse(BaseModel):
    deleted: UploadDeleted


class UploadListResponse(BaseModel):
    datasets: list[Dataset] = Field(default_factory=list)
    max_datasets: int
    limits: UploadLimits


# ── round-trip results ────────────────────────────────────────────────────────


class RoundTripStats(BaseModel):
    """Closed trades only.  ``win_rate`` is 0..1; ``average_loss`` and ``worst`` are negative."""

    trades: int = 0
    pnl: float = 0.0
    winners: int = 0
    win_rate: Optional[float] = None
    average_win: Optional[float] = None
    average_loss: Optional[float] = None
    loss_win_ratio: Optional[float] = None
    best: Optional[float] = None
    worst: Optional[float] = None


class RoundTripTotals(RoundTripStats):
    open_count: int = 0
    open_pnl: Optional[float] = None


class RoundTripGroup(RoundTripStats):
    key: Optional[str] = None       # None: the sheet's cell was blank


class RoundTripResults(BaseModel):
    dataset_id: str
    totals: RoundTripTotals
    by_year: list[RoundTripGroup]
    by_expiry_month: list[RoundTripGroup]
    by_underlying: list[RoundTripGroup]
    by_strategy: list[RoundTripGroup] = Field(default_factory=list)
    by_expiry_type: list[RoundTripGroup] = Field(default_factory=list)
    open_positions: list[RoundTripRow] = Field(default_factory=list)
    excluded_equity_rows: int = 0
    pnl_mismatch_rows: int = 0
