"""Impermanent loss for Uniswap V3 concentrated liquidity.

IL is the difference between holding the original tokens and the LP principal
value. Trading fees are reported separately and are not used to hide IL.
"""

from __future__ import annotations

from app.engines.uniswap_lp_engine import amounts_from_liquidity, position_value_usd
from app.utils.calculations import safe_div
from app.utils.validators import require_positive

ETH_SCENARIO_MOVES = (0.20, 0.50, 1.00, -0.20, -0.50, -0.80)


def concentrated_impermanent_loss(
    liquidity: float,
    initial_amount0: float,
    initial_amount1: float,
    initial_price: float,
    current_price: float,
    price_lower: float,
    price_upper: float,
) -> dict[str, float | str]:
    require_positive("initial_price", initial_price)
    require_positive("current_price", current_price)

    hold_value = initial_amount0 * current_price + initial_amount1
    amount0, amount1 = amounts_from_liquidity(
        liquidity, current_price, price_lower, price_upper
    )
    lp_value = position_value_usd(amount0, amount1, current_price)
    il_usd = lp_value - hold_value
    initial_value = initial_amount0 * initial_price + initial_amount1

    return {
        "initial_price": float(initial_price),
        "current_price": float(current_price),
        "price_change_pct": safe_div(current_price - initial_price, initial_price),
        "initial_asset_value": initial_value,
        "holding_strategy_value": hold_value,
        "lp_principal_value": lp_value,
        "lp_amount0": amount0,
        "lp_amount1": amount1,
        "impermanent_loss_usd": il_usd,
        "impermanent_loss_pct": safe_div(il_usd, hold_value),
        "price_lower": float(price_lower),
        "price_upper": float(price_upper),
        "model": "UNISWAP_V3_CONCENTRATED",
        "assumptions": (
            "IL compares LP principal (excluding fees) with holding the original "
            "token quantities. Concentrated-range math is used. IL is not deducted "
            "again in P&L because P&L uses actual LP position value."
        ),
    }


def full_range_constant_product_il(price_ratio: float) -> float:
    """Classic 50/50 full-range IL percentage. Provided for reference only."""
    require_positive("price_ratio", price_ratio)
    return 2.0 * (price_ratio ** 0.5) / (1.0 + price_ratio) - 1.0


def scenario_impermanent_loss(
    liquidity: float,
    initial_amount0: float,
    initial_amount1: float,
    initial_price: float,
    price_lower: float,
    price_upper: float,
    moves: tuple[float, ...] = ETH_SCENARIO_MOVES,
) -> list[dict[str, float | str]]:
    results = []
    for move in moves:
        current = initial_price * (1.0 + move)
        row = concentrated_impermanent_loss(
            liquidity,
            initial_amount0,
            initial_amount1,
            initial_price,
            current,
            price_lower,
            price_upper,
        )
        row["scenario_move_pct"] = move
        results.append(row)
    return results
