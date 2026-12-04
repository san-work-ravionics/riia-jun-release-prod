"""add kite_daily_candles table (Experiment NIFTY 50 history, topped up from Kite)

Revision ID: 20261204_add_kite_daily_candles
Revises: 20261128_add_man_events
Create Date: 2026-12-04 12:00:00.000000

Additive only: creates kite_daily_candles. No existing tables are modified. Inspector-guarded,
so the upgrade and the downgrade can run twice.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261204_add_kite_daily_candles"
down_revision: Union[str, Sequence[str], None] = "20261128_add_man_events"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema: create kite_daily_candles."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "kite_daily_candles" not in inspector.get_table_names():
        op.create_table(
            "kite_daily_candles",
            sa.Column("instrument_token", sa.Integer(), nullable=False),
            sa.Column("date", sa.Date(), nullable=False),
            sa.Column("open", sa.Float(), nullable=False),
            sa.Column("high", sa.Float(), nullable=False),
            sa.Column("low", sa.Float(), nullable=False),
            sa.Column("close", sa.Float(), nullable=False),
            sa.Column("volume", sa.BigInteger(), nullable=True),
            sa.Column("fetched_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.PrimaryKeyConstraint("instrument_token", "date"),
        )


def downgrade() -> None:
    """Downgrade schema: drop kite_daily_candles."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "kite_daily_candles" in inspector.get_table_names():
        op.drop_table("kite_daily_candles")
