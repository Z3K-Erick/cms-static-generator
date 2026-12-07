"""FastAPI application entrypoint with security headers, CORS, and JSON logging."""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import __version__
from app.core.config import Settings, get_settings
from app.routers import artifacts, builds, health, sites

logger = logging.getLogger("cms_static_generator")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
logger.setLevel(logging.INFO)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    cfg = settings or get_settings()

    application = FastAPI(
        title="CMS Static Generator API",
        description=(
            "Servicio productivo de compilación y entrega de páginas HTML5/CSS3 estáticas "
            "para el ecosistema CMS (compilación 100% Python puro con integridad SHA-256 "
            "y auto-reparación desde snapshots persistentes)."
        ),
        version=__version__,
        debug=cfg.debug,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )

    application.state.settings = cfg

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "Idempotency-Key",
            "If-None-Match",
        ],
        expose_headers=["ETag", "X-Idempotent-Replay", "X-Artifact-SHA256"],
    )

    @application.middleware("http")
    async def structured_logging_and_security_headers(request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)

        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )

        log_payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "latency_ms": latency_ms,
        }
        logger.info(json.dumps(log_payload, ensure_ascii=False))
        return response

    @application.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        error_log = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": "ERROR",
            "method": request.method,
            "path": request.url.path,
            "error_type": type(exc).__name__,
            "message": str(exc) if not cfg.is_production else "Unhandled internal error",
        }
        logger.error(json.dumps(error_log, ensure_ascii=False))

        if cfg.is_production:
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={"detail": "Internal server error"},
            )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": f"{type(exc).__name__}: {exc}"},
        )

    application.include_router(health.router)
    application.include_router(builds.router)
    application.include_router(artifacts.router)
    application.include_router(sites.router)

    return application


app = create_app()
