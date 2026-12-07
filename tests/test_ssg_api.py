"""Comprehensive API, security, integrity, and configuration tests for cms-static-generator."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any, Self

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings, normalize_database_url
from app.core.database import Base, get_db
from app.main import create_app
from app.models import Artifact


def _sample_build_payload(
    *,
    document_id: str = "doc-101",
    slug: str = "mi-articulo-estatico",
    title: str = "Artículo de Prueba",
    font_family: str = "ibm-plex-mono",
    font_size_px: int = 16,
    text_align: str = "left",
    canvas_blocks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "document_id": document_id,
        "slug": slug,
        "title": title,
        "frozen_template": "article-v1",
        "metadata_values": {"autor": "Erick", "tema": "SSG"},
        "canvas_blocks": canvas_blocks
        if canvas_blocks is not None
        else [
            {"type": "heading", "level": 2, "content": "Sección Principal"},
            {"type": "paragraph", "content": "Contenido renderizado en Python puro."},
            {"type": "code", "language": "python", "content": "print('ok')"},
            {"type": "quote", "content": "Simplicidad ante todo.", "caption": "CMS"},
            {"type": "list", "ordered": False, "items": ["Uno", "Dos"]},
            {
                "type": "image",
                "src": "https://example.com/banner.png",
                "alt": "Banner",
                "caption": "Imagen de prueba",
                "align": "center",
                "width": "80%",
            },
            {"type": "markdown", "content": "**Negrita** y [enlace](https://example.com)"},
        ],
        "style_config": {
            "font_family": font_family,
            "font_size_px": font_size_px,
            "text_align": text_align,
        },
    }


@pytest.fixture()
def db_session_factory() -> Generator[sessionmaker[Session], None, None]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(
        bind=engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
        class_=Session,
    )
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def client(
    db_session_factory: sessionmaker[Session],
) -> Generator[TestClient, None, None]:
    settings = Settings(
        app_env="development",
        debug=True,
        port=8002,
        database_url="sqlite:///:memory:",
        allowed_origins=[
            "https://z3k-erick.github.io",
            "https://cms-back-5izr.onrender.com",
        ],
        cms_api_url="https://cms-back-5izr.onrender.com",
    )
    app = create_app(settings=settings)

    def _override_get_db() -> Generator[Session, None, None]:
        db = db_session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app) as test_client:
        yield test_client


# ---------------------------------------------------------------------------
# Health & Security Headers & CORS
# ---------------------------------------------------------------------------


def test_health_ok(client: TestClient) -> None:
    res = client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"
    assert body["version"] == "1.0.0"
    assert body["environment"] == "development"
    assert "timestamp" in body


def test_security_headers_and_cors_policy(client: TestClient) -> None:
    allowed_res = client.get(
        "/health",
        headers={"Origin": "https://z3k-erick.github.io"},
    )
    assert allowed_res.status_code == 200
    assert allowed_res.headers["X-Content-Type-Options"] == "nosniff"
    assert allowed_res.headers["X-Frame-Options"] == "DENY"
    assert allowed_res.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert (
        allowed_res.headers.get("access-control-allow-origin")
        == "https://z3k-erick.github.io"
    )

    disallowed_res = client.get(
        "/health",
        headers={"Origin": "https://evil-attacker.example"},
    )
    assert disallowed_res.status_code == 200
    assert "access-control-allow-origin" not in disallowed_res.headers


# ---------------------------------------------------------------------------
# Sync & Async Builds
# ---------------------------------------------------------------------------


def test_sync_build_and_serve_site(client: TestClient) -> None:
    payload = _sample_build_payload()
    res = client.post("/api/v1/builds", json=payload)
    assert res.status_code == 201
    data = res.json()
    assert data["status"] == "READY"
    assert data["slug"] == "mi-articulo-estatico"
    assert data["public_url"] == "/sites/mi-articulo-estatico"
    assert data["engine"] == "python-html5"
    assert len(data["sha256_hash"]) == 64
    assert data["byte_size"] > 0

    site_res = client.get("/sites/mi-articulo-estatico")
    assert site_res.status_code == 200
    assert "text/html" in site_res.headers["content-type"]
    assert site_res.headers["etag"] == f'"{data["sha256_hash"]}"'
    assert site_res.headers["cache-control"] == "public, max-age=60"
    assert "IBM Plex Mono" in site_res.text
    assert "Artículo de Prueba" in site_res.text

    # Conditional 304 on /sites/{slug}
    not_modified = client.get(
        "/sites/mi-articulo-estatico",
        headers={"If-None-Match": site_res.headers["etag"]},
    )
    assert not_modified.status_code == 304

    # Unknown slug returns clean HTML 404
    missing = client.get("/sites/slug-inexistente")
    assert missing.status_code == 404
    assert "text/html" in missing.headers["content-type"]


def test_async_build_returns_202_and_completes_in_background(
    client: TestClient,
) -> None:
    payload = _sample_build_payload(slug="async-page")
    res = client.post("/api/v1/builds?async_mode=true", json=payload)
    assert res.status_code == 202
    data = res.json()
    assert data["status"] == "PENDING"
    artifact_id = data["artifact_id"]

    # TestClient executes BackgroundTasks before returning; artifact is now READY
    detail_res = client.get(f"/api/v1/artifacts/{artifact_id}")
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["status"] == "READY"
    assert detail["integrity_verified"] is True
    assert len(detail["sha256_hash"]) == 64


# ---------------------------------------------------------------------------
# Idempotency-Key
# ---------------------------------------------------------------------------


def test_idempotency_replay_and_conflict(client: TestClient) -> None:
    payload = _sample_build_payload(slug="idempotent-page")
    headers = {"Idempotency-Key": "idem-key-001"}

    first = client.post("/api/v1/builds", json=payload, headers=headers)
    assert first.status_code == 201
    assert "x-idempotent-replay" not in first.headers

    replay = client.post("/api/v1/builds", json=payload, headers=headers)
    assert replay.status_code == 201
    assert replay.headers.get("x-idempotent-replay") == "true"
    assert replay.json()["artifact_id"] == first.json()["artifact_id"]

    different_payload = _sample_build_payload(
        slug="idempotent-page",
        title="Título Modificado",
    )
    conflict = client.post("/api/v1/builds", json=different_payload, headers=headers)
    assert conflict.status_code == 409


# ---------------------------------------------------------------------------
# Pydantic v2 Validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_overrides",
    [
        {"slug": "Invalid Slug!"},
        {"slug": "-leading-dash"},
        {"canvas_blocks": []},
        {"font_size_px": 8},
        {"font_size_px": 48},
        {"text_align": "justify"},
    ],
)
def test_validation_errors_return_422(
    client: TestClient,
    bad_overrides: dict[str, Any],
) -> None:
    payload = _sample_build_payload(**bad_overrides)
    res = client.post("/api/v1/builds", json=payload)
    assert res.status_code == 422


# ---------------------------------------------------------------------------
# XSS Sanitization
# ---------------------------------------------------------------------------


def test_xss_payload_is_strictly_sanitized(client: TestClient) -> None:
    payload = _sample_build_payload(
        slug="xss-safe-page",
        title='Demo <script>alert("xss")</script>',
        canvas_blocks=[
            {"type": "paragraph", "content": "<script>alert(1)</script>Texto seguro"},
            {
                "type": "image",
                "src": "javascript:alert(1)",
                "alt": "Imagen maliciosa",
            },
            {
                "type": "markdown",
                "content": (
                    "[Click](javascript:alert(1)) "
                    "<script>window.pwn=1</script> "
                    '<img src="https://example.com/ok.png" onerror="alert(2)">'
                ),
            },
        ],
    )
    build_res = client.post("/api/v1/builds", json=payload)
    assert build_res.status_code == 201

    html_res = client.get("/sites/xss-safe-page")
    assert html_res.status_code == 200
    body_lower = html_res.text.lower()
    assert "<script>" not in body_lower
    assert "javascript:" not in body_lower
    assert "onerror=" not in body_lower
    assert "https://example.com/ok.png" in html_res.text


# ---------------------------------------------------------------------------
# Integrity SHA-256, Auto-Repair, ETag List, Rebuild & Idempotent Delete
# ---------------------------------------------------------------------------


def test_integrity_auto_repair_etag_rebuild_and_delete(
    client: TestClient,
    db_session_factory: sessionmaker[Session],
) -> None:
    payload = _sample_build_payload(slug="integrity-page")
    created = client.post("/api/v1/builds", json=payload).json()
    artifact_id = created["artifact_id"]
    original_hash = created["sha256_hash"]

    # List artifacts with ETag / If-None-Match
    list_res = client.get("/api/v1/artifacts?slug=integrity-page&limit=10&offset=0")
    assert list_res.status_code == 200
    assert list_res.json()["total"] == 1
    etag = list_res.headers["etag"]

    list_304 = client.get(
        "/api/v1/artifacts?slug=integrity-page&limit=10&offset=0",
        headers={"If-None-Match": etag},
    )
    assert list_304.status_code == 304

    # Corrupt stored HTML directly in DB to trigger SHA-256 auto-repair
    with db_session_factory() as db:
        art = db.get(Artifact, artifact_id)
        assert art is not None
        art.html_content = "<html>corrupted</html>"
        db.commit()

    repaired_res = client.get(f"/api/v1/artifacts/{artifact_id}")
    assert repaired_res.status_code == 200
    repaired = repaired_res.json()
    assert repaired["integrity_verified"] is True
    assert repaired["auto_repaired"] is True
    assert repaired["sha256_hash"] == original_hash

    # Force clean rebuild
    rebuild_res = client.post(f"/api/v1/artifacts/{artifact_id}/rebuild")
    assert rebuild_res.status_code == 200
    assert rebuild_res.json()["sha256_hash"] == original_hash
    assert rebuild_res.json()["integrity_verified"] is True

    # Idempotent DELETE: 204 first, 404 second
    del_first = client.delete(f"/api/v1/artifacts/{artifact_id}")
    assert del_first.status_code == 204

    del_second = client.delete(f"/api/v1/artifacts/{artifact_id}")
    assert del_second.status_code == 404


# ---------------------------------------------------------------------------
# CMS Integration (/api/v1/builds/from-cms/{document_id})
# ---------------------------------------------------------------------------


def test_build_from_cms_published_draft_and_not_found(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cms_docs: dict[str, tuple[int, dict[str, Any]]] = {
        "pub-1": (
            200,
            {
                "id": "pub-1",
                "slug": "desde-el-cms",
                "title": "Documento Publicado",
                "status": "PUBLICADO",
                "frozen_template": "blog-v1",
                "metadata_values": {"autor": "CMS"},
                "canvas_blocks": [{"type": "paragraph", "content": "Publicado!"}],
                "style_config": {"font_family": "inter", "font_size_px": 18, "text_align": "left"},
            },
        ),
        "draft-2": (
            200,
            {
                "id": "draft-2",
                "slug": "borrador-cms",
                "title": "Borrador",
                "status": "BORRADOR",
                "canvas_blocks": [{"type": "paragraph", "content": "Aún borrador"}],
            },
        ),
        "review-3": (
            200,
            {
                "id": "review-3",
                "slug": "en-revision-cms",
                "title": "En Revisión",
                "status": "EN_REVISION",
                "canvas_blocks": [{"type": "paragraph", "content": "En revisión"}],
            },
        ),
    }

    class _MockAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def get(self, url: str) -> httpx.Response:
            doc_id = url.rsplit("/", 1)[-1]
            if doc_id not in cms_docs:
                return httpx.Response(404, json={"detail": "Not found"})
            code, body = cms_docs[doc_id]
            return httpx.Response(code, json=body)

    monkeypatch.setattr(httpx, "AsyncClient", _MockAsyncClient)

    ok_res = client.post("/api/v1/builds/from-cms/pub-1")
    assert ok_res.status_code == 201
    assert ok_res.json()["slug"] == "desde-el-cms"
    assert ok_res.json()["status"] == "READY"

    draft_res = client.post("/api/v1/builds/from-cms/draft-2")
    assert draft_res.status_code == 409

    review_res = client.post("/api/v1/builds/from-cms/review-3")
    assert review_res.status_code == 409

    missing_res = client.post("/api/v1/builds/from-cms/unknown-999")
    assert missing_res.status_code == 404


# ---------------------------------------------------------------------------
# Production Configuration Guards
# ---------------------------------------------------------------------------


def test_production_blocks_sqlite_and_wildcard_cors() -> None:
    assert (
        normalize_database_url("postgres://user:pass@host:5432/db")
        == "postgresql+psycopg://user:pass@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql://user:pass@host:5432/db")
        == "postgresql+psycopg://user:pass@host:5432/db"
    )

    with pytest.raises(ValueError, match="SQLite is forbidden"):
        Settings.from_env(
            {
                "APP_ENV": "production",
                "DATABASE_URL": "sqlite:///./ssg_local.db",
                "ALLOWED_ORIGINS": "https://z3k-erick.github.io",
            }
        )

    with pytest.raises(ValueError, match="Wildcard"):
        Settings.from_env(
            {
                "APP_ENV": "production",
                "DATABASE_URL": "postgresql://user:pass@neon.tech/db",
                "ALLOWED_ORIGINS": "*",
            }
        )

    prod_cfg = Settings.from_env(
        {
            "APP_ENV": "production",
            "DEBUG": "true",
            "DATABASE_URL": "postgres://user:pass@neon.tech/db",
            "ALLOWED_ORIGINS": "https://z3k-erick.github.io,https://cms-back-5izr.onrender.com",
        }
    )
    assert prod_cfg.debug is False
    assert prod_cfg.database_url == "postgresql+psycopg://user:pass@neon.tech/db"
