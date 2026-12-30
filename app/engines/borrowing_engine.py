"""Aave borrowing capacity and LTV validation.

Initial maximum LTV is distinct from the liquidation threshold.
A user-selected LTV must not exceed the market's configured max LTV.
"""

from __future__ import annotations

from app.engines.collateral_engine import collateral_value, current_ltv
from app.utils.validators import ValidationError, require_positive, require_range


PRESET_LTVS = (0.10, 0.15, 0.20, 0.25, 0.30, 0.35)


def borrowing_capacity(collateral_usd: float, applicable_ltv: float) -> float:
    require_positive("collateral_usd", collateral_usd, allow_zero=True)
    require_range("applicable_ltv", applicable_ltv, 0.0, 1.0)
    return float(collateral_usd) * float(applicable_ltv)


def remaining_borrowing_capacity(
    collateral_usd: float,
    applicable_ltv: float,
    outstanding_debt: float,
) -> float:
    capacity = borrowing_capacity(collateral_usd, applicable_ltv)
    return max(0.0, capacity - float(outstanding_debt))


def validate_borrow(
    btc_quantity: float,
    btc_price: float,
    requested_ltv: float,
    market_max_ltv: float,
    liquidation_threshold: float,
    requested_borrow: float | None = None,
) -> dict[str, float | str | bool]:
    require_positive("btc_quantity", btc_quantity)
    require_positive("btc_price", btc_price)
    require_range("requested_ltv", requested_ltv, 0.0, 1.0)
    require_range("market_max_ltv", market_max_ltv, 0.0, 1.0)
    require_range("liquidation_threshold", liquidation_threshold, 0.0, 1.0)

    if requested_ltv > market_max_ltv:
        raise ValidationError(
            f"Requested LTV {requested_ltv:.2%} exceeds the selected Aave market "
            f"maximum LTV of {market_max_ltv:.2%}."
        )
    if market_max_ltv > liquidation_threshold:
        raise ValidationError(
            "Market max LTV cannot exceed the liquidation threshold."
        )

    coll = collateral_value(btc_quantity, btc_price)
    max_borrow = borrowing_capacity(coll, requested_ltv)
    protocol_max = borrowing_capacity(coll, market_max_ltv)
    actual = max_borrow if requested_borrow is None else float(requested_borrow)
    require_positive("requested_borrow", actual, allow_zero=True)

    if actual > protocol_max + 1e-9:
        raise ValidationError(
            f"Requested borrow {actual:.2f} USDC exceeds protocol maximum "
            f"{protocol_max:.2f} USDC at market LTV {market_max_ltv:.2%}."
        )
    if actual > max_borrow + 1e-9:
        raise ValidationError(
            f"Requested borrow {actual:.2f} USDC exceeds the user-selected LTV "
            f"capacity of {max_borrow:.2f} USDC."
        )

    return {
        "collateral_value": coll,
        "requested_ltv": requested_ltv,
        "market_max_ltv": market_max_ltv,
        "liquidation_threshold": liquidation_threshold,
        "maximum_borrowing_capacity": max_borrow,
        "protocol_maximum_borrow": protocol_max,
        "actual_loan_amount": actual,
        "current_ltv": current_ltv(actual, coll),
        "remaining_borrowing_capacity": remaining_borrowing_capacity(coll, requested_ltv, actual),
        "ltv_allowed": True,
        "note": (
            "Initial LTV is a borrowing cap. Liquidation uses the separate "
            "liquidation threshold and health factor."
        ),
    }
