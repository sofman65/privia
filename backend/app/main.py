import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.config import settings
from app.core.database import engine
from app.core.logging import setup_logging


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Schema is managed by Alembic (`alembic upgrade head`), never create_all.
    yield
    await engine.dispose()


def create_app() -> FastAPI:
    setup_logging(settings.env)
    logger = logging.getLogger("app")

    app = FastAPI(
        title="Privia API",
        version="0.2.0",
        debug=settings.env == "development",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins_list,
        allow_origin_regex=settings.allowed_origin_regex,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(api_router)

    logger.info("ENV=%s HOST=%s PORT=%s", settings.env, settings.api_host, settings.api_port)
    return app


app = create_app()
