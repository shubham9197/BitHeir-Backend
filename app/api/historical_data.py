"""Historical data endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pymongo.database import Database

from app.database import get_database_info, get_db
from app.schemas import CollectRequest
from app.services.aave_data_service import AaveDataService
from app.services.btc_price_service import BtcPriceService
from app.services.data_collector import DataCollector
from app.services.eth_price_service import EthPriceService
from app.services.uniswap_data_service import UniswapDataService

router = APIRouter(prefix="/api/data", tags=["historical-data"])
collector = DataCollector()


@router.get("/health")
def health() -> dict:
    return {"status": "ok", "database": get_database_info()}


@router.get("/coverage")
def coverage(db: Database = Depends(get_db)) -> dict:
    return {
        "coverage": collector.coverage(db),
        "btc": BtcPriceService().current_price(db),
        "eth": EthPriceService().current_price(db),
        "database": get_database_info(),
    }


@router.post("/collect")
def collect(payload: CollectRequest, db: Database = Depends(get_db)) -> dict:
    return collector.collect_all(db, years=payload.years, force=payload.force)


@router.get("/prices/{asset}")
def prices(asset: str, limit: int | None = None, db: Database = Depends(get_db)) -> dict:
    asset = asset.upper()
    if asset not in {"BTC", "ETH"}:
        raise HTTPException(400, "asset must be BTC or ETH")
    series = collector.prices(db, asset, limit=limit)
    return {
        "asset": asset,
        "count": len(series),
        "source": series[-1]["source"] if series else None,
        "label": series[-1]["label"] if series else "MISSING",
        "start": series[0]["date"] if series else None,
        "end": series[-1]["date"] if series else None,
        "bars": series,
    }


@router.post("/upload")
async def upload_csv(
    asset: str = Form(...),
    file: UploadFile = File(...),
    db: Database = Depends(get_db),
) -> dict:
    content = await file.read()
    try:
        return collector.upload_csv(db, asset, content)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"CSV upload failed: {exc}") from exc


@router.post("/sample")
def load_sample(db: Database = Depends(get_db)) -> dict:
    btc = collector.load_sample_prices(db, "BTC")
    eth = collector.load_sample_prices(db, "ETH")
    return {
        "btc": btc,
        "eth": eth,
        "warning": "SAMPLE data is synthetic and labelled SAMPLE. It is not historical market data.",
    }


@router.get("/markets")
def markets() -> dict:
    return {
        "aave": AaveDataService().market_config(),
        "uniswap": UniswapDataService().pool_catalog(),
        "ltv_presets": [0.10, 0.15, 0.20, 0.25, 0.30, 0.35],
        "duration_presets": {"3m": 91, "6m": 182, "1y": 365, "2y": 730, "5y": 1825},
        "platform_fee_presets": [0.005, 0.01, 0.02, 0.03, 0.05],
    }
