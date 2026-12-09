"""add aws_instance_snapshot and aws_cost_daily tables (F54)

Revision ID: 20261209_add_aws_ops_tables
Revises: 20261208_add_underlying_to_nse_option_bhav
Create Date: 2026-12-09 08:00:00.000000

Additive: creates two new tables. Inspector-guarded; safe to re-run.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261209_add_aws_ops_tables"
down_revision: Union[str, Sequence[str], None] = "20261208_add_underlying_to_nse_option_bhav"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing = inspector.get_table_names()

    if "aws_instance_snapshot" not in existing:
        op.create_table(
            "aws_instance_snapshot",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("instance_id", sa.String(50), nullable=False),
            sa.Column("instance_type", sa.String(50), nullable=False),
            sa.Column("state", sa.String(20), nullable=False),
            sa.Column("name", sa.String(255), nullable=True),
            sa.Column("region", sa.String(50), nullable=False),
            sa.Column("launched_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "snapshot_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
        )

    if "aws_cost_daily" not in existing:
        op.create_table(
            "aws_cost_daily",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("period_start", sa.Date, nullable=False),
            sa.Column("period_end", sa.Date, nullable=False),
            sa.Column("amount_usd", sa.Float, nullable=False),
            sa.Column("currency", sa.String(10), nullable=False, server_default="USD"),
            sa.Column(
                "fetched_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            ),
        )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing = inspector.get_table_names()

    if "aws_cost_daily" in existing:
        op.drop_table("aws_cost_daily")
    if "aws_instance_snapshot" in existing:
        op.drop_table("aws_instance_snapshot")
