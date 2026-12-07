"""SQLAlchemy 2.0 ORM models for snapshots, artifacts, and idempotency keys."""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


def utcnow() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def generate_uuid7() -> str:
    """Generate an RFC 9562 UUIDv7 string compatible with Python 3.12+."""
    if hasattr(uuid, "uuid7"):
        return str(uuid.uuid7())

    unix_ts_ms = time.time_ns() // 1_000_000
    rand_bytes = os.urandom(10)

    # 48 bits timestamp | 4 bits version (0x7) | 12 bits rand_a | 2 bits variant (0b10) | 62 bits rand_b
    rand_a = int.from_bytes(rand_bytes[:2], "big") & 0x0FFF
    rand_b = int.from_bytes(rand_bytes[2:], "big") & 0x3FFFFFFFFFFFFFFF

    value = (unix_ts_ms & 0xFFFFFFFFFFFF) << 80
    value |= 0x7 << 76
    value |= rand_a << 64
    value |= 0b10 << 62
    value |= rand_b
    return str(uuid.UUID(int=value))


class Snapshot(Base):
    """Immutable-per-version document snapshot received from the CMS."""

    __tablename__ = "snapshots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid7)
    document_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    slug: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    artifacts: Mapped[list[Artifact]] = relationship(
        "Artifact",
        back_populates="snapshot",
        cascade="all, delete-orphan",
    )


class Artifact(Base):
    """Compiled static HTML5 artifact persisted in the database."""

    __tablename__ = "artifacts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid7)
    snapshot_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("snapshots.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    slug: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    html_content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    engine: Mapped[str] = mapped_column(String(64), nullable=False, default="python-html5")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="READY", index=True)
    build_duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    snapshot: Mapped[Snapshot] = relationship("Snapshot", back_populates="artifacts")


class IdempotencyKey(Base):
    """Stored Idempotency-Key records for safe request replay (24h TTL)."""

    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
