"""Public static HTML5 page delivery router (/sites/{slug})."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Response, status
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.database import get_db
from app.models import Artifact
from app.routers.artifacts import _etag_matches
from app.services.builds import verify_or_repair_artifact
from app.services.compiler import render_not_found_html

router = APIRouter(prefix="/sites", tags=["Sites"])


@router.get(
    "/{slug}",
    response_class=HTMLResponse,
    summary="Serve compiled static HTML5 page for a slug",
    responses={
        200: {"content": {"text/html": {}}, "description": "Compiled static HTML5 page"},
        304: {"description": "Not Modified (ETag matched If-None-Match)"},
        404: {"content": {"text/html": {}}, "description": "Static page not found"},
    },
)
def serve_static_site(
    slug: str,
    db: Annotated[Session, Depends(get_db)],
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
) -> Response:
    """Serve the latest compiled HTML5 page with ETag, Cache-Control, and self-healing."""
    artifact = db.scalar(
        select(Artifact)
        .options(selectinload(Artifact.snapshot))
        .where(Artifact.slug == slug)
        .order_by(Artifact.created_at.desc())
        .limit(1)
    )

    if artifact is None:
        return HTMLResponse(
            content=render_not_found_html(slug),
            status_code=status.HTTP_404_NOT_FOUND,
            media_type="text/html; charset=utf-8",
        )

    artifact, _ = verify_or_repair_artifact(db, artifact)
    if artifact.status != "READY" or not artifact.html_content:
        return HTMLResponse(
            content=render_not_found_html(slug),
            status_code=status.HTTP_404_NOT_FOUND,
            media_type="text/html; charset=utf-8",
        )

    etag = f'"{artifact.sha256_hash}"'
    cache_headers = {
        "ETag": etag,
        "Cache-Control": "public, max-age=60",
        "X-Artifact-SHA256": artifact.sha256_hash,
    }

    if _etag_matches(if_none_match, etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers=cache_headers,
        )

    return HTMLResponse(
        content=artifact.html_content,
        status_code=status.HTTP_200_OK,
        media_type="text/html; charset=utf-8",
        headers=cache_headers,
    )
