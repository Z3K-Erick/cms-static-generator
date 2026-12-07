"""Persistence and orchestration services for snapshots, artifacts, and idempotency."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Artifact, IdempotencyKey, Snapshot, utcnow
from app.schemas import (
    ArtifactDetailOut,
    ArtifactSummaryOut,
    BuildRequestIn,
    BuildResultOut,
)
from app.services.compiler import ENGINE_NAME, compile_snapshot, compute_sha256


def public_url_for(slug: str) -> str:
    """Return the relative public URL for a compiled static page."""
    return f"/sites/{slug}"


def compute_request_hash(payload: dict[str, Any], async_mode: bool) -> str:
    """Compute a deterministic SHA-256 hash of a build request for idempotency checks."""
    canonical = json.dumps(
        {"payload": payload, "async_mode": async_mode},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def check_idempotency(
    db: Session,
    idempotency_key: str,
    request_hash: str,
) -> tuple[int, dict[str, Any]] | None:
    """Check whether an Idempotency-Key already exists and matches the payload."""
    record = db.get(IdempotencyKey, idempotency_key)
    if record is None:
        return None

    now = utcnow()
    expires_at = record.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)

    if expires_at <= now:
        db.delete(record)
        db.commit()
        return None

    if record.request_hash != request_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency-Key was already used with a different request payload.",
        )

    return record.status_code, json.loads(record.response_json)


def store_idempotency(
    db: Session,
    idempotency_key: str,
    request_hash: str,
    status_code: int,
    response_body: dict[str, Any],
    ttl_hours: int = 24,
) -> None:
    """Persist an Idempotency-Key response for 24h replay."""
    now = utcnow()
    record = IdempotencyKey(
        key=idempotency_key,
        request_hash=request_hash,
        status_code=status_code,
        response_json=json.dumps(response_body, ensure_ascii=False, default=str),
        created_at=now,
        expires_at=now + timedelta(hours=ttl_hours),
    )
    db.merge(record)
    db.commit()


def upsert_snapshot(db: Session, payload: BuildRequestIn) -> Snapshot:
    """Insert or version-increment the persistent snapshot for a slug."""
    serialized = payload.model_dump_json()
    existing = db.scalar(select(Snapshot).where(Snapshot.slug == payload.slug))
    now = utcnow()

    if existing is not None:
        existing.document_id = payload.document_id
        existing.title = payload.title
        existing.payload_json = serialized
        existing.version += 1
        existing.updated_at = now
        db.flush()
        return existing

    snapshot = Snapshot(
        document_id=payload.document_id,
        slug=payload.slug,
        title=payload.title,
        payload_json=serialized,
        version=1,
        created_at=now,
        updated_at=now,
    )
    db.add(snapshot)
    db.flush()
    return snapshot


def create_build(
    db: Session,
    payload: BuildRequestIn,
    *,
    async_mode: bool = False,
) -> tuple[Artifact, Snapshot]:
    """Create a snapshot and either compile synchronously or queue an async artifact."""
    snapshot = upsert_snapshot(db, payload)

    if async_mode:
        artifact = Artifact(
            snapshot_id=snapshot.id,
            slug=payload.slug,
            html_content="",
            sha256_hash="",
            byte_size=0,
            engine=ENGINE_NAME,
            status="PENDING",
            build_duration_ms=0.0,
            created_at=utcnow(),
        )
        db.add(artifact)
        db.commit()
        db.refresh(artifact)
        return artifact, snapshot

    compiled = compile_snapshot(payload)
    artifact = Artifact(
        snapshot_id=snapshot.id,
        slug=payload.slug,
        html_content=compiled.html_content,
        sha256_hash=compiled.sha256_hash,
        byte_size=compiled.byte_size,
        engine=compiled.engine,
        status="READY",
        build_duration_ms=compiled.build_duration_ms,
        created_at=utcnow(),
    )
    db.add(artifact)
    db.commit()
    db.refresh(artifact)
    return artifact, snapshot


def run_background_compile(
    artifact_id: str,
    session_factory: sessionmaker[Session],
) -> None:
    """BackgroundTask worker that compiles a PENDING artifact from its snapshot."""
    with session_factory() as db:
        artifact = db.get(Artifact, artifact_id)
        if artifact is None or artifact.snapshot is None:
            return
        try:
            payload = BuildRequestIn.model_validate_json(artifact.snapshot.payload_json)
            compiled = compile_snapshot(payload)
            artifact.html_content = compiled.html_content
            artifact.sha256_hash = compiled.sha256_hash
            artifact.byte_size = compiled.byte_size
            artifact.engine = compiled.engine
            artifact.build_duration_ms = compiled.build_duration_ms
            artifact.status = "READY"
        except Exception:  # noqa: BLE001
            artifact.status = "FAILED"
        db.commit()


def verify_or_repair_artifact(db: Session, artifact: Artifact) -> tuple[Artifact, bool]:
    """Verify SHA-256 integrity of an artifact; auto-recompile from snapshot if corrupted."""
    if artifact.status == "PENDING":
        return artifact, False

    expected_hash, expected_size = compute_sha256(artifact.html_content or "")
    is_valid = (
        artifact.status == "READY"
        and bool(artifact.html_content)
        and artifact.sha256_hash == expected_hash
        and artifact.byte_size == expected_size
    )
    if is_valid:
        return artifact, False

    if artifact.snapshot is None:
        return artifact, False

    payload = BuildRequestIn.model_validate_json(artifact.snapshot.payload_json)
    compiled = compile_snapshot(payload)
    artifact.html_content = compiled.html_content
    artifact.sha256_hash = compiled.sha256_hash
    artifact.byte_size = compiled.byte_size
    artifact.engine = compiled.engine
    artifact.build_duration_ms = compiled.build_duration_ms
    artifact.status = "READY"
    db.commit()
    db.refresh(artifact)
    return artifact, True


def rebuild_artifact(db: Session, artifact: Artifact) -> Artifact:
    """Force a clean recompilation of an existing artifact from its stored snapshot."""
    if artifact.snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Associated snapshot not found for this artifact.",
        )

    payload = BuildRequestIn.model_validate_json(artifact.snapshot.payload_json)
    compiled = compile_snapshot(payload)
    artifact.html_content = compiled.html_content
    artifact.sha256_hash = compiled.sha256_hash
    artifact.byte_size = compiled.byte_size
    artifact.engine = compiled.engine
    artifact.build_duration_ms = compiled.build_duration_ms
    artifact.status = "READY"
    db.commit()
    db.refresh(artifact)
    return artifact


def _ensure_tz(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def to_build_result_out(artifact: Artifact, snapshot: Snapshot) -> BuildResultOut:
    """Serialize an Artifact + Snapshot pair into BuildResultOut."""
    return BuildResultOut(
        artifact_id=artifact.id,
        snapshot_id=snapshot.id,
        document_id=snapshot.document_id,
        slug=artifact.slug,
        version=snapshot.version,
        sha256_hash=artifact.sha256_hash,
        byte_size=artifact.byte_size,
        engine=artifact.engine,
        status=artifact.status,  # type: ignore[arg-type]
        build_duration_ms=artifact.build_duration_ms,
        public_url=public_url_for(artifact.slug),
        created_at=_ensure_tz(artifact.created_at),
    )


def to_artifact_summary_out(artifact: Artifact) -> ArtifactSummaryOut:
    """Serialize an Artifact into ArtifactSummaryOut."""
    snapshot = artifact.snapshot
    return ArtifactSummaryOut(
        artifact_id=artifact.id,
        snapshot_id=artifact.snapshot_id,
        document_id=snapshot.document_id if snapshot else "",
        slug=artifact.slug,
        title=snapshot.title if snapshot else artifact.slug,
        version=snapshot.version if snapshot else 1,
        sha256_hash=artifact.sha256_hash,
        byte_size=artifact.byte_size,
        engine=artifact.engine,
        status=artifact.status,  # type: ignore[arg-type]
        build_duration_ms=artifact.build_duration_ms,
        public_url=public_url_for(artifact.slug),
        created_at=_ensure_tz(artifact.created_at),
    )


def to_artifact_detail_out(
    artifact: Artifact,
    *,
    integrity_verified: bool,
    auto_repaired: bool,
) -> ArtifactDetailOut:
    """Serialize an Artifact into ArtifactDetailOut."""
    summary = to_artifact_summary_out(artifact)
    return ArtifactDetailOut(
        **summary.model_dump(),
        integrity_verified=integrity_verified,
        auto_repaired=auto_repaired,
    )
