"""add app_error_events table (server/browser errors for the Ops dashboard)

Revision ID: 20261205_add_app_error_events
Revises: 20261204_add_kite_daily_candles
Create Date: 2026-12-05 09:00:00.000000

Additive only: creates app_error_events. No existing tables are modified. Inspector-guarded,
so the upgrade and the downgrade can run twice.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261205_add_app_error_events"
down_revision: Union[str, Sequence[str], None] = "20261204_add_kite_daily_candles"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema: create app_error_events."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "app_error_events" not in inspector.get_table_names():
        op.create_table(
            "app_error_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("occurred_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("trace_id", sa.String(64), nullable=True),
            sa.Column("method", sa.String(10), nullable=True),
            sa.Column("path", sa.String(500), nullable=True),
            sa.Column("error_type", sa.String(200), nullable=True),
            sa.Column("message", sa.Text(), nullable=True),
            sa.Column("detail", sa.Text(), nullable=True),
        )
        op.create_index("ix_app_error_events_occurred_at", "app_error_events", ["occurred_at"])
        op.create_index("ix_app_error_events_kind", "app_error_events", ["kind"])
        op.create_index("ix_app_error_events_trace_id", "app_error_events", ["trace_id"])


def downgrade() -> None:
    """Downgrade schema: drop app_error_events."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "app_error_events" in inspector.get_table_names():
        op.drop_table("app_error_events")
