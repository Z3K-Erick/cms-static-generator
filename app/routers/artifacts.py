"""Artifact management endpoints with ETag caching, SHA-256 verification, and rebuild."""

from __future__ import annotations

import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.database import get_db
from app.models import Artifact
from app.schemas import ArtifactDetailOut, ArtifactListOut
from app.services.builds import (
    rebuild_artifact,
    to_artifact_detail_out,
    to_artifact_summary_out,
    verify_or_repair_artifact,
)

router = APIRouter(prefix="/api/v1/artifacts", tags=["Artifacts"])


def _etag_matches(if_none_match: str | None, current_etag: str) -> bool:
    if not if_none_match:
        return False
    candidates = [tag.strip() for tag in if_none_match.split(",")]
    normalized_current = current_etag.strip()
    for candidate in candidates:
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:].strip()
        if candidate == normalized_current:
            return True
    return False


@router.get(
    "",
    response_model=ArtifactListOut,
    summary="List compiled static artifacts with filtering, pagination, and ETag",
    responses={
        200: {"description": "Paginated list of artifacts"},
        304: {"description": "Not Modified (ETag matched If-None-Match)"},
    },
)
def list_artifacts(
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    slug: str | None = Query(default=None, description="Filter artifacts by slug"),
    artifact_status: str | None = Query(
        default=None,
        alias="status",
        description="Filter artifacts by status (READY, PENDING, FAILED)",
    ),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
) -> ArtifactListOut | Response:
    """Return a paginated list of artifacts with conditional ETag support."""
    filters = []
    if slug:
        filters.append(Artifact.slug == slug)
    if artifact_status:
        filters.append(Artifact.status == artifact_status.upper())

    total = db.scalar(select(func.count()).select_from(Artifact).where(*filters)) or 0

    stmt = (
        select(Artifact)
        .options(selectinload(Artifact.snapshot))
        .where(*filters)
        .order_by(Artifact.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = list(db.scalars(stmt).all())

    result = ArtifactListOut(
        items=[to_artifact_summary_out(item) for item in rows],
        total=total,
        limit=limit,
        offset=offset,
    )

    etag_digest = hashlib.sha256(result.model_dump_json().encode("utf-8")).hexdigest()
    etag = f'"{etag_digest}"'

    if _etag_matches(if_none_match, etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={"ETag": etag},
        )

    response.headers["ETag"] = etag
    return result


@router.get(
    "/{artifact_id}",
    response_model=ArtifactDetailOut,
    summary="Get artifact details and verify SHA-256 integrity",
    responses={
        200: {"description": "Artifact metadata and integrity verification result"},
        404: {"description": "Artifact not found"},
    },
)
def get_artifact(
    artifact_id: str,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> ArtifactDetailOut:
    """Retrieve an artifact, verifying its SHA-256 integrity and auto-repairing if needed."""
    artifact = db.scalar(
        select(Artifact)
        .options(selectinload(Artifact.snapshot))
        .where(Artifact.id == artifact_id)
    )
    if artifact is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Artifact '{artifact_id}' not found.",
        )

    artifact, auto_repaired = verify_or_repair_artifact(db, artifact)
    integrity_verified = artifact.status == "READY" and bool(artifact.sha256_hash)
    if artifact.sha256_hash:
        response.headers["X-Artifact-SHA256"] = artifact.sha256_hash

    return to_artifact_detail_out(
        artifact,
        integrity_verified=integrity_verified,
        auto_repaired=auto_repaired,
    )


@router.post(
    "/{artifact_id}/rebuild",
    response_model=ArtifactDetailOut,
    status_code=status.HTTP_200_OK,
    summary="Force a clean recompilation of an artifact from its stored snapshot",
    responses={
        200: {"description": "Artifact recompiled cleanly"},
        404: {"description": "Artifact not found"},
    },
)
def force_rebuild_artifact(
    artifact_id: str,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> ArtifactDetailOut:
    """Recompile an artifact directly from its persistent snapshot."""
    artifact = db.scalar(
        select(Artifact)
        .options(selectinload(Artifact.snapshot))
        .where(Artifact.id == artifact_id)
    )
    if artifact is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Artifact '{artifact_id}' not found.",
        )

    rebuilt = rebuild_artifact(db, artifact)
    response.headers["X-Artifact-SHA256"] = rebuilt.sha256_hash
    return to_artifact_detail_out(
        rebuilt,
        integrity_verified=True,
        auto_repaired=False,
    )


@router.delete(
    "/{artifact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a specific compiled artifact",
    responses={
        204: {"description": "Artifact deleted"},
        404: {"description": "Artifact not found"},
    },
)
def delete_artifact(
    artifact_id: str,
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """Delete an artifact by ID; consecutive calls return 404 Not Found."""
    artifact = db.get(Artifact, artifact_id)
    if artifact is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Artifact '{artifact_id}' not found.",
        )
    db.delete(artifact)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
