"""Aave market configuration and borrow-rate history.

Historical rates are used when available. Otherwise configurable assumptions
are stored and labelled ASSUMED.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from pymongo import UpdateOne
from pymongo.database import Database

from app.database import iso_date
from app.services.http_client import DataFetchError, get_json, post_json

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

    def _apy_from_ray_apr(self, raw_rate: float) -> float:
        apr = float(raw_rate) / 1e27
        return (1.0 + apr / 31_536_000) ** 31_536_000 - 1.0

    def _fetch_aave_api_last_year(self) -> dict[str, float]:
        query = """
        query {
          history: borrowAPYHistory(
            request: {
              chainId: 1
              underlyingToken: "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
              market: "0x87870bca3f3fd6335c3f4ce8392d69350b4fa4e2"
              window: LAST_YEAR
            }
          ) {
            date
            avgRate { value }
          }
        }
        """
        payload = post_json("https://api.v3.aave.com/graphql", {"query": query})
        if payload.get("errors"):
            raise DataFetchError(str(payload["errors"]))
        daily: dict[str, float] = {}
        for item in ((payload.get("data") or {}).get("history")) or []:
            day = str(item.get("date") or "")[:10]
            value = ((item.get("avgRate") or {}).get("value"))
            if day and value is not None:
                daily[day] = float(value)
        return daily

    def _sample_subgraph_day(self, url: str, reserve: str, day: date) -> float | None:
        query = """
        query DayRate($reserve: String!, $lte: Int!) {
          reserveParamsHistoryItems(
            first: 1
            orderBy: timestamp
            orderDirection: desc
            where: { reserve: $reserve, timestamp_lte: $lte }
          ) {
            variableBorrowRate
          }
        }
        """
        end_of_day = int(datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=timezone.utc).timestamp())
        payload = post_json(url, {"query": query, "variables": {"reserve": reserve, "lte": end_of_day}})
        if payload.get("errors"):
            raise DataFetchError(str(payload["errors"]))
        items = ((payload.get("data") or {}).get("reserveParamsHistoryItems")) or []
        if not items:
            return None
        return self._apy_from_ray_apr(float(items[0]["variableBorrowRate"]))

    def fetch_historical_usdc_rates(self) -> list[dict[str, Any]]:
        from app.config import get_settings

        daily: dict[str, float] = {}
        try:
            daily.update(self._fetch_aave_api_last_year())
        except Exception as exc:  # noqa: BLE001
            logger.info("Aave API yearly history unavailable: %s", exc)

        settings = get_settings()
        if settings.the_graph_api_key:
            url = (
                "https://gateway.thegraph.com/api/"
                f"{settings.the_graph_api_key}/subgraphs/id/Cd2gEDVeqnjBn1hSeqFMitw8Q1iiyV9FYUZkLNRcL87g"
            )
            reserve = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb480x2f39d218133afab8f2b819b1066c7e434ad94e9e"
            start = date(2022, 1, 1)
            end = date.today()
            # The subgraph stores many updates per day, so sample weekly and
            # carry the last known historical rate forward to each missing day.
            sample_day = start
            samples: list[tuple[date, float]] = []
            while sample_day <= end:
                if sample_day.isoformat() not in daily:
                    sampled = self._sample_subgraph_day(url, reserve, sample_day)
                    if sampled is not None:
                        samples.append((sample_day, sampled))
                sample_day += timedelta(days=7)
            day = start
            last_apy = None
            sample_idx = 0
            while day <= end:
                key = day.isoformat()
                while sample_idx < len(samples) and samples[sample_idx][0] <= day:
                    last_apy = samples[sample_idx][1]
                    sample_idx += 1
                if key not in daily and last_apy is not None:
                    daily[key] = last_apy
                elif key in daily:
                    last_apy = daily[key]
                day += timedelta(days=1)

        if not daily:
            raise DataFetchError("No historical Aave USDC borrow rates were returned.")
        return [
            {"bar_date": day, "variable_borrow_apy": apy}
            for day, apy in sorted(daily.items())
        ]

    def store_historical_rates(self, db: Database, rows: list[dict[str, Any]], market: str = "aave-v3-ethereum") -> dict[str, Any]:
        now = datetime.utcnow()
        ops: list[UpdateOne] = []
        for row in rows:
            ops.append(
                UpdateOne(
                    {
                        "market": market,
                        "asset": "USDC",
                        "bar_date": row["bar_date"],
                        "source": "aave-v3-subgraph",
                    },
                    {
                        "$set": {
                            "market": market,
                            "asset": "USDC",
                            "bar_date": row["bar_date"],
                            "variable_borrow_apy": float(row["variable_borrow_apy"]),
                            "available_liquidity_usd": None,
                            "source": "aave-v3-subgraph",
                            "label": "HISTORICAL",
                            "ingested_at": now,
                        }
                    },
                    upsert=True,
                )
            )
        if ops:
            db.aave_rate_points.bulk_write(ops, ordered=False)
        dates = [date.fromisoformat(row["bar_date"]) for row in rows]
        self._coverage(
            db,
            dataset="AAVE_USDC_APY",
            source="aave-v3-subgraph",
            label="HISTORICAL",
            start=min(dates),
            end=max(dates),
            count=len(rows),
            notes="Historical Aave V3 USDC borrow APY. Last year uses daily Aave averages. Earlier dates use weekly historical samples carried forward.",
        )
        return {"status": "historical", "label": "HISTORICAL", "rows": len(rows)}

    def latest_historical_apy(self, db: Database) -> float | None:
        row = db.aave_rate_points.find_one(
            {"asset": "USDC", "label": "HISTORICAL"},
            sort=[("bar_date", -1)],
        )
        if not row:
            return None
        return float(row["variable_borrow_apy"])

    def collect(self, db: Database, assumed_apy: float = 0.05) -> dict[str, Any]:
        end = date.today()
        start = end - timedelta(days=3650)
        try:
            rows = self.fetch_historical_usdc_rates()
            if rows:
                stored = self.store_historical_rates(db, rows)
                return {
                    "market": self.market_config(),
                    "live_snapshot": None,
                    "rates": stored,
                }
        except Exception as exc:  # noqa: BLE001
            logger.info("Historical Aave rates unavailable: %s", exc)
        assumed = self.seed_assumed_rates(db, start, end, assumed_apy=assumed_apy)
        return {
            "market": self.market_config(),
            "live_snapshot": None,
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
