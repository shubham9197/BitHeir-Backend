"""Uniswap V3 historical pool data.

Never fabricates pool history before Uniswap V3 existed.
If subgraph data is unavailable, the simulator uses a labelled SIMULATED LP model.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any

from pymongo import UpdateOne
from pymongo.database import Database

from app.config import get_settings
from app.database import iso_date, parse_date
from app.services.http_client import DataFetchError, post_json

logger = logging.getLogger(__name__)

POOLS = {
    "ETH/USDC": {
        "ethereum": {
            "address": "0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640",
            "fee_tier": 0.0005,
            "pair": "ETH/USDC",
        },
        "ethereum-3000": {
            "address": "0x8ad599c3a0ff1de082011efddc58f1908eb6e6d8",
            "fee_tier": 0.003,
            "pair": "ETH/USDC",
        },
    },
    "WBTC/USDC": {
        "ethereum": {
            "address": "0x99ac8ca7087fa4a2a1fb6357269965a2014abc35",
            "fee_tier": 0.003,
            "pair": "WBTC/USDC",
        }
    },
}

UNISWAP_V3_LAUNCH = date(2021, 5, 5)


class UniswapDataService:
    def pool_catalog(self) -> dict[str, Any]:
        return {
            "launch_date": str(UNISWAP_V3_LAUNCH),
            "pools": POOLS,
            "note": (
                "Uniswap V3 history starts on 2021-05-05. "
                "Earlier LP income, if shown, is SIMULATED."
            ),
        }

    def fetch_subgraph_days(self, pool_address: str, first: int = 1000) -> list[dict[str, Any]]:
        settings = get_settings()
        if not settings.the_graph_api_key:
            raise DataFetchError("THE_GRAPH_API_KEY is not configured.")
        url = (
            "https://gateway.thegraph.com/api/"
            f"{settings.the_graph_api_key}/subgraphs/id/5zvR82QoaXYFyDEKLZ9t6v9adgnptxYpKpSbxtgVENFV"
        )
        query = """
        query PoolDays($pool: String!, $first: Int!, $skip: Int!) {
          poolDayDatas(first: $first, skip: $skip, orderBy: date, orderDirection: desc,
            where: { pool: $pool }) {
            date
            volumeUSD
            tvlUSD
            feesUSD
            liquidity
            txCount
            token0Price
            token1Price
          }
        }
        """
        rows = []
        skip = 0
        while skip < 5000:
            payload = post_json(
                url,
                {"query": query, "variables": {"pool": pool_address.lower(), "first": first, "skip": skip}},
            )
            if payload.get("errors"):
                raise DataFetchError(str(payload["errors"]))
            days = payload.get("data", {}).get("poolDayDatas") or []
            if not days:
                break
            for item in days:
                bar_date = datetime.utcfromtimestamp(int(item["date"])).date()
                if bar_date < UNISWAP_V3_LAUNCH:
                    continue
                rows.append(
                    {
                        "bar_date": bar_date,
                        "volume_usd": float(item.get("volumeUSD") or 0.0),
                        "tvl_usd": float(item.get("tvlUSD") or 0.0),
                        "fees_usd": float(item.get("feesUSD") or 0.0),
                        "liquidity": float(item.get("liquidity") or 0.0),
                        "tx_count": int(item.get("txCount") or 0),
                        "token0_price": float(item["token0Price"]) if item.get("token0Price") else None,
                        "token1_price": float(item["token1Price"]) if item.get("token1Price") else None,
                    }
                )
            if len(days) < first:
                break
            skip += first
        return rows

    def collect_all_pools(self, db: Database) -> dict[str, Any]:
        results = []
        for pair, networks in POOLS.items():
            for network in networks:
                results.append(self.collect(db, pair=pair, network=network))
        updated = [row for row in results if row.get("status") == "updated"]
        return {
            "status": "updated" if updated else "unavailable",
            "pools": results,
            "label": "HISTORICAL" if updated else "SIMULATED",
        }

    def collect(self, db: Database, pair: str = "ETH/USDC", network: str = "ethereum") -> dict[str, Any]:
        catalog = POOLS.get(pair, {}).get(network) or POOLS.get(pair, {}).get("ethereum")
        if not catalog:
            return {
                "status": "unsupported",
                "pair": pair,
                "label": "SIMULATED",
                "message": "Pool is not in the initial catalog. Simulated LP model will be used.",
            }
        try:
            rows = self.fetch_subgraph_days(catalog["address"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("Uniswap subgraph fetch failed: %s", exc)
            self._touch_coverage(
                db,
                dataset=f"UNISWAP_{pair}",
                source="unavailable",
                label="SIMULATED",
                notes=(
                    "Historical Uniswap pool data was not downloaded. "
                    "LP income uses a labelled simulated model. "
                    f"Reason: {exc}"
                ),
            )
            return {
                "status": "unavailable",
                "pair": pair,
                "label": "SIMULATED",
                "message": (
                    "Actual Uniswap historical data unavailable. "
                    "A configurable simulated LP return model will be used and labelled SIMULATED."
                ),
                "error": str(exc),
            }

        inserted = 0
        now = datetime.utcnow()
        ops = [
            UpdateOne(
                {
                    "pool_address": catalog["address"],
                    "bar_date": iso_date(row["bar_date"]),
                    "source": "the-graph",
                },
                {
                    "$set": {
                        "pool_address": catalog["address"],
                        "network": network,
                        "pair": pair,
                        "fee_tier": catalog["fee_tier"],
                        "bar_date": iso_date(row["bar_date"]),
                        "volume_usd": row["volume_usd"],
                        "tvl_usd": row["tvl_usd"],
                        "fees_usd": row["fees_usd"],
                        "liquidity": row["liquidity"],
                        "token0_price": row["token0_price"],
                        "token1_price": row["token1_price"],
                        "tx_count": row["tx_count"],
                        "source": "the-graph",
                        "label": "HISTORICAL",
                        "ingested_at": now,
                    }
                },
                upsert=True,
            )
            for row in rows
        ]
        if ops:
            result = db.uniswap_pool_days.bulk_write(ops, ordered=False)
            inserted = int(result.upserted_count)
        stored = list(db.uniswap_pool_days.find({"pair": pair}))
        dates = [parse_date(r["bar_date"]) for r in stored]
        self._touch_coverage(
            db,
            dataset=f"UNISWAP_{pair}",
            source="the-graph",
            label="HISTORICAL",
            start=min(dates) if dates else None,
            end=max(dates) if dates else None,
            count=len(stored),
            notes="Pool day data from Uniswap V3 subgraph. No pre-launch history is stored.",
        )
        return {
            "status": "updated",
            "pair": pair,
            "inserted": inserted,
            "rows": len(stored),
            "label": "HISTORICAL",
            "start": str(min(dates)) if dates else None,
            "end": str(max(dates)) if dates else None,
        }

    def _touch_coverage(
        self,
        db: Database,
        dataset: str,
        source: str,
        label: str,
        notes: str,
        start: date | None = None,
        end: date | None = None,
        count: int = 0,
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
