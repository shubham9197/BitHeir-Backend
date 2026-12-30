"""Platform fee comparison endpoints."""

from __future__ import annotations

from fastapi import APIRouter

from app.engines.platform_fee_engine import PRESET_FEES, compare_platform_fees
from app.schemas import SnapshotRequest

router = APIRouter(prefix="/api/platform-fees", tags=["platform-fees"])


@router.post("/compare")
def compare_fees(req: SnapshotRequest) -> dict:
    loan = req.borrow_amount if req.borrow_amount is not None else req.btc_quantity * req.btc_price * req.ltv
    gross_lp_income = (
        req.gross_lp_income
        if req.gross_lp_income is not None
        else loan * req.simulated_lp_apr * (req.duration_days / 365.0)
    )
    interest = (
        req.aave_interest
        if req.aave_interest is not None
        else loan * req.borrow_apy * (req.duration_days / 365.0)
    )
    costs = (
        req.gas_and_swap_costs
        if req.gas_and_swap_costs is not None
        else req.gas_entry_usd + req.gas_exit_usd + loan * 0.001
    )
    comparison = compare_platform_fees(
        gross_lp_income=gross_lp_income,
        aave_interest=interest,
        gas_and_swap_costs=costs,
        fee_pcts=PRESET_FEES,
        user_profit_before_platform_fee=gross_lp_income - interest - costs,
    )
    comparison["assumptions"] = {
        "lp_income_label": "BACKTEST" if req.gross_lp_income is not None else "SIMULATED",
        "note": (
            "This comparison uses completed backtest income, interest, and costs when available. "
            "Otherwise it uses the configured simulated LP APR. No fee is recommended automatically."
        ),
        "gross_lp_income": gross_lp_income,
        "aave_interest": interest,
        "gas_and_swap_costs": costs,
    }
    return comparison
