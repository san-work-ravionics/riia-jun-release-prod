"""F58 round-trip uploads: personal_fno_round_trip_sets / personal_fno_round_trips

Revision ID: 20261224_f58_round_trips
Revises: 20261224_f58_trade_uploads
Create Date: 2026-12-24 12:00:00.000000

Additive: two new tables, nothing existing changes.  Inspector-guarded (the app also runs
create_all at startup), safe to re-run.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261224_f58_round_trips"
down_revision: Union[str, Sequence[str], None] = "20261224_f58_trade_uploads"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SETS = "personal_fno_round_trip_sets"
_ROWS = "personal_fno_round_trips"
_PARENT = "personal_fno_upload_sets.id"


def _money() -> sa.Numeric:
    return sa.Numeric(18, 4)


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if _SETS not in existing:
        op.create_table(
            _SETS,
            sa.Column("upload_id", sa.String(), sa.ForeignKey(_PARENT, ondelete="CASCADE"),
                      primary_key=True),
            sa.Column("user_id", sa.String(), nullable=False),
            sa.Column("excluded_equity_rows", sa.Integer(), nullable=False),
            sa.Column("pnl_mismatch_rows", sa.Integer(), nullable=False),
        )
    if _ROWS not in existing:
        op.create_table(
            _ROWS,
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("upload_id", sa.String(), sa.ForeignKey(_PARENT, ondelete="CASCADE"),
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
            sa.Column("side", sa.String(), nullable=False),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.Column("entry_price", _money(), nullable=False),
            sa.Column("exit_price", _money(), nullable=True),
            sa.Column("pnl", _money(), nullable=True),
            sa.Column("strategy", sa.String(), nullable=True),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("expiry_type", sa.String(), nullable=True),
            sa.UniqueConstraint("upload_id", "row_seq", name="uq_personal_fno_round_trips_seq"),
        )
        op.create_index("ix_personal_fno_round_trips_scope", _ROWS, ["user_id", "upload_id"])


def downgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if _ROWS in existing:
        op.drop_table(_ROWS)
    if _SETS in existing:
        op.drop_table(_SETS)
