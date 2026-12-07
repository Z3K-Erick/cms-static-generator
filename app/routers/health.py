"""Health check endpoint verifying live database connectivity."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import __version__
from app.core.database import get_db
from app.models import utcnow
from app.schemas import HealthOut

router = APIRouter(tags=["Health"])


@router.get(
    "/health",
    response_model=HealthOut,
    summary="Check service and database health",
    responses={
        200: {"description": "Service and database are healthy"},
        503: {"description": "Database connectivity failed"},
    },
)
def health_check(
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> HealthOut:
    """Execute SELECT 1 against the active database to verify connectivity."""
    cfg = request.app.state.settings
    try:
        db.execute(text("SELECT 1"))
        return HealthOut(
            status="ok",
            database="connected",
            version=__version__,
            environment=cfg.app_env,
            timestamp=utcnow(),
        )
    except SQLAlchemyError:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return HealthOut(
            status="degraded",
            database="disconnected",
            version=__version__,
            environment=cfg.app_env,
            timestamp=utcnow(),
        )
