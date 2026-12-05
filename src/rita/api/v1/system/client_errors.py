from fastapi import APIRouter
from pydantic import BaseModel, Field
import structlog
from rita.logging_config import log_event
from rita.services.error_events import record_error

router = APIRouter(prefix="/api/v1", tags=["system"])
log = structlog.get_logger(__name__)


class ClientErrorPayload(BaseModel):
    message: str = Field(..., max_length=2000)
    source: str | None = None
    lineno: int | None = None
    colno: int | None = None
    stack: str | None = Field(default=None, max_length=8000)
    url: str | None = None
    trace_id: str | None = None


@router.post("/client-error", status_code=204)
async def ingest_client_error(payload: ClientErrorPayload):
    log_event(log, "error", "client.error",
              message=payload.message,
              source=payload.source,
              lineno=payload.lineno,
              colno=payload.colno,
              stack=(payload.stack or "")[:2000] or None,
              url=payload.url,
              trace_id=payload.trace_id)
    where = payload.source or payload.url
    if payload.lineno:
        where = f"{where}:{payload.lineno}"
    record_error("client", payload.trace_id, None, (payload.url or "")[:500] or None,
                 "client.error", payload.message, f"{where}\n{payload.stack or ''}".strip())
