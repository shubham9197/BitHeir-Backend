"""Aave market configuration and borrow-rate history.

Historical rates are used when available. Otherwise configurable assumptions
are stored and labelled ASSUMED.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

from pymongo import UpdateOne
from pymongo.database import Database

from app.database import iso_date
from app.services.http_client import DataFetchError, get_json

logger = logging.getLogger(__name__)

MARKETS: dict[str, dict[str, Any]] = {
    "aave-v3-ethereum": {
        "name": "Aave V3 Ethereum",
        "network": "ethereum",
        "collateral_assets": ["WBTC", "WETH"],
        "borrow_assets": ["USDC", "USDT", "DAI"],
        "reserves": {
            "WBTC": {
                "ltv": 0.73,
                "liquidation_threshold": 0.78,
                "liquidation_bonus": 0.05,
                "borrowing_enabled": False,
                "usage_as_collateral": True,
            },
            "WETH": {
                "ltv": 0.80,
                "liquidation_threshold": 0.825,
                "liquidation_bonus": 0.05,
                "borrowing_enabled": True,
                "usage_as_collateral": True,
            },
            "USDC": {
                "ltv": 0.75,
                "liquidation_threshold": 0.78,
                "liquidation_bonus": 0.045,
                "borrowing_enabled": True,
                "usage_as_collateral": True,
            },
        },
        "label": "DEFAULT_MARKET_CONFIG",
        "note": (
            "Reserve parameters are configurable defaults based on commonly published "
            "Aave V3 Ethereum values. Confirm against the selected live market."
        ),
    }
}


class AaveDataService:
    def market_config(self, market: str = "aave-v3-ethereum") -> dict[str, Any]:
        if market not in MARKETS:
            market = "aave-v3-ethereum"
        return MARKETS[market]

    def fetch_live_usdc_rate(self) -> dict[str, Any] | None:
        try:
            payload = get_json("https://aave-api-v2.aave.com/data/markets-data")
            return {"source": "aave-api", "label": "LIVE_SNAPSHOT", "raw_available": bool(payload)}
        except (DataFetchError, Exception) as exc:  # noqa: BLE001
            logger.info("Live Aave snapshot unavailable: %s", exc)
            return None

    def seed_assumed_rates(
        self,
        db: Database,
        start: date,
        end: date,
        assumed_apy: float = 0.05,
        market: str = "aave-v3-ethereum",
    ) -> dict[str, Any]:
        historical_count = db.aave_rate_points.count_documents(
            {"market": market, "asset": "USDC", "label": "HISTORICAL"}
        )
        if historical_count:
            return {
                "status": "historical_present",
                "label": "HISTORICAL",
                "rows": historical_count,
            }

        existing_assumed = {
            row["bar_date"]
            for row in db.aave_rate_points.find(
                {"market": market, "asset": "USDC", "source": "assumed"},
                {"bar_date": 1},
            )
        }
        day = start
        ops: list[UpdateOne] = []
        now = datetime.utcnow()
        while day <= end:
            key = iso_date(day)
            if key not in existing_assumed:
                ops.append(
                    UpdateOne(
                        {
                            "market": market,
                            "asset": "USDC",
                            "bar_date": key,
                            "source": "assumed",
                        },
                        {
                            "$set": {
                                "market": market,
                                "asset": "USDC",
                                "bar_date": key,
                                "variable_borrow_apy": assumed_apy,
                                "available_liquidity_usd": None,
                                "source": "assumed",
                                "label": "ASSUMED",
                                "ingested_at": now,
                            }
                        },
                        upsert=True,
                    )
                )
            day += timedelta(days=1)
        inserted = 0
        if ops:
            result = db.aave_rate_points.bulk_write(ops, ordered=False)
            inserted = int(result.upserted_count)
        self._coverage(
            db,
            dataset="AAVE_USDC_APY",
            source="assumed",
            label="ASSUMED",
            start=start,
            end=end,
            count=inserted or len(existing_assumed),
            notes="Historical Aave APY unavailable. Configurable assumed rate stored and labelled ASSUMED.",
        )
        return {
            "status": "assumed",
            "label": "ASSUMED",
            "apy": assumed_apy,
            "inserted": inserted,
            "note": "These rates are assumptions, not historical Aave observations.",
        }

    def collect(self, db: Database, assumed_apy: float = 0.05) -> dict[str, Any]:
        live = self.fetch_live_usdc_rate()
        end = date.today()
        start = end - timedelta(days=3650)
        assumed = self.seed_assumed_rates(db, start, end, assumed_apy=assumed_apy)
        return {
            "market": self.market_config(),
            "live_snapshot": live,
            "rates": assumed,
        }

    def _coverage(
        self,
        db: Database,
        dataset: str,
        source: str,
        label: str,
        start: date,
        end: date,
        count: int,
        notes: str,
    ) -> None:
        db.data_coverage.update_one(
            {"dataset": dataset},
            {
                "$set": {
                    "dataset": dataset,
                    "source": source,
                    "label": label,
                    "start_date": iso_date(start),
                    "end_date": iso_date(end),
                    "row_count": count,
                    "last_updated": datetime.utcnow(),
                    "notes": notes,
                }
            },
            upsert=True,
        )
