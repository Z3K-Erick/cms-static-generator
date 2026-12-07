"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache

DEFAULT_DEV_DATABASE_URL = "sqlite:///./ssg_local.db"
DEFAULT_CMS_API_URL = "https://cms-back-5izr.onrender.com"
DEFAULT_ALLOWED_ORIGINS = (
    "https://z3k-erick.github.io,"
    "https://cms-back-5izr.onrender.com,"
    "http://localhost:5173,"
    "http://localhost:3000"
)
DEFAULT_PROD_ALLOWED_ORIGINS = (
    "https://z3k-erick.github.io,https://cms-back-5izr.onrender.com"
)


def normalize_database_url(raw_url: str) -> str:
    """Normalize PostgreSQL URLs to use the psycopg v3 SQLAlchemy dialect."""
    url = raw_url.strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_origins(raw_origins: str) -> list[str]:
    return [origin.strip().rstrip("/") for origin in raw_origins.split(",") if origin.strip()]


@dataclass(frozen=True)
class Settings:
    """Validated runtime settings for cms-static-generator."""

    app_name: str = "cms-static-generator"
    app_version: str = "1.0.0"
    app_env: str = "development"
    debug: bool = False
    port: int = 8002
    database_url: str = DEFAULT_DEV_DATABASE_URL
    allowed_origins: list[str] = field(default_factory=list)
    cms_api_url: str = DEFAULT_CMS_API_URL
    idempotency_ttl_hours: int = 24
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_recycle: int = 1800

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        """Build and validate settings from the given mapping or os.environ."""
        source = env if env is not None else os.environ

        app_env = source.get("APP_ENV", "development").strip().lower()
        if app_env not in {"development", "production"}:
            raise ValueError(
                f"Invalid APP_ENV='{app_env}'. Expected 'development' or 'production'."
            )

        is_prod = app_env == "production"
        debug = False if is_prod else _parse_bool(source.get("DEBUG"), default=True)

        port_raw = source.get("PORT", "8002").strip()
        try:
            port = int(port_raw)
        except ValueError as exc:
            raise ValueError(f"Invalid PORT='{port_raw}'. Expected an integer.") from exc

        raw_db_url = source.get("DATABASE_URL", "").strip()
        if is_prod:
            if not raw_db_url:
                raise ValueError(
                    "DATABASE_URL is required when APP_ENV=production and must use PostgreSQL."
                )
            database_url = normalize_database_url(raw_db_url)
            if database_url.lower().startswith("sqlite"):
                raise ValueError(
                    "SQLite is forbidden when APP_ENV=production. Configure a PostgreSQL DATABASE_URL."
                )
            if not database_url.lower().startswith("postgresql+psycopg://"):
                raise ValueError(
                    "DATABASE_URL in production must be a PostgreSQL connection string."
                )
        else:
            database_url = (
                normalize_database_url(raw_db_url)
                if raw_db_url
                else DEFAULT_DEV_DATABASE_URL
            )

        default_origins = (
            DEFAULT_PROD_ALLOWED_ORIGINS if is_prod else DEFAULT_ALLOWED_ORIGINS
        )
        raw_origins = source.get("ALLOWED_ORIGINS", default_origins)
        allowed_origins = _parse_origins(raw_origins)
        if is_prod and ("*" in allowed_origins or not allowed_origins):
            raise ValueError(
                "Wildcard '*' or empty ALLOWED_ORIGINS is forbidden when APP_ENV=production."
            )

        cms_api_url = (
            source.get("CMS_API_URL", DEFAULT_CMS_API_URL).strip().rstrip("/")
            or DEFAULT_CMS_API_URL
        )

        return cls(
            app_env=app_env,
            debug=debug,
            port=port,
            database_url=database_url,
            allowed_origins=allowed_origins,
            cms_api_url=cms_api_url,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings."""
    return Settings.from_env()
