import json

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ASYNC_PG_SCHEME = "postgresql+asyncpg://"


class Settings(BaseSettings):
    env: str = "development"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    # Defaults keep app/test startup working even if .env isn't loaded
    secret_key: str = "dev-secret-change-later"
    # Keep this as string so env parsing never fails in PaaS dashboards.
    # Supports:
    #   - comma-separated: "https://a.com,https://b.com"
    #   - JSON array: '["https://a.com","https://b.com"]'
    allowed_origins: str = "http://localhost:3000"
    # Optional regex for origin matching (e.g. https://.*\.vercel\.app)
    allowed_origin_regex: str | None = None
    # Async SQLAlchemy URL. Local default matches docker-compose.yml (host port 5433).
    database_url: str = "postgresql+asyncpg://privia:privia@localhost:5433/privia"
    frontend_url: str = "http://localhost:3000"

    github_client_id: str | None = None
    github_client_secret: str | None = None
    google_client_id: str | None = None
    google_client_secret: str | None = None

    @model_validator(mode="after")
    def _check_database_url(self) -> "Settings":
        # In production there is no sensible default: fail at startup with a
        # clear message instead of silently connecting to localhost.
        if self.env == "production" and "database_url" not in self.model_fields_set:
            raise ValueError(
                "DATABASE_URL must be set when ENV=production "
                "(e.g. postgresql+asyncpg://user:pass@host:5432/privia)"
            )

        url = self.database_url.strip()
        if url.startswith("sqlite"):
            raise ValueError(
                "SQLite is no longer supported; DATABASE_URL must point to PostgreSQL "
                "with the pgvector extension"
            )
        # Hosting providers hand out postgres:// or postgresql:// URLs; the app
        # needs the asyncpg driver, which also spells sslmode as ssl.
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                url = _ASYNC_PG_SCHEME + url[len(prefix):]
        if not url.startswith(_ASYNC_PG_SCHEME):
            raise ValueError(f"DATABASE_URL must start with {_ASYNC_PG_SCHEME}")
        self.database_url = url.replace("sslmode=", "ssl=")
        return self

    @property
    def allowed_origins_list(self) -> list[str]:
        def normalize(origin: str) -> str:
            cleaned = origin.strip()
            if cleaned.endswith("/"):
                cleaned = cleaned.rstrip("/")
            return cleaned

        raw = (self.allowed_origins or "").strip()
        if not raw:
            return []

        if raw.startswith("["):
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                return [normalize(str(origin)) for origin in parsed if normalize(str(origin))]

        return [normalize(origin) for origin in raw.split(",") if normalize(origin)]

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )


settings = Settings()
