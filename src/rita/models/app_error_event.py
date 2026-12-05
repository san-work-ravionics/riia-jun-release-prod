"""ORM model for the app_error_events table.

One row per unhandled server error (kind="server", written by the global 500 handler) or
browser error (kind="client", written by POST /api/v1/client-error). The Ops dashboard reads
them, so an error can be traced from the page's "ref" without access to the container logs.
Only the latest rows per kind are kept (see AppErrorEventRepository).
"""
from sqlalchemy import Column, DateTime, Integer, String, Text
from sqlalchemy.sql import func

from rita.database import Base


class AppErrorEventModel(Base):
    __tablename__ = "app_error_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    occurred_at = Column(DateTime, nullable=False, server_default=func.now(), index=True)
    kind = Column(String(16), nullable=False, index=True)        # server | client
    trace_id = Column(String(64), nullable=True, index=True)
    method = Column(String(10), nullable=True)
    path = Column(String(500), nullable=True)
    error_type = Column(String(200), nullable=True)
    message = Column(Text, nullable=True)
    detail = Column(Text, nullable=True)                          # traceback tail / JS stack
