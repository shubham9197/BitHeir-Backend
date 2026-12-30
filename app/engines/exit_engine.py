"""Exit, conversion, repayment, and collateral release simulation.

Collateral is released only after the simulated protocol confirms full repayment.
A shortfall does not close the loan.
"""

from __future__ import annotations

from app.engines.aave_interest_engine import outstanding_debt
from app.engines.uniswap_lp_engine import value_position
from app.utils.validators import require_positive, require_range


def convert_to_usdc(
    amount0: float,
    amount1: float,
    price: float,
    swap_fee_rate: float,
    pool_fee_tier: float,
) -> dict[str, float]:
    require_positive("amount0", amount0, allow_zero=True)
    require_positive("amount1", amount1, allow_zero=True)
    require_positive("price", price)
    require_range("swap_fee_rate", swap_fee_rate, 0.0, 0.05)
    gross = amount0 * price
    cost = gross * (swap_fee_rate + pool_fee_tier)
    usdc = amount1 + gross - cost
    return {
        "volatile_sold": amount0,
        "usdc_from_sale": gross - cost,
        "usdc_held": amount1,
        "swap_cost": cost,
        "total_usdc": usdc,
    }


def simulate_exit(
    *,
    liquidity: float,
    price: float,
    price_lower: float,
    price_upper: float,
    fees_token0: float,
    fees_token1: float,
    leftover_token0: float = 0.0,
    leftover_usdc: float = 0.0,
    principal: float,
    accrued_interest: float,
    already_repaid: float = 0.0,
    swap_fee_rate: float = 0.0005,
    pool_fee_tier: float = 0.003,
    gas_exit_usd: float = 40.0,
    platform_fee: float = 0.0,
    partial_repay_amount: float | None = None,
) -> dict[str, object]:
    position = value_position(
        liquidity, price, price_lower, price_upper, fees_token0, fees_token1
    )
    amount0 = float(position["amount0"]) + leftover_token0 + fees_token0
    amount1 = float(position["amount1"]) + leftover_usdc + fees_token1

    converted = convert_to_usdc(amount0, amount1, price, swap_fee_rate, pool_fee_tier)
    exit_proceeds = converted["total_usdc"] - gas_exit_usd - platform_fee
    debt_state = outstanding_debt(principal, accrued_interest, already_repaid)
    total_debt = float(debt_state["remaining_debt"])

    repay_target = total_debt if partial_repay_amount is None else min(total_debt, max(0.0, partial_repay_amount))
    available = max(0.0, exit_proceeds)
    repaid_now = min(available, repay_target)
    remaining_after = outstanding_debt(principal, accrued_interest, already_repaid + repaid_now)
    fully_cleared = bool(remaining_after["fully_cleared"])
    shortfall = max(0.0, total_debt - available) if partial_repay_amount is None else max(0.0, repay_target - available)
    leftover_cash = max(0.0, available - repaid_now)

    if fully_cleared and partial_repay_amount is None:
        case = "A_PROFITABLE" if leftover_cash > 1.0 else "B_BREAKEVEN"
        if leftover_cash < -1.0:
            case = "C_LOSS"
    elif fully_cleared:
        case = "PARTIAL_THEN_CLEARED"
    else:
        case = "C_LOSS" if partial_repay_amount is None else "PARTIAL_REPAYMENT"

    if not fully_cleared and exit_proceeds + 1e-9 >= total_debt and partial_repay_amount is None:
        case = "B_BREAKEVEN"

    if partial_repay_amount is None:
        if available > total_debt + 1.0:
            case = "A_PROFITABLE"
        elif abs(available - total_debt) <= 1.0:
            case = "B_BREAKEVEN"
        else:
            case = "C_LOSS"

    collateral_released = fully_cleared and partial_repay_amount is None
    loan_closed = fully_cleared and partial_repay_amount is None

    return {
        "lp_position": position,
        "final_token0": amount0,
        "final_usdc_before_conversion": amount1,
        "conversion": converted,
        "fees_collected_usd": fees_token0 * price + fees_token1,
        "gas_exit_usd": gas_exit_usd,
        "platform_fee": platform_fee,
        "exit_proceeds_usdc": exit_proceeds,
        "outstanding_principal": remaining_after["remaining_principal"] if not fully_cleared else 0.0,
        "outstanding_interest": remaining_after["remaining_interest"] if not fully_cleared else 0.0,
        "total_debt_before_exit": total_debt,
        "repayment_amount": repaid_now,
        "additional_usdc_required": shortfall if not fully_cleared else 0.0,
        "remaining_debt": remaining_after["remaining_debt"],
        "loan_closed": loan_closed,
        "collateral_released": collateral_released,
        "collateral_release_status": (
            "RELEASED" if collateral_released else "LOCKED_PENDING_REPAYMENT"
        ),
        "cash_returned_to_user": leftover_cash if fully_cleared else 0.0,
        "case": case,
        "realized_income": fees_token0 * price + fees_token1,
        "unrealized_lp_value_before_exit": position["principal_value"],
        "notes": (
            "Original token quantities are not assumed to be returned. "
            "Collateral remains locked until debt is fully repaid."
        ),
    }


def classify_exit_case(exit_proceeds: float, total_debt: float, tolerance: float = 1.0) -> str:
    if exit_proceeds > total_debt + tolerance:
        return "A_PROFITABLE"
    if abs(exit_proceeds - total_debt) <= tolerance:
        return "B_BREAKEVEN"
    return "C_LOSS"
