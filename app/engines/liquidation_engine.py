"""Aave health factor and liquidation risk.

Health Factor = (Collateral Value × Liquidation Threshold) / Total Debt

Dashboard bands are illustrative alerts. Actual Aave liquidation occurs at HF <= 1.
"""

from __future__ import annotations

from app.engines.collateral_engine import collateral_value, current_ltv
from app.utils.calculations import safe_div
from app.utils.validators import require_positive, require_range

BTC_STRESS_MOVES = (-0.10, -0.20, -0.30, -0.40, -0.50, -0.70)


def health_factor(
    collateral_usd: float,
    liquidation_threshold: float,
    total_debt: float,
) -> float:
    require_positive("collateral_usd", collateral_usd, allow_zero=True)
    require_range("liquidation_threshold", liquidation_threshold, 0.0, 1.0)
    require_positive("total_debt", total_debt, allow_zero=True)
    if total_debt <= 0:
        return float("inf")
    return (collateral_usd * liquidation_threshold) / total_debt


def risk_level(hf: float) -> str:
    if hf == float("inf") or hf > 2.0:
        return "Safe"
    if hf >= 1.5:
        return "Warning"
    if hf > 1.0:
        return "High Risk"
    return "Liquidation Zone"


def liquidation_price(
    btc_quantity: float,
    liquidation_threshold: float,
    total_debt: float,
) -> float | None:
    require_positive("btc_quantity", btc_quantity)
    require_range("liquidation_threshold", liquidation_threshold, 0.0, 1.0)
    require_positive("total_debt", total_debt, allow_zero=True)
    if total_debt <= 0:
        return None
    # HF = 1 => qty * price * LT = debt
    return total_debt / (btc_quantity * liquidation_threshold)


def additional_collateral_required(
    collateral_usd: float,
    liquidation_threshold: float,
    total_debt: float,
    target_hf: float = 2.0,
    btc_price: float | None = None,
) -> dict[str, float]:
    hf = health_factor(collateral_usd, liquidation_threshold, total_debt)
    if total_debt <= 0 or hf >= target_hf:
        return {
            "additional_collateral_usd": 0.0,
            "additional_btc": 0.0,
            "target_health_factor": target_hf,
        }
    required_collateral = (target_hf * total_debt) / liquidation_threshold
    additional_usd = max(0.0, required_collateral - collateral_usd)
    additional_btc = additional_usd / btc_price if btc_price and btc_price > 0 else 0.0
    return {
        "additional_collateral_usd": additional_usd,
        "additional_btc": additional_btc,
        "target_health_factor": target_hf,
    }


def repayment_required_for_hf(
    collateral_usd: float,
    liquidation_threshold: float,
    total_debt: float,
    target_hf: float = 2.0,
) -> float:
    if total_debt <= 0:
        return 0.0
    hf = health_factor(collateral_usd, liquidation_threshold, total_debt)
    if hf >= target_hf:
        return 0.0
    target_debt = (collateral_usd * liquidation_threshold) / target_hf
    return max(0.0, total_debt - target_debt)


