"""add underlying column to nse_option_bhav (NIFTY/BANKNIFTY)

Revision ID: 20261208_add_underlying_to_nse_option_bhav
Revises: 20261205_add_app_error_events
Create Date: 2026-12-08 10:00:00.000000

Additive: adds underlying VARCHAR(10) NOT NULL DEFAULT 'NIFTY', backfills
existing rows, and adds a composite index. Inspector-guarded; safe to re-run.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261208_add_underlying_to_nse_option_bhav"
down_revision: Union[str, Sequence[str], None] = "20261205_add_app_error_events"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "nse_option_bhav" not in inspector.get_table_names():
        return
    columns = [c["name"] for c in inspector.get_columns("nse_option_bhav")]

    if "underlying" not in columns:
        op.add_column(
            "nse_option_bhav",
            sa.Column("underlying", sa.String(10), nullable=False, server_default="NIFTY"),
        )
        conn.execute(sa.text("UPDATE nse_option_bhav SET underlying = 'NIFTY'"))

    existing_indexes = [ix["name"] for ix in inspector.get_indexes("nse_option_bhav")]
    if "ix_bhav_underlying_lookup" not in existing_indexes:
        op.create_index(
            "ix_bhav_underlying_lookup",
            "nse_option_bhav",
            ["underlying", "date", "strike", "option_type"],
        )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "nse_option_bhav" not in inspector.get_table_names():
        return
    existing_indexes = [ix["name"] for ix in inspector.get_indexes("nse_option_bhav")]

    if "ix_bhav_underlying_lookup" in existing_indexes:
        op.drop_index("ix_bhav_underlying_lookup", table_name="nse_option_bhav")

    columns = [c["name"] for c in inspector.get_columns("nse_option_bhav")]
    if "underlying" in columns:
        op.drop_column("nse_option_bhav", "underlying")
