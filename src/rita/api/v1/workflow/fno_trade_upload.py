"""Workflow tier — F58 trade sheet upload (any layout): inspect, preview, save, delete.

ADR-001 Tier 2: calls FnoUploadService only.  The file is parsed in memory and re-sent on each
step; rows are written with the caller's user id (the client never supplies one).

POST   /api/v1/workflow/fno/trade-uploads/inspect     file, sheet?, header_row?
POST   /api/v1/workflow/fno/trade-uploads/preview     file, mapping (JSON)
POST   /api/v1/workflow/fno/trade-uploads             file, mapping, preview_token, name, accept_rejected
DELETE /api/v1/workflow/fno/trade-uploads/{id}?confirm=true
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.routing import APIRoute
from pydantic import ValidationError
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.config import get_settings
from rita.database import get_db
from rita.limiter import limiter
from rita.models.user import UserModel
from rita.schemas.fno_trade_upload import (
    InspectResponse, PreviewResponse, UploadCommitResponse, UploadDeleteResponse, UploadMapping,
)
from rita.services.console_parsers import ParseFailure
from rita.services.fno_upload_service import FnoUploadService, UploadNotFound

_FORM_OVERHEAD = 128 * 1024  # mapping JSON and multipart framing on top of the file


class _EarlyLimitRoute(APIRoute):
    """Reject an oversized request from Content-Length before the body is parsed/spooled."""

    def get_route_handler(self) -> Callable:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            if request.method == "POST":
                raw_len = request.headers.get("content-length")
                if raw_len is None:  # chunked body cannot be bounded before spooling
                    raise HTTPException(status_code=411, detail="Content-Length header required")
                try:
                    declared = int(raw_len)
                except ValueError:
                    declared = 0
                if declared > get_settings().trade_analysis.upload_max_file_bytes + _FORM_OVERHEAD:
                    raise HTTPException(status_code=413, detail="The file is larger than the size limit")
            return await original(request)

        return handler


router = APIRouter(prefix="/api/v1/workflow/fno/trade-uploads", tags=["workflow:fno-trade-upload"],
                   route_class=_EarlyLimitRoute)


def _get_service(db: Session = Depends(get_db)) -> FnoUploadService:
    return FnoUploadService(db)


def _rate() -> str:
    return get_settings().trade_analysis.upload_rate_limit


async def _read(file: UploadFile) -> tuple[bytes, str]:
    cfg = get_settings().trade_analysis
    name = file.filename or ""
    lower = name.lower()
    if not any(lower.endswith(x) for x in cfg.upload_allowed_extensions):
        raise HTTPException(status_code=415, detail="Only .csv and .xlsx files are accepted")
    data = await file.read(cfg.upload_max_file_bytes + 1)  # bounded read
    if len(data) > cfg.upload_max_file_bytes:
        raise HTTPException(status_code=413, detail="The file is larger than the size limit")
    old_excel = data.startswith(b"\xd0\xcf\x11\xe0")
    if lower.endswith(".csv") and (data.startswith(b"PK\x03\x04") or old_excel):
        raise HTTPException(status_code=415, detail="The file is not a CSV file")
    if lower.endswith(".xlsx") and data and not (data.startswith(b"PK") or old_excel):
        raise HTTPException(status_code=415, detail="The file is not an .xlsx workbook")
    return data, name


def _mapping(text: str) -> UploadMapping:
    try:
        return UploadMapping.model_validate_json(text)
    except ValidationError as e:
        raise HTTPException(status_code=422, detail={
            "code": "bad_mapping", "message": "The column choices are not valid"}) from e


async def _run(fn: Callable[..., Any], *args: Any) -> Any:
    try:
        return await run_in_threadpool(fn, *args)
    except ParseFailure as e:
        raise HTTPException(status_code=422, detail={"code": e.code, "message": e.message}) from e


@router.post("/inspect", response_model=InspectResponse)
@limiter.limit(_rate)
async def inspect_sheet(
    request: Request,
    file: UploadFile = File(...),
    sheet: Optional[str] = Form(default=None),
    header_row: Optional[int] = Form(default=None, ge=1),
    current_user: UserModel = Depends(get_current_user),
    svc: FnoUploadService = Depends(_get_service),
) -> InspectResponse:
    data, name = await _read(file)
    return await _run(svc.inspect, data, name, sheet or None, header_row)


@router.post("/preview", response_model=PreviewResponse)
@limiter.limit(_rate)
async def preview_sheet(
    request: Request,
    file: UploadFile = File(...),
    mapping: str = Form(...),
    current_user: UserModel = Depends(get_current_user),
    svc: FnoUploadService = Depends(_get_service),
) -> PreviewResponse:
    parsed = _mapping(mapping)
    data, name = await _read(file)
    return await _run(svc.preview, current_user.id, data, name, parsed)


@router.post("", response_model=UploadCommitResponse)
@limiter.limit(_rate)
async def save_sheet(
    request: Request,
    file: UploadFile = File(...),
    mapping: str = Form(...),
    preview_token: str = Form(..., max_length=64),
    name: str = Form(default="", max_length=200),
    accept_rejected: bool = Form(default=False),
    current_user: UserModel = Depends(get_current_user),
    svc: FnoUploadService = Depends(_get_service),
) -> UploadCommitResponse:
    parsed = _mapping(mapping)
    data, file_name = await _read(file)
    return await _run(svc.commit, current_user.id, data, file_name, parsed, preview_token, name,
                      accept_rejected)


@router.delete("/{upload_id}", response_model=UploadDeleteResponse)
def delete_upload(
    upload_id: str,
    confirm: bool = Query(default=False),
    current_user: UserModel = Depends(get_current_user),
    svc: FnoUploadService = Depends(_get_service),
) -> UploadDeleteResponse:
    if not confirm:
        raise HTTPException(status_code=422, detail="confirm=true is required to delete an upload")
    try:
        return svc.delete(current_user.id, upload_id)
    except UploadNotFound as e:
        raise HTTPException(status_code=404, detail="Upload not found") from e