def liquidation_snapshot(
    btc_quantity: float,
    btc_price: float,
    total_debt: float,
    liquidation_threshold: float,
    liquidation_bonus: float = 0.05,
    target_hf: float = 2.0,
) -> dict[str, float | str | None | bool]:
    coll = collateral_value(btc_quantity, btc_price)
    hf = health_factor(coll, liquidation_threshold, total_debt)
    liq_price = liquidation_price(btc_quantity, liquidation_threshold, total_debt)
    add = additional_collateral_required(
        coll, liquidation_threshold, total_debt, target_hf, btc_price
    )
    repay = repayment_required_for_hf(coll, liquidation_threshold, total_debt, target_hf)
    shortfall = 0.0
    if hf <= 1.0 and total_debt > 0:
        shortfall = max(0.0, total_debt - coll * liquidation_threshold)

    bonus_cost = 0.0
    if hf <= 1.0:
        # Approximate collateral seized including liquidation bonus.
        bonus_cost = min(coll, total_debt * (1.0 + liquidation_bonus))

    return {
        "btc_quantity": float(btc_quantity),
        "btc_price": float(btc_price),
        "collateral_value": coll,
        "total_debt": float(total_debt),
        "current_ltv": current_ltv(total_debt, coll),
        "liquidation_threshold": float(liquidation_threshold),
        "health_factor": hf if hf != float("inf") else None,
        "health_factor_infinite": hf == float("inf"),
        "risk_level": risk_level(hf),
        "liquidation_price": liq_price,
        "distance_to_liquidation_pct": (
            None if liq_price is None else safe_div(btc_price - liq_price, btc_price)
        ),
        "additional_collateral_usd": add["additional_collateral_usd"],
        "additional_btc": add["additional_btc"],
        "repayment_required": repay,
        "collateral_shortfall": shortfall,
        "estimated_liquidation_bonus_cost": bonus_cost,
        "alert": hf <= 1.5,
        "liquidatable": hf <= 1.0,
        "bands_note": (
            "Safe / Warning / High Risk bands are dashboard alerts. "
            "Aave liquidation is triggered at health factor <= 1.0."
        ),
    }


def apply_liquidation(
    btc_quantity: float,
    btc_price: float,
    principal: float,
    accrued_interest: float,
    liquidation_threshold: float,
    liquidation_bonus: float = 0.05,
) -> dict[str, float | bool]:
    """Seize BTC and repay part of the loan when health factor is at or below 1.

    Aave normally lets a liquidator repay up to 50% of the debt. If health
    factor is below 0.95, the full debt can be repaid. The liquidator receives
    BTC worth the repaid debt plus the liquidation bonus.
    """
    require_positive("btc_quantity", btc_quantity, allow_zero=True)
    require_positive("btc_price", btc_price)
    debt = max(0.0, principal + accrued_interest)
    coll = collateral_value(btc_quantity, btc_price)
    hf = health_factor(coll, liquidation_threshold, debt)
    if hf > 1.0 or debt <= 0 or btc_quantity <= 0:
        return {
            "liquidated": False,
            "btc_quantity": float(btc_quantity),
            "principal": float(principal),
            "accrued_interest": float(accrued_interest),
            "debt": debt,
            "btc_seized": 0.0,
            "debt_repaid": 0.0,
            "health_factor": hf if hf != float("inf") else 0.0,
        }

    close_factor = 1.0 if hf < 0.95 else 0.5
    debt_repaid = debt * close_factor
    seized_usd = min(coll, debt_repaid * (1.0 + liquidation_bonus))
    btc_seized = min(btc_quantity, seized_usd / btc_price if btc_price else 0.0)
    remaining_debt = max(0.0, debt - debt_repaid)
    remaining_ratio = remaining_debt / debt if debt else 0.0
    return {
        "liquidated": True,
        "btc_quantity": max(0.0, btc_quantity - btc_seized),
        "principal": max(0.0, principal * remaining_ratio),
        "accrued_interest": max(0.0, accrued_interest * remaining_ratio),
        "debt": remaining_debt,
        "btc_seized": btc_seized,
        "debt_repaid": debt_repaid,
        "health_factor": hf,
        "close_factor": close_factor,
    }


def stress_btc_moves(
    btc_quantity: float,
    btc_price: float,
    total_debt: float,
    liquidation_threshold: float,
    moves: tuple[float, ...] = BTC_STRESS_MOVES,
) -> list[dict[str, float | str | None | bool]]:
    results = []
    for move in moves:
        new_price = btc_price * (1.0 + move)
        snap = liquidation_snapshot(
            btc_quantity, new_price, total_debt, liquidation_threshold
        )
        snap["btc_move_pct"] = move
        snap["new_btc_price"] = new_price
        results.append(snap)
    return results
