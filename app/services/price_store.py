"""Shared MongoDB helpers for daily price bars."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd
from pymongo import UpdateOne
from pymongo.database import Database

from app.database import iso_date, parse_date


def validate_bar(row: dict[str, Any]) -> dict[str, Any] | None:
    try:
        bar_date = row["bar_date"]
        if isinstance(bar_date, str):
            bar_date = date.fromisoformat(bar_date[:10])
        open_ = float(row["open"])
        high = float(row["high"])
        low = float(row["low"])
        close = float(row["close"])
        volume = float(row.get("volume") or 0.0)
    except (KeyError, TypeError, ValueError):
        return None
    if min(open_, high, low, close) <= 0:
        return None
    if high < max(open_, close) or low > min(open_, close):
        high = max(high, open_, close)
        low = min(low, open_, close)
    if bar_date > date.today() + timedelta(days=1):
        return None
    return {
        "bar_date": bar_date,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": max(0.0, volume),
        "pct_change": row.get("pct_change"),
        "source": row.get("source", "UNKNOWN"),
        "label": row.get("label", "HISTORICAL"),
    }


def upsert_price_bars(db: Database, asset: str, rows: list[dict[str, Any]]) -> int:
    written = 0
    prev_close = None
    cleaned: list[dict[str, Any]] = []
    for raw in rows:
        item = validate_bar(raw)
        if item:
            cleaned.append(item)
    cleaned.sort(key=lambda r: r["bar_date"])

    ops: list[UpdateOne] = []
    now = datetime.utcnow()
    for item in cleaned:
        if prev_close:
            item["pct_change"] = (item["close"] - prev_close) / prev_close
        prev_close = item["close"]
        bar_date = iso_date(item["bar_date"])
        ops.append(
            UpdateOne(
                {"asset": asset, "bar_date": bar_date, "source": item["source"]},
                {
                    "$set": {
                        "asset": asset,
                        "bar_date": bar_date,
                        "open": item["open"],
                        "high": item["high"],
                        "low": item["low"],
                        "close": item["close"],
                        "volume": item["volume"],
                        "pct_change": item["pct_change"],
                        "source": item["source"],
                        "label": item["label"],
                        "ingested_at": now,
                    }
                },
                upsert=True,
            )
        )
    if ops:
        result = db.price_bars.bulk_write(ops, ordered=False)
        written = int(result.upserted_count)
    refresh_coverage(db, f"{asset}_PRICE", cleaned[0]["source"] if cleaned else "NONE", asset)
    return written


def latest_bar_date(db: Database, asset: str) -> date | None:
    row = db.price_bars.find_one({"asset": asset, "label": "HISTORICAL"}, sort=[("bar_date", -1)])
    if row is None:
        row = db.price_bars.find_one({"asset": asset}, sort=[("bar_date", -1)])
    return None if row is None else parse_date(row["bar_date"])


def load_price_frame(db: Database, asset: str) -> pd.DataFrame:
    rows = list(db.price_bars.find({"asset": asset}).sort("bar_date", 1))
    if not rows:
        return pd.DataFrame()
    records = [
        {
            "bar_date": parse_date(r["bar_date"]),
            "open": r["open"],
            "high": r["high"],
            "low": r["low"],
            "close": r["close"],
            "volume": r["volume"],
            "pct_change": r.get("pct_change"),
            "source": r["source"],
            "label": r["label"],
        }
        for r in rows
    ]
    df = pd.DataFrame(records)
    df["priority"] = df["label"].map({"HISTORICAL": 0, "SAMPLE": 1}).fillna(2)
    df = df.sort_values(["bar_date", "priority"]).drop_duplicates("bar_date", keep="first")
    return df.drop(columns=["priority"]).reset_index(drop=True)


def refresh_coverage(db: Database, dataset: str, source: str, asset: str | None = None) -> None:
    query: dict[str, Any] = {"asset": asset} if asset else {}
    rows = list(db.price_bars.find(query))
    if not rows:
        return
    dates = [parse_date(r["bar_date"]) for r in rows]
    labels = {r["label"] for r in rows}
    db.data_coverage.update_one(
        {"dataset": dataset},
        {
            "$set": {
                "dataset": dataset,
                "source": source,
                "label": "HISTORICAL" if "HISTORICAL" in labels else next(iter(labels)),
                "start_date": iso_date(min(dates)),
                "end_date": iso_date(max(dates)),
                "row_count": len({(r["bar_date"], r["asset"]) for r in rows}),
                "last_updated": datetime.utcnow(),
                "notes": "",
            }
        },
        upsert=True,
    )
