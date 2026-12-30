"""Simulation and snapshot endpoints."""

from __future__ import annotations

import json
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException
from pymongo.database import Database

from app.database import get_db, next_id
from app.engines.aave_interest_engine import accrue_interest
from app.engines.backtesting_engine import BacktestConfig, MarketFrame, run_backtest
from app.engines.borrowing_engine import validate_borrow
from app.engines.collateral_engine import collateral_snapshot
from app.engines.exit_engine import simulate_exit
from app.engines.impermanent_loss_engine import concentrated_impermanent_loss, scenario_impermanent_loss
from app.engines.liquidation_engine import liquidation_snapshot, stress_btc_moves
from app.engines.profit_loss_engine import compute_profit_loss
from app.engines.uniswap_lp_engine import default_range, estimate_fee_income, open_position, value_position
from app.schemas import SimulationRequest, SnapshotRequest
from app.services.aave_data_service import AaveDataService
from app.services.data_collector import DataCollector
from app.utils.validators import ValidationError

router = APIRouter(prefix="/api/simulation", tags=["simulation"])
collector = DataCollector()


def _market_params(req: SimulationRequest) -> tuple[float, float]:
    market = AaveDataService().market_config(req.aave_market)
    reserve = market["reserves"].get(req.collateral_token, market["reserves"]["WBTC"])
    max_ltv = req.market_max_ltv if req.market_max_ltv is not None else float(reserve["ltv"])
    liq = req.liquidation_threshold if req.liquidation_threshold is not None else float(reserve["liquidation_threshold"])
    return max_ltv, liq


def _config_from_request(req: SimulationRequest) -> BacktestConfig:
    max_ltv, liq = _market_params(req)
    return BacktestConfig(
        btc_quantity=req.btc_quantity,
        ltv=req.ltv,
        market_max_ltv=max_ltv,
        liquidation_threshold=liq,
        duration_days=req.duration_days,
        start_date=req.start_date,
        end_date=req.end_date,
        interest_method=req.interest_method,
        fixed_borrow_apy=req.borrow_apy,
        use_historical_apy=req.use_historical_apy,
        pool_pair=req.pool_pair,
        fee_tier=req.fee_tier,
        range_width_pct=req.range_width_pct,
        lower_price=req.lower_price,
        upper_price=req.upper_price,
        eth_allocation_pct=req.eth_allocation_pct,
        swap_fee_rate=req.swap_fee_rate,
        gas_entry_usd=req.gas_entry_usd,
        gas_exit_usd=req.gas_exit_usd,
        platform_fee_pct=req.platform_fee_pct,
        platform_fee_model=req.platform_fee_model,
        platform_fixed_fee=req.platform_fixed_fee,
        simulated_lp_apr=req.simulated_lp_apr,
        strategy=req.strategy,
        reinvest_pct=req.reinvest_pct,
        loop_max_iterations=req.loop_max_iterations,
        loop_min_health_factor=req.loop_min_health_factor,
        loop_max_ltv=req.loop_max_ltv,
        network=req.network,
        aave_market=req.aave_market,
        collateral_token=req.collateral_token,
    )


