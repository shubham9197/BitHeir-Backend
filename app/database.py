"""MongoDB connection, collection bootstrap, and request dependency."""

from __future__ import annotations

import logging
from collections.abc import Generator
from datetime import date, datetime
from typing import Any

from pymongo import ASCENDING, MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

from app.config import get_settings

logger = logging.getLogger(__name__)

settings = get_settings()
_client: MongoClient | None = None
_db: Database | None = None


def iso_date(value: date | datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def parse_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def get_client() -> MongoClient:
    global _client
    if _client is None:
        if not settings.mongodb_uri:
            raise RuntimeError("MONGODB_URI is not configured.")
        _client = MongoClient(settings.mongodb_uri, serverSelectionTimeoutMS=20000)
    return _client


def get_database() -> Database:
    global _db
    if _db is None:
        _db = get_client()[settings.mongodb_db]
    return _db


def get_database_info() -> dict[str, str | bool]:
    info: dict[str, str | bool] = {
        "dialect": "mongodb",
        "database": settings.mongodb_db,
        "connected": False,
    }
    try:
        get_client().admin.command("ping")
        info["connected"] = True
    except PyMongoError as exc:
        info["error"] = str(exc)
    return info


def get_db() -> Generator[Database, None, None]:
    yield get_database()


def next_id(db: Database, name: str) -> int:
    result = db.counters.find_one_and_update(
        {"_id": name},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=True,
    )
    return int(result["seq"])


def init_db() -> None:
    db = get_database()
    get_client().admin.command("ping")
    db.price_bars.create_index(
        [("asset", ASCENDING), ("bar_date", ASCENDING), ("source", ASCENDING)],
        unique=True,
        name="uq_price_bar",
    )
    db.uniswap_pool_days.create_index(
        [("pool_address", ASCENDING), ("bar_date", ASCENDING), ("source", ASCENDING)],
        unique=True,
        name="uq_uniswap_pool_day",
    )
    db.aave_rate_points.create_index(
        [("market", ASCENDING), ("asset", ASCENDING), ("bar_date", ASCENDING), ("source", ASCENDING)],
        unique=True,
        name="uq_aave_rate_point",
    )
    db.data_coverage.create_index("dataset", unique=True, name="uq_data_coverage_dataset")
    db.scenario_definitions.create_index("name", unique=True, name="uq_scenario_name")
    db.simulation_runs.create_index("created_at")
    logger.info("MongoDB ready: %s", settings.mongodb_db)
