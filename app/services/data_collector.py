"""Orchestrates historical data collection, CSV upload, and sample loading."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd
from pymongo.database import Database

from app.database import parse_date
from app.services.aave_data_service import AaveDataService
from app.services.btc_price_service import BtcPriceService
from app.services.eth_price_service import EthPriceService
from app.services.price_store import load_price_frame, upsert_price_bars
from app.services.uniswap_data_service import UniswapDataService


class DataCollector:
    def __init__(self) -> None:
        self.btc = BtcPriceService()
        self.eth = EthPriceService()
        self.uniswap = UniswapDataService()
        self.aave = AaveDataService()

    def collect_all(self, db: Database, years: int = 10, force: bool = False) -> dict[str, Any]:
        btc = self.btc.collect(db, years=years, force=force)
        eth = self.eth.collect(db, years=years, force=force)
        uni = self.uniswap.collect_all_pools(db)
        aave = self.aave.collect(db)
        if btc.get("status") == "failed":
            if db.price_bars.count_documents({"asset": "BTC", "label": "HISTORICAL"}):
                btc["kept_existing_historical"] = True
            else:
                self.load_sample_prices(db, "BTC")
                btc["sample_loaded"] = True
                btc["label"] = "SAMPLE"
        if eth.get("status") == "failed":
            if db.price_bars.count_documents({"asset": "ETH", "label": "HISTORICAL"}):
                eth["kept_existing_historical"] = True
            else:
                self.load_sample_prices(db, "ETH")
                eth["sample_loaded"] = True
                eth["label"] = "SAMPLE"
        return {"btc": btc, "eth": eth, "uniswap": uni, "aave": aave, "coverage": self.coverage(db)}

    def coverage(self, db: Database) -> list[dict[str, Any]]:
        rows = list(db.data_coverage.find().sort("dataset", 1))
        return [
            {
                "dataset": r.get("dataset"),
                "source": r.get("source"),
                "label": r.get("label"),
                "start_date": r.get("start_date"),
                "end_date": r.get("end_date"),
                "row_count": r.get("row_count", 0),
                "last_updated": r["last_updated"].isoformat() if r.get("last_updated") else None,
                "notes": r.get("notes", ""),
            }
            for r in rows
        ]

    def prices(self, db: Database, asset: str, limit: int | None = None) -> list[dict[str, Any]]:
        frame = load_price_frame(db, asset.upper())
        if limit:
            frame = frame.tail(limit)
        records = []
        for _, row in frame.iterrows():
            records.append(
                {
                    "date": str(row["bar_date"]),
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["volume"]),
                    "pct_change": None if pd.isna(row["pct_change"]) else float(row["pct_change"]),
                    "source": row["source"],
                    "label": row["label"],
                }
            )
        return records

    def upload_csv(self, db: Database, asset: str, content: bytes) -> dict[str, Any]:
        text = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        rows = []
        for raw in reader:
            mapped = {k.strip().lower(): v for k, v in raw.items() if k}
            date_key = "date" if "date" in mapped else "bar_date" if "bar_date" in mapped else "timestamp"
            rows.append(
                {
                    "bar_date": mapped.get(date_key),
                    "open": mapped.get("open") or mapped.get("close"),
                    "high": mapped.get("high") or mapped.get("close"),
                    "low": mapped.get("low") or mapped.get("close"),
                    "close": mapped.get("close") or mapped.get("price"),
                    "volume": mapped.get("volume") or 0,
                    "source": "csv-upload",
                    "label": "HISTORICAL",
                }
            )
        written = upsert_price_bars(db, asset.upper(), rows)
        return {"asset": asset.upper(), "inserted": written, "parsed": len(rows), "source": "csv-upload"}

    def load_sample_prices(self, db: Database, asset: str) -> dict[str, Any]:
        """Deterministic SAMPLE series used only when live history cannot be fetched."""
        end = date.today()
        start = end - timedelta(days=3650)
        rows = []
        price = 1000.0 if asset.upper() == "BTC" else 10.0
        day = start
        i = 0
        while day <= end:
            # Smooth labelled sample path; not historical market data.
            drift = 0.0004
            cycle = 0.012 * ((i % 180) / 180.0 - 0.5)
            price = max(1.0, price * (1.0 + drift + cycle * 0.05))
            rows.append(
                {
                    "bar_date": day,
                    "open": price * 0.995,
                    "high": price * 1.01,
                    "low": price * 0.99,
                    "close": price,
                    "volume": 1_000_000,
                    "source": "sample-generator",
                    "label": "SAMPLE",
                }
            )
            day += timedelta(days=1)
            i += 1
        written = upsert_price_bars(db, asset.upper(), rows)
        return {
            "asset": asset.upper(),
            "inserted": written,
            "label": "SAMPLE",
            "note": "SAMPLE data is synthetic and must not be treated as historical market prices.",
        }

    def market_frame(self, db: Database) -> dict[str, Any]:
        btc = load_price_frame(db, "BTC")
        eth = load_price_frame(db, "ETH")
        if btc.empty or eth.empty:
            raise ValueError("BTC and ETH historical prices must be loaded before simulation.")
        btc = btc.rename(columns={"close": "btc_close", "open": "btc_open"})
        eth = eth.rename(columns={"close": "eth_close", "open": "eth_open"})
        merged = pd.merge(
            btc[["bar_date", "btc_close", "btc_open", "source", "label"]],
            eth[["bar_date", "eth_close", "eth_open"]],
            on="bar_date",
            how="inner",
        )
        rates = list(db.aave_rate_points.find({"asset": "USDC"}))
        uni = list(db.uniswap_pool_days.find())
        rates_df = pd.DataFrame(
            [
                {
                    "bar_date": parse_date(r["bar_date"]),
                    "variable_borrow_apy": r["variable_borrow_apy"],
                    "label": r.get("label"),
                    "source": r.get("source"),
                }
                for r in rates
            ]
        )
        uni_df = pd.DataFrame(
            [
                {
                    "bar_date": parse_date(r["bar_date"]),
                    "volume_usd": r.get("volume_usd", 0.0),
                    "tvl_usd": r.get("tvl_usd", 0.0),
                    "fees_usd": r.get("fees_usd", 0.0),
                    "liquidity": r.get("liquidity", 0.0),
                    "pair": r.get("pair"),
                    "fee_tier": r.get("fee_tier"),
                    "label": r.get("label"),
                }
                for r in uni
            ]
        )
        source = str(merged.iloc[-1]["source"]) if not merged.empty else "UNKNOWN"
        label = str(merged.iloc[-1]["label"]) if not merged.empty else "MISSING"
        aave_label = "ASSUMED"
        if not rates_df.empty and (rates_df["label"] == "HISTORICAL").any():
            aave_label = "HISTORICAL"
        uni_label = "SIMULATED" if uni_df.empty else "HISTORICAL"
        return {
            "bars": merged,
            "aave_rates": rates_df,
            "uniswap_days": uni_df,
            "price_source": source,
            "price_label": label,
            "aave_label": aave_label,
            "uniswap_label": uni_label,
        }
