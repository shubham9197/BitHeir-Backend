"""Scenario comparison, stress tests, and saved scenarios."""

from __future__ import annotations

import json

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pymongo.database import Database

from app.database import get_db, next_id
from app.engines.backtesting_engine import MarketFrame, run_strategy_comparison
from app.engines.client_report_engine import run_client_report
from app.engines.scenario_testing_engine import run_scenario_lab
from app.engines.stress_engine import apply_stress, baseline_from_inputs, run_standard_stress_grid
from app.schemas import ScenarioLabRequest, ScenarioSaveRequest, SimulationRequest, StressRequest
from app.services.data_collector import DataCollector
from app.api.simulation import _config_from_request
from app.utils.validators import ValidationError

router = APIRouter(prefix="/api/scenarios", tags=["scenarios"])
collector = DataCollector()


@router.post("/compare")
def compare(req: SimulationRequest, db: Database = Depends(get_db)) -> dict:
    try:
        market = collector.market_frame(db)
        frame = MarketFrame(
            bars=market["bars"],
            aave_rates=market["aave_rates"],
            uniswap_days=market["uniswap_days"],
            price_source=market["price_source"],
            price_label=market["price_label"],
            aave_label=market["aave_label"],
            uniswap_label=market["uniswap_label"],
        )
        return run_strategy_comparison(frame, _config_from_request(req))
    except (ValidationError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/client-report")
def client_report(req: ScenarioLabRequest, db: Database = Depends(get_db)) -> dict:
    try:
        market = collector.market_frame(db)
        frame = MarketFrame(
            bars=market["bars"],
            aave_rates=market["aave_rates"],
            uniswap_days=market["uniswap_days"],
            price_source=market["price_source"],
            price_label=market["price_label"],
            aave_label=market["aave_label"],
            uniswap_label=market["uniswap_label"],
        )
        return run_client_report(frame, btc_quantity=req.btc_quantity)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/lab")
def scenario_lab(req: ScenarioLabRequest, db: Database = Depends(get_db)) -> dict:
    try:
        market = collector.market_frame(db)
        frame = MarketFrame(
            bars=market["bars"],
            aave_rates=market["aave_rates"],
            uniswap_days=market["uniswap_days"],
            price_source=market["price_source"],
            price_label=market["price_label"],
            aave_label=market["aave_label"],
            uniswap_label=market["uniswap_label"],
        )
        return run_scenario_lab(
            frame,
            btc_quantity=req.btc_quantity,
            window_days=req.window_days,
            strategy=req.strategy,
        )
    except (ValidationError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/stress")
def stress(req: StressRequest) -> dict:
    debt = req.btc_quantity * req.btc_price * req.ltv
    base = baseline_from_inputs(
        req.btc_quantity,
        req.btc_price,
        req.eth_price,
        debt,
        req.liquidation_threshold,
        req.borrow_apy,
        debt,
    )
    if req.shocks:
        return {"result": apply_stress(base, req.shocks), "label": "STRESS_SIMULATION"}
    return {
        "baseline": base,
        "results": run_standard_stress_grid(base, combine=req.combine),
        "label": "STRESS_SIMULATION",
    }


@router.post("/save")
def save_scenario(req: ScenarioSaveRequest, db: Database = Depends(get_db)) -> dict:
    payload = req.config.model_dump_json()
    existing = db.scenario_definitions.find_one({"name": req.name})
    if existing:
        db.scenario_definitions.update_one(
            {"name": req.name},
            {"$set": {"description": req.description, "config_json": payload}},
        )
    else:
        db.scenario_definitions.insert_one(
            {
                "id": next_id(db, "scenario_definitions"),
                "name": req.name,
                "description": req.description,
                "config_json": payload,
                "created_at": datetime.utcnow(),
            }
        )
    return {"status": "saved", "name": req.name}


@router.get("/saved")
def list_saved(db: Database = Depends(get_db)) -> dict:
    rows = list(db.scenario_definitions.find().sort("id", -1))
    return {
        "scenarios": [
            {
                "id": r.get("id"),
                "name": r.get("name"),
                "description": r.get("description", ""),
                "config": json.loads(r.get("config_json") or "{}"),
            }
            for r in rows
        ]
    }
