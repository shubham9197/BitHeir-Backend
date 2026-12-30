"""One-time copy of local SQLite history into MongoDB when collections are empty."""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from pymongo.database import Database

from app.config import BASE_DIR
from app.database import iso_date

logger = logging.getLogger(__name__)


def migrate_sqlite_if_needed(db: Database) -> dict[str, int]:
    sqlite_path = Path(BASE_DIR) / "bitheir.db"
    copied = {"price_bars": 0, "aave_rate_points": 0, "data_coverage": 0, "uniswap_pool_days": 0}
    if not sqlite_path.exists():
        return copied
    if db.price_bars.count_documents({}) > 0:
        return copied

    conn = sqlite3.connect(sqlite_path)
    conn.row_factory = sqlite3.Row
    try:
        copied["price_bars"] = _copy_table(db, conn, "price_bars", _price_doc)
        copied["aave_rate_points"] = _copy_table(db, conn, "aave_rate_points", _aave_doc)
        copied["uniswap_pool_days"] = _copy_table(db, conn, "uniswap_pool_days", _uni_doc)
        copied["data_coverage"] = _copy_table(db, conn, "data_coverage", _coverage_doc)
        aave_rows = db.aave_rate_points.count_documents({})
        if aave_rows:
            db.data_coverage.update_one(
                {"dataset": "AAVE_USDC_APY"},
                {"$set": {"row_count": aave_rows}},
            )
        logger.info("Migrated SQLite history into MongoDB: %s", copied)
    except sqlite3.Error as exc:
        logger.warning("SQLite migration skipped: %s", exc)
    finally:
        conn.close()
    return copied


def _copy_table(db: Database, conn: sqlite3.Connection, table: str, mapper) -> int:
    try:
        rows = conn.execute(f"SELECT * FROM {table}").fetchall()
    except sqlite3.Error:
        return 0
    docs = [mapper(dict(row)) for row in rows]
    if not docs:
        return 0
    db[table].insert_many(docs, ordered=False)
    return len(docs)


def _price_doc(row: dict) -> dict:
    return {
        "asset": row["asset"],
        "bar_date": iso_date(row["bar_date"]),
        "open": row["open"],
        "high": row["high"],
        "low": row["low"],
        "close": row["close"],
        "volume": row["volume"],
        "pct_change": row.get("pct_change"),
        "source": row["source"],
        "label": row["label"],
        "ingested_at": datetime.utcnow(),
    }


def _aave_doc(row: dict) -> dict:
    return {
        "market": row["market"],
        "asset": row["asset"],
        "bar_date": iso_date(row["bar_date"]),
        "variable_borrow_apy": row["variable_borrow_apy"],
        "available_liquidity_usd": row.get("available_liquidity_usd"),
        "source": row["source"],
        "label": row["label"],
        "ingested_at": datetime.utcnow(),
    }


def _uni_doc(row: dict) -> dict:
    return {
        "pool_address": row["pool_address"],
        "network": row["network"],
        "pair": row["pair"],
        "fee_tier": row["fee_tier"],
        "bar_date": iso_date(row["bar_date"]),
        "volume_usd": row["volume_usd"],
        "tvl_usd": row["tvl_usd"],
        "fees_usd": row["fees_usd"],
        "liquidity": row["liquidity"],
        "token0_price": row.get("token0_price"),
        "token1_price": row.get("token1_price"),
        "tx_count": row.get("tx_count", 0),
        "source": row["source"],
        "label": row["label"],
        "ingested_at": datetime.utcnow(),
    }


def _coverage_doc(row: dict) -> dict:
    return {
        "dataset": row["dataset"],
        "source": row["source"],
        "label": row["label"],
        "start_date": iso_date(row.get("start_date")),
        "end_date": iso_date(row.get("end_date")),
        "row_count": row.get("row_count", 0),
        "last_updated": datetime.utcnow(),
        "notes": row.get("notes", ""),
    }