@router.post("/snapshot")
def snapshot(req: SnapshotRequest, db: Database = Depends(get_db)) -> dict:
    try:
        historical_apy = AaveDataService().latest_historical_apy(db)
        borrow_apy = historical_apy if historical_apy is not None else req.borrow_apy
        borrow = validate_borrow(
            req.btc_quantity,
            req.btc_price,
            req.ltv,
            req.market_max_ltv,
            req.liquidation_threshold,
            req.borrow_amount,
        )
        loan = float(borrow["actual_loan_amount"])
        interest = accrue_interest(loan, borrow_apy, req.duration_days)
        interest["apy"] = borrow_apy
        interest["label"] = "HISTORICAL" if historical_apy is not None else "ASSUMED"
        debt = float(interest["total_outstanding_debt"])
        coll = collateral_snapshot(req.btc_quantity, req.btc_price, req.btc_price, debt)
        liq = liquidation_snapshot(req.btc_quantity, req.btc_price, debt, req.liquidation_threshold)
        lower, upper = default_range(req.eth_price, req.range_width_pct)
        lp = open_position(loan, req.eth_price, lower, upper, pool_fee_tier=req.fee_tier)
        valued = value_position(float(lp["liquidity"]), req.eth_price, lower, upper)
        fees = estimate_fee_income(
            float(lp["liquidity"]),
            0.0,
            0.0,
            req.fee_tier,
            True,
            days=req.duration_days,
            simulated_apr=req.simulated_lp_apr,
            position_value=float(valued["principal_value"]),
            data_available=False,
        )
        il = scenario_impermanent_loss(
            float(lp["liquidity"]),
            float(lp["amount0"]),
            float(lp["amount1"]),
            req.eth_price,
            lower,
            upper,
        )
        pnl = compute_profit_loss(
            initial_collateral_value=float(borrow["collateral_value"]),
            current_collateral_value=float(borrow["collateral_value"]),
            btc_quantity=req.btc_quantity,
            borrowed_principal=loan,
            remaining_principal=loan,
            accrued_interest=float(interest["accrued_interest"]),
            lp_principal_value=float(valued["principal_value"]),
            fees_earned=float(fees["fees_usd"]),
            leftover_usdc=float(lp["leftover_usdc"]),
            leftover_volatile_value=float(lp["leftover_token0"]) * req.eth_price,
            gas_costs=req.gas_entry_usd + req.gas_exit_usd,
            swap_costs=float(lp["swap_cost"]),
            platform_fee_model=req.platform_fee_model,
            platform_fee_pct=req.platform_fee_pct,
            realized=False,
        )
        return {
            "borrow": borrow,
            "collateral": coll,
            "interest": interest,
            "liquidation": liq,
            "btc_stress": stress_btc_moves(req.btc_quantity, req.btc_price, debt, req.liquidation_threshold),
            "lp": lp,
            "lp_value": valued,
            "fees": fees,
            "impermanent_loss_scenarios": il,
            "pnl": pnl,
            "warnings": [
                "Snapshot LP income is SIMULATED unless historical pool data is supplied.",
                "Borrowed USDC is not profit.",
            ],
        }
    except ValidationError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/run")
def run_simulation(req: SimulationRequest, db: Database = Depends(get_db)) -> dict:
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
        result = run_backtest(frame, _config_from_request(req))
        run_id = next_id(db, "simulation_runs")
        db.simulation_runs.insert_one(
            {
                "id": run_id,
                "created_at": datetime.utcnow(),
                "strategy": req.strategy,
                "status": "completed",
                "config_json": req.model_dump_json(),
                "result_json": json.dumps(result, default=str),
                "notes": "",
            }
        )
        result["run_id"] = run_id
        return result
    except ValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/exit")
def exit_preview(req: SnapshotRequest) -> dict:
    borrow = validate_borrow(
        req.btc_quantity, req.btc_price, req.ltv, req.market_max_ltv, req.liquidation_threshold, req.borrow_amount
    )
    loan = float(borrow["actual_loan_amount"])
    interest = accrue_interest(loan, req.borrow_apy, req.duration_days)
    lower, upper = default_range(req.eth_price, req.range_width_pct)
    lp = open_position(loan, req.eth_price, lower, upper, pool_fee_tier=req.fee_tier)
    fees = estimate_fee_income(
        float(lp["liquidity"]), 0, 0, req.fee_tier, True, req.duration_days, req.simulated_lp_apr, float(lp["deployed_value"]), False
    )
    return simulate_exit(
        liquidity=float(lp["liquidity"]),
        price=req.eth_price,
        price_lower=lower,
        price_upper=upper,
        fees_token0=0.0,
        fees_token1=float(fees["fees_usd"]),
        leftover_token0=float(lp["leftover_token0"]),
        leftover_usdc=float(lp["leftover_usdc"]),
        principal=loan,
        accrued_interest=float(interest["accrued_interest"]),
        pool_fee_tier=req.fee_tier,
        gas_exit_usd=req.gas_exit_usd,
    )


@router.get("/runs")
def list_runs(db: Database = Depends(get_db)) -> dict:
    rows = list(db.simulation_runs.find().sort("id", -1).limit(20))
    return {
        "runs": [
            {
                "id": r.get("id"),
                "created_at": r["created_at"].isoformat() if r.get("created_at") else None,
                "strategy": r.get("strategy"),
                "status": r.get("status"),
            }
            for r in rows
        ]
    }
