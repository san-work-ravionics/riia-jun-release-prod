"""add index on api_call_log.called_at

Revision ID: 20261210_add_api_call_log_index
Revises: 20261209_add_aws_ops_tables
Create Date: 2026-12-10 09:00:00.000000

Additive: creates one index. Inspector-guarded; safe to re-run.
Without this index, ORDER BY called_at DESC on the growing api_call_log table
is a full-table scan on every Ops diagnostics page load.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261210_add_api_call_log_index"
down_revision: Union[str, Sequence[str], None] = "20261209_add_aws_ops_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("api_call_log")}
    if "ix_api_call_log_called_at" not in existing_indexes:
        op.create_index("ix_api_call_log_called_at", "api_call_log", ["called_at"])


def downgrade() -> None:
    op.drop_index("ix_api_call_log_called_at", table_name="api_call_log")
