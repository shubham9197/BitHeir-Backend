"""Analytics helpers for dashboard overview and P&L."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pymongo.database import Database

from app.database import get_db
from app.engines.impermanent_loss_engine import scenario_impermanent_loss
from app.engines.liquidation_engine import stress_btc_moves
from app.engines.uniswap_lp_engine import default_range, open_position
from app.schemas import SnapshotRequest
from app.services.btc_price_service import BtcPriceService
from app.services.data_collector import DataCollector
from app.services.eth_price_service import EthPriceService

router = APIRouter(prefix="/api/analytics", tags=["analytics"])
collector = DataCollector()


@router.get("/overview")
def overview(db: Database = Depends(get_db)) -> dict:
    btc = BtcPriceService().current_price(db)
    eth = EthPriceService().current_price(db)
    coverage = collector.coverage(db)
    warnings = []
    for item in coverage:
        if item["label"] in {"SAMPLE", "ASSUMED", "SIMULATED"}:
            warnings.append(f"{item['dataset']} is labelled {item['label']}: {item['notes']}")
    if not coverage:
        warnings.append("No historical data loaded yet. Collect data or upload CSV files.")
    return {
        "btc": btc,
        "eth": eth,
        "coverage": coverage,
        "warnings": warnings,
        "disclaimer": (
            "This application is a historical backtesting and financial simulation platform. "
            "It does not execute wallet transactions, borrowing, or token transfers."
        ),
    }


@router.post("/impermanent-loss")
def il_scenarios(req: SnapshotRequest) -> dict:
    loan = req.btc_quantity * req.btc_price * req.ltv
    lower, upper = default_range(req.eth_price, req.range_width_pct)
    lp = open_position(loan, req.eth_price, lower, upper, pool_fee_tier=req.fee_tier)
    return {
        "position": lp,
        "scenarios": scenario_impermanent_loss(
            float(lp["liquidity"]),
            float(lp["amount0"]),
            float(lp["amount1"]),
            req.eth_price,
            lower,
            upper,
        ),
        "model": "UNISWAP_V3_CONCENTRATED",
    }


@router.post("/liquidation-stress")
def liquidation_stress(req: SnapshotRequest) -> dict:
    debt = (req.borrow_amount if req.borrow_amount is not None else req.btc_quantity * req.btc_price * req.ltv)
    interest = debt * req.borrow_apy * (req.duration_days / 365.0)
    total_debt = debt + interest
    return {
        "total_debt": total_debt,
        "scenarios": stress_btc_moves(req.btc_quantity, req.btc_price, total_debt, req.liquidation_threshold),
    }
