"""F58 uploaded trade sheets: personal_fno_upload_sets / personal_fno_upload_trades

Revision ID: 20261224_f58_trade_uploads
Revises: 20261210_add_api_call_log_index
Create Date: 2026-12-24 09:00:00.000000

Additive: two new tables, nothing existing changes.  Inspector-guarded (the app also runs
create_all at startup), safe to re-run.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261224_f58_trade_uploads"
down_revision: Union[str, Sequence[str], None] = "20261210_add_api_call_log_index"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SETS = "personal_fno_upload_sets"
_TRADES = "personal_fno_upload_trades"


def _money() -> sa.Numeric:
    return sa.Numeric(18, 4)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if _SETS not in existing:
        op.create_table(
            _SETS,
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(), nullable=False),
            sa.Column("name", sa.String(), nullable=False),
            sa.Column("file_name", sa.String(), nullable=False),
            sa.Column("file_sha256", sa.String(64), nullable=False),
            sa.Column("rows_saved", sa.Integer(), nullable=False),
            sa.Column("rows_rejected", sa.Integer(), nullable=False),
            sa.Column("date_from", sa.Date(), nullable=False),
            sa.Column("date_to", sa.Date(), nullable=False),
            sa.Column("underlyings", sa.Text(), nullable=False),
            sa.Column("expiry_months", sa.Text(), nullable=False),
            sa.Column("time_status", sa.String(), nullable=False),
            sa.Column("has_charges", sa.Boolean(), nullable=False),
            sa.Column("charges_total", _money(), nullable=True),
            sa.Column("has_lot_sizes", sa.Boolean(), nullable=False),
            sa.Column("futures_rows", sa.Integer(), nullable=False),
            sa.Column("no_expiry_day_rows", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                      server_default=sa.func.now()),
            sa.UniqueConstraint("user_id", "file_sha256", name="uq_personal_fno_upload_sets_file"),
        )
    if _TRADES not in existing:
        op.create_table(
            _TRADES,
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("upload_id", sa.String(), sa.ForeignKey(f"{_SETS}.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("user_id", sa.String(), nullable=False),
            sa.Column("row_seq", sa.Integer(), nullable=False),
            sa.Column("source_row", sa.Integer(), nullable=False),
            sa.Column("symbol", sa.String(), nullable=False),
            sa.Column("underlying", sa.String(), nullable=False),
            sa.Column("instrument_type", sa.String(), nullable=False),
            sa.Column("strike", _money(), nullable=True),
            sa.Column("expiry_date", sa.Date(), nullable=True),
            sa.Column("expiry_ym", sa.String(7), nullable=False),
            sa.Column("trade_date", sa.Date(), nullable=False),
            sa.Column("order_execution_time", sa.DateTime(), nullable=True),
            sa.Column("trade_type", sa.String(), nullable=False),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.Column("price", _money(), nullable=False),
            sa.Column("charges", _money(), nullable=True),
            sa.Column("lot_size", sa.Integer(), nullable=True),
            sa.Column("trade_id", sa.String(), nullable=False),
            sa.Column("order_id", sa.String(), nullable=False),
            sa.UniqueConstraint("upload_id", "row_seq", name="uq_personal_fno_upload_trades_seq"),
        )
        op.create_index("ix_personal_fno_upload_trades_scope", _TRADES,
                        ["user_id", "upload_id", "trade_date"])


def downgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if _TRADES in existing:
        op.drop_table(_TRADES)
    if _SETS in existing:
        op.drop_table(_SETS)
