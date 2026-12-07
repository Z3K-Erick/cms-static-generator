"""Pydantic v2 request (*In) and response (*Out) schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SLUG_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"


class StyleConfigIn(BaseModel):
    """Typography and layout style configuration for static rendering."""

    model_config = ConfigDict(extra="ignore")

    font_family: str = Field(default="inter", max_length=64)
    font_size_px: int = Field(default=16, ge=12, le=32)
    text_align: Literal["left", "center", "right"] = "left"


class CanvasBlockIn(BaseModel):
    """Individual content block within a document canvas."""

    model_config = ConfigDict(extra="ignore")

    id: str | None = Field(default=None, max_length=128)
    type: Literal[
        "heading",
        "paragraph",
        "code",
        "quote",
        "list",
        "image",
        "markdown",
    ]
    content: str = ""
    level: int | None = Field(default=None, ge=1, le=6)
    language: str | None = Field(default=None, max_length=64)
    items: list[str] | None = None
    ordered: bool = False
    src: str | None = Field(default=None, max_length=2048)
    alt: str | None = Field(default=None, max_length=512)
    caption: str | None = Field(default=None, max_length=512)
    align: Literal["left", "center", "right"] | None = None
    width: str | None = Field(default=None, max_length=32)
    x: float | None = None
    y: float | None = None


class BuildRequestIn(BaseModel):
    """Published document snapshot payload sent to trigger static compilation."""

    model_config = ConfigDict(extra="ignore")

    document_id: str = Field(..., min_length=1, max_length=128)
    slug: str = Field(..., min_length=1, max_length=255, pattern=SLUG_PATTERN)
    title: str = Field(..., min_length=1, max_length=512)
    frozen_template: str | None = Field(default=None, max_length=128)
    metadata_values: dict[str, Any] = Field(default_factory=dict)
    canvas_blocks: list[CanvasBlockIn] = Field(..., min_length=1)
    style_config: StyleConfigIn = Field(default_factory=StyleConfigIn)


class HealthOut(BaseModel):
    """Health check response payload."""

    status: Literal["ok", "degraded"]
    database: Literal["connected", "disconnected"]
    version: str
    environment: str
    timestamp: datetime


class BuildResultOut(BaseModel):
    """Response returned after creating or queuing a static build."""

    artifact_id: str
    snapshot_id: str
    document_id: str
    slug: str
    version: int
    sha256_hash: str
    byte_size: int
    engine: str
    status: Literal["READY", "PENDING", "FAILED"]
    build_duration_ms: float
    public_url: str
    created_at: datetime


class ArtifactSummaryOut(BaseModel):
    """Summary representation of a compiled artifact."""

    artifact_id: str
    snapshot_id: str
    document_id: str
    slug: str
    title: str
    version: int
    sha256_hash: str
    byte_size: int
    engine: str
    status: Literal["READY", "PENDING", "FAILED"]
    build_duration_ms: float
    public_url: str
    created_at: datetime


class ArtifactDetailOut(ArtifactSummaryOut):
    """Detailed representation of an artifact including integrity status."""

    integrity_verified: bool
    auto_repaired: bool


class ArtifactListOut(BaseModel):
    """Paginated list of compiled artifacts."""

    items: list[ArtifactSummaryOut]
    total: int
    limit: int
    offset: int
