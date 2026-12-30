"""BitHeir FastAPI application."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import analytics, historical_data, platform_fees, scenarios, simulation
from app.config import get_settings
from app.database import get_database_info, init_db

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
settings = get_settings()


def cors_origins() -> list[str]:
    origins = [item.strip() for item in settings.frontend_origin.split(",") if item.strip()]
    for local in ("http://localhost:5173", "http://127.0.0.1:5173"):
        if local not in origins:
            origins.append(local)
    return origins


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    from app.database import get_database
    from app.services.migrate_sqlite import migrate_sqlite_if_needed

    migrate_sqlite_if_needed(get_database())
    logger.info("Database ready: %s", get_database_info())
    yield


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=(
        "Historical backtesting and financial simulation for BTC collateral, "
        "Aave USDC borrowing, and Uniswap liquidity. No live transactions."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(historical_data.router)
app.include_router(simulation.router)
app.include_router(scenarios.router)
app.include_router(analytics.router)
app.include_router(platform_fees.router)


@app.get("/")
def root() -> dict:
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "docs": "/docs",
        "mode": "simulation-only",
    }


@app.get("/api/health")
def api_health() -> dict:
    return {"status": "ok", "database": get_database_info()}
