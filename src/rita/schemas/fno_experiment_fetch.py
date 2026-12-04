"""F46 Phase 4 — schema for the experiment-fetch-data workflow endpoint."""
from __future__ import annotations

from pydantic import BaseModel, Field


class ExperimentFetchRequest(BaseModel):
    days: int = Field(default=2000, ge=1, le=2000)


class ExperimentFetchResponse(BaseModel):
    rows: int                 # trading days stored after this fetch
    added: int = 0            # new trading days this fetch
    file: str
