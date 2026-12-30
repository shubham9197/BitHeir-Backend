"""BTC historical price collection."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from pymongo.database import Database

from app.config import get_settings
from app.services.http_client import DataFetchError, get_json
from app.services.price_store import latest_bar_date, load_price_frame, upsert_price_bars

logger = logging.getLogger(__name__)


class BtcPriceService:
    asset = "BTC"

    def fetch_yahoo(self, start: date, end: date) -> list[dict[str, Any]]:
        period1 = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp())
        period2 = int(datetime(end.year, end.month, end.day, tzinfo=timezone.utc).timestamp()) + 86400
        url = "https://query1.finance.yahoo.com/v8/finance/chart/BTC-USD"
        payload = get_json(
            url,
            params={"period1": period1, "period2": period2, "interval": "1d", "events": "history"},
        )
        result = payload["chart"]["result"][0]
        timestamps = result["timestamp"]
        quote = result["indicators"]["quote"][0]
        rows = []
        for i, ts in enumerate(timestamps):
            close = quote["close"][i]
            if close is None:
                continue
            rows.append(
                {
                    "bar_date": datetime.fromtimestamp(ts, tz=timezone.utc).date(),
                    "open": quote["open"][i] or close,
                    "high": quote["high"][i] or close,
                    "low": quote["low"][i] or close,
                    "close": close,
                    "volume": quote["volume"][i] or 0.0,
                    "source": "yahoo-finance",
                    "label": "HISTORICAL",
                }
            )
        return rows

    def fetch_binance(self, start: date, end: date) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        cursor = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp() * 1000)
        end_ms = int(datetime(end.year, end.month, end.day, tzinfo=timezone.utc).timestamp() * 1000) + 86400000
        while cursor < end_ms:
            payload = get_json(
                "https://api.binance.com/api/v3/klines",
                params={
                    "symbol": "BTCUSDT",
                    "interval": "1d",
                    "startTime": cursor,
                    "endTime": end_ms,
                    "limit": 1000,
                },
            )
            if not payload:
                break
            for candle in payload:
                rows.append(
                    {
                        "bar_date": datetime.fromtimestamp(candle[0] / 1000, tz=timezone.utc).date(),
                        "open": float(candle[1]),
                        "high": float(candle[2]),
                        "low": float(candle[3]),
                        "close": float(candle[4]),
                        "volume": float(candle[5]),
                        "source": "binance",
                        "label": "HISTORICAL",
                    }
                )
            cursor = int(payload[-1][0]) + 86400000
            if len(payload) < 1000:
                break
        return rows

    def fetch_coingecko(self, days: int = 3650) -> list[dict[str, Any]]:
        settings = get_settings()
        headers = {}
        params: dict[str, Any] = {"vs_currency": "usd", "days": str(days), "interval": "daily"}
        url = "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart"
        if settings.coingecko_api_key:
            headers["x-cg-demo-api-key"] = settings.coingecko_api_key
        payload = get_json(url, params=params, headers=headers)
        prices = payload.get("prices") or []
        volumes = {int(v[0]): v[1] for v in payload.get("total_volumes") or []}
        rows = []
        prev = None
        for ts, price in prices:
            bar_date = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).date()
            close = float(price)
            open_ = prev if prev is not None else close
            rows.append(
                {
                    "bar_date": bar_date,
                    "open": open_,
                    "high": max(open_, close),
                    "low": min(open_, close),
                    "close": close,
                    "volume": float(volumes.get(int(ts), 0.0)),
                    "source": "coingecko",
                    "label": "HISTORICAL",
                }
            )
            prev = close
        return rows

    def collect(self, db: Database, years: int = 10, force: bool = False) -> dict[str, Any]:
        settings = get_settings()
        end = date.today()
        start = end - timedelta(days=years * 365 + 5)
        latest = latest_bar_date(db, self.asset)
        if latest and not force:
            start = max(start, latest + timedelta(days=1))
            if start > end:
                frame = load_price_frame(db, self.asset)
                return {
                    "asset": self.asset,
                    "status": "up_to_date",
                    "rows": int(len(frame)),
                    "source": None if frame.empty else str(frame.iloc[-1]["source"]),
                }

        errors: list[str] = []
        rows: list[dict[str, Any]] = []
        source = None
        fetchers = []
        if settings.yahoo_finance_enabled:
            fetchers.append(("yahoo-finance", lambda: self.fetch_yahoo(start, end)))
        if settings.binance_enabled:
            fetchers.append(("binance", lambda: self.fetch_binance(max(start, date(2017, 8, 17)), end)))
        if settings.coingecko_enabled:
            fetchers.append(("coingecko", lambda: self.fetch_coingecko(min(3650, years * 365))))

        for name, fetcher in fetchers:
            try:
                rows = fetcher()
                if rows:
                    source = name
                    break
            except (DataFetchError, Exception) as exc:  # noqa: BLE001
                logger.warning("BTC fetch from %s failed: %s", name, exc)
                errors.append(f"{name}: {exc}")

        if not rows:
            return {
                "asset": self.asset,
                "status": "failed",
                "rows": 0,
                "errors": errors,
                "message": "No BTC data downloaded. Upload CSV or load labelled sample data.",
            }

        written = upsert_price_bars(db, self.asset, rows)
        frame = load_price_frame(db, self.asset)
        return {
            "asset": self.asset,
            "status": "updated",
            "source": source,
            "label": "HISTORICAL",
            "inserted": written,
            "rows": int(len(frame)),
            "start": None if frame.empty else str(frame.iloc[0]["bar_date"]),
            "end": None if frame.empty else str(frame.iloc[-1]["bar_date"]),
            "errors": errors,
        }

    def current_price(self, db: Database) -> dict[str, Any]:
        frame = load_price_frame(db, self.asset)
        if frame.empty:
            return {"asset": self.asset, "price": None, "label": "MISSING"}
        last = frame.iloc[-1]
        return {
            "asset": self.asset,
            "price": float(last["close"]),
            "date": str(last["bar_date"]),
            "source": last["source"],
            "label": last["label"],
        }
