"""Build endpoints for compiling document snapshots synchronously, asynchronously, or from the CMS."""

from __future__ import annotations

import re
from typing import Annotated, Any

import httpx
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from pydantic import ValidationError
from sqlalchemy.orm import Session, sessionmaker

from app.core.database import get_db
from app.schemas import BuildRequestIn, BuildResultOut
from app.services.builds import (
    check_idempotency,
    compute_request_hash,
    create_build,
    run_background_compile,
    store_idempotency,
    to_build_result_out,
)

router = APIRouter(prefix="/api/v1/builds", tags=["Builds"])

CMS_FETCH_TIMEOUT_SECONDS = 15.0


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "untitled"


def _execute_build(
    payload: BuildRequestIn,
    *,
    async_mode: bool,
    idempotency_key: str | None,
    background_tasks: BackgroundTasks,
    response: Response,
    db: Session,
    ttl_hours: int,
) -> BuildResultOut:
    request_hash: str | None = None
    if idempotency_key:
        request_hash = compute_request_hash(payload.model_dump(mode="json"), async_mode)
        cached = check_idempotency(db, idempotency_key, request_hash)
        if cached is not None:
            cached_status, cached_body = cached
            response.status_code = cached_status
            response.headers["X-Idempotent-Replay"] = "true"
            return BuildResultOut.model_validate(cached_body)

    artifact, snapshot = create_build(db, payload, async_mode=async_mode)
    result = to_build_result_out(artifact, snapshot)
    status_code = status.HTTP_202_ACCEPTED if async_mode else status.HTTP_201_CREATED
    response.status_code = status_code

    if async_mode:
        session_factory = sessionmaker(
            bind=db.get_bind(),
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
            class_=Session,
        )
        background_tasks.add_task(run_background_compile, artifact.id, session_factory)

    if idempotency_key and request_hash:
        store_idempotency(
            db,
            idempotency_key,
            request_hash,
            status_code,
            result.model_dump(mode="json"),
            ttl_hours=ttl_hours,
        )

    return result


@router.post(
    "",
    response_model=BuildResultOut,
    status_code=status.HTTP_201_CREATED,
    summary="Compile a published document snapshot into a static HTML5 page",
    responses={
        201: {"description": "Static artifact compiled synchronously"},
        202: {"description": "Static build accepted and queued in background"},
        409: {"description": "Idempotency-Key reused with a different payload"},
        422: {"description": "Invalid document snapshot payload"},
    },
)
def create_static_build(
    payload: BuildRequestIn,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    async_mode: bool = Query(
        default=False,
        description="If true, queues compilation in BackgroundTasks and returns 202 Accepted.",
    ),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> BuildResultOut:
    """Receive a document snapshot, persist it, and compile it into a static HTML5 artifact."""
    ttl_hours = request.app.state.settings.idempotency_ttl_hours
    return _execute_build(
        payload,
        async_mode=async_mode,
        idempotency_key=idempotency_key,
        background_tasks=background_tasks,
        response=response,
        db=db,
        ttl_hours=ttl_hours,
    )


def _map_cms_document_to_build_request(
    document_id: str,
    cms_data: dict[str, Any],
) -> BuildRequestIn:
    raw_title = cms_data.get("title") or cms_data.get("titulo") or f"Document {document_id}"
    raw_slug = cms_data.get("slug") or _slugify(str(raw_title))
    mapped = {
        "document_id": str(cms_data.get("document_id") or cms_data.get("id") or document_id),
        "slug": str(raw_slug),
        "title": str(raw_title),
        "frozen_template": cms_data.get("frozen_template"),
        "metadata_values": cms_data.get("metadata_values") or {},
        "canvas_blocks": cms_data.get("canvas_blocks") or [],
        "style_config": cms_data.get("style_config") or {},
    }
    try:
        return BuildRequestIn.model_validate(mapped)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.errors(),
        ) from exc


@router.post(
    "/from-cms/{document_id}",
    response_model=BuildResultOut,
    status_code=status.HTTP_201_CREATED,
    summary="Fetch a published document from the CMS API and compile it",
    responses={
        201: {"description": "Document fetched from CMS and compiled synchronously"},
        202: {"description": "Document fetched from CMS and queued for compilation"},
        404: {"description": "Document not found in the upstream CMS"},
        409: {"description": "Document is not PUBLICADO or Idempotency-Key conflict"},
        502: {"description": "Upstream CMS API returned an unexpected error"},
        504: {"description": "Upstream CMS API timed out"},
    },
)
async def build_from_cms(
    document_id: str,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    async_mode: bool = Query(default=False),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> BuildResultOut:
    """Query the production CMS API for a document, verify PUBLICADO status, and compile it."""
    cfg = request.app.state.settings
    target_url = f"{cfg.cms_api_url}/api/v1/documents/{document_id}"

    try:
        async with httpx.AsyncClient(timeout=CMS_FETCH_TIMEOUT_SECONDS) as client:
            cms_response = await client.get(target_url)
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Timed out while fetching document from the CMS API.",
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to connect to the upstream CMS API.",
        ) from exc

    if cms_response.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document '{document_id}' was not found in the CMS.",
        )

    if cms_response.status_code != status.HTTP_200_OK:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Upstream CMS API responded with HTTP {cms_response.status_code}.",
        )

    cms_data = cms_response.json()
    raw_status = str(
        cms_data.get("status") or cms_data.get("estado") or ""
    ).strip().upper()
    if raw_status != "PUBLICADO":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Document '{document_id}' has status '{raw_status or 'UNKNOWN'}'. "
                "Only documents in PUBLICADO status can be compiled."
            ),
        )

    payload = _map_cms_document_to_build_request(document_id, cms_data)
    return _execute_build(
        payload,
        async_mode=async_mode,
        idempotency_key=idempotency_key,
        background_tasks=background_tasks,
        response=response,
        db=db,
        ttl_hours=cfg.idempotency_ttl_hours,
    )
