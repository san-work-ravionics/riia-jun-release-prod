"""F61 Risk-Reward Setup: rr_trades / rr_trade_levels

Revision ID: 20261226_f61_risk_reward
Revises: 20261224_f58_round_trips
Create Date: 2026-12-26 12:00:00.000000

Additive: two new tables, nothing existing changes.  Inspector-guarded (the app also runs
create_all at startup), safe to re-run.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261226_f61_risk_reward"
down_revision: Union[str, Sequence[str], None] = "20261224_f58_round_trips"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TRADES = "rr_trades"
_LEVELS = "rr_trade_levels"


def _created_at() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now())


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if _TRADES not in existing:
        op.create_table(
            _TRADES,
            sa.Column("trade_id", sa.String(), primary_key=True),
            sa.Column("user_id", sa.String(), nullable=False),
            sa.Column("instrument", sa.String(), nullable=False),
            sa.Column("period", sa.String(), nullable=False),
            sa.Column("trade_no", sa.Integer(), nullable=False),
            sa.Column("side", sa.String(), nullable=False),
            sa.Column("entry_date", sa.Date(), nullable=False),
            sa.Column("entry_price", sa.Float(), nullable=False),
            sa.Column("quantity", sa.Float(), nullable=False),
            sa.Column("exit_date", sa.Date(), nullable=True),
            sa.Column("exit_price", sa.Float(), nullable=True),
            _created_at(),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("user_id", "instrument", "period", "trade_no",
                                name="uq_rr_trades_no"),
        )
        op.create_index("ix_rr_trades_user_id", _TRADES, ["user_id"])
    if _LEVELS not in existing:
        op.create_table(
            _LEVELS,
            sa.Column("level_id", sa.String(), primary_key=True),
            sa.Column("trade_id", sa.String(), sa.ForeignKey("rr_trades.trade_id"),
                      nullable=False),
            sa.Column("effective_date", sa.Date(), nullable=False),
            sa.Column("sl", sa.Float(), nullable=True),
            sa.Column("target", sa.Float(), nullable=True),
            _created_at(),
            sa.UniqueConstraint("trade_id", "effective_date", name="uq_rr_trade_levels_date"),
        )
        op.create_index("ix_rr_trade_levels_trade_id", _LEVELS, ["trade_id"])


def downgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if _LEVELS in existing:
        op.drop_table(_LEVELS)
    if _TRADES in existing:
        op.drop_table(_TRADES)
