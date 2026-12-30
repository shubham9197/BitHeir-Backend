"""Uniswap V3 concentrated liquidity simulation.

Convention used by this simulator:
- Human price P is quote per base, e.g. USDC per ETH or USDC per WBTC.
- token0 is the volatile asset (ETH or WBTC).
- token1 is USDC.
- Uniswap price is treated as token1/token0 = P.

This is a financial simulation. It does not submit transactions.
"""

from __future__ import annotations

import math
from typing import Literal

from app.utils.calculations import safe_div
from app.utils.validators import ValidationError, require_positive, require_range

FEE_TIERS = (0.0001, 0.0005, 0.003, 0.01)
TICK_BASE = 1.0001


def price_to_tick(price: float) -> int:
    require_positive("price", price)
    return int(math.floor(math.log(price) / math.log(TICK_BASE)))


def tick_to_price(tick: int) -> float:
    return TICK_BASE ** int(tick)


def sqrt_price(price: float) -> float:
    require_positive("price", price)
    return math.sqrt(price)


def amounts_from_liquidity(
    liquidity: float,
    price: float,
    price_lower: float,
    price_upper: float,
) -> tuple[float, float]:
    """Return (amount_token0, amount_token1) for a V3 position."""
    require_positive("liquidity", liquidity, allow_zero=True)
    require_positive("price", price)
    require_positive("price_lower", price_lower)
    require_positive("price_upper", price_upper)
    if price_lower >= price_upper:
        raise ValidationError("price_lower must be below price_upper.")

    sqrt_p = sqrt_price(price)
    sqrt_l = sqrt_price(price_lower)
    sqrt_u = sqrt_price(price_upper)

    if price <= price_lower:
        amount0 = liquidity * (1.0 / sqrt_l - 1.0 / sqrt_u)
        amount1 = 0.0
    elif price >= price_upper:
        amount0 = 0.0
        amount1 = liquidity * (sqrt_u - sqrt_l)
    else:
        amount0 = liquidity * (1.0 / sqrt_p - 1.0 / sqrt_u)
        amount1 = liquidity * (sqrt_p - sqrt_l)
    return max(0.0, amount0), max(0.0, amount1)


def liquidity_from_amounts(
    amount0: float,
    amount1: float,
    price: float,
    price_lower: float,
    price_upper: float,
) -> float:
    require_positive("amount0", amount0, allow_zero=True)
    require_positive("amount1", amount1, allow_zero=True)
    require_positive("price", price)
    if price_lower >= price_upper:
        raise ValidationError("price_lower must be below price_upper.")

    sqrt_p = sqrt_price(min(max(price, price_lower), price_upper))
    sqrt_l = sqrt_price(price_lower)
    sqrt_u = sqrt_price(price_upper)

    if price <= price_lower:
        denom = 1.0 / sqrt_l - 1.0 / sqrt_u
        return safe_div(amount0, denom)
    if price >= price_upper:
        denom = sqrt_u - sqrt_l
        return safe_div(amount1, denom)

    liq0 = safe_div(amount0, (1.0 / sqrt_p - 1.0 / sqrt_u), default=float("inf"))
    liq1 = safe_div(amount1, (sqrt_p - sqrt_l), default=float("inf"))
    liquidity = min(liq0, liq1)
    if math.isinf(liquidity):
        return 0.0
    return max(0.0, liquidity)


def in_range(price: float, price_lower: float, price_upper: float) -> bool:
    return price_lower < price < price_upper


def position_value_usd(amount0: float, amount1: float, price: float) -> float:
    return amount0 * price + amount1


def open_position(
    usdc_budget: float,
    price: float,
    price_lower: float,
    price_upper: float,
    eth_allocation_pct: float = 0.5,
    swap_fee_rate: float = 0.0005,
    pool_fee_tier: float = 0.003,
) -> dict[str, float | bool | str]:
    """Deploy borrowed USDC into a two-sided V3 position.

    Half (or configured share) of USDC is swapped into the volatile token.
    Swap costs are deducted before liquidity is added.
    """
    require_positive("usdc_budget", usdc_budget, allow_zero=True)
    require_positive("price", price)
    require_range("eth_allocation_pct", eth_allocation_pct, 0.0, 1.0)
    require_range("swap_fee_rate", swap_fee_rate, 0.0, 0.05)
    require_range("pool_fee_tier", pool_fee_tier, 0.0, 0.05)
    if price_lower >= price_upper:
        raise ValidationError("price_lower must be below price_upper.")

    swap_notional = usdc_budget * eth_allocation_pct
    swap_cost = swap_notional * (swap_fee_rate + pool_fee_tier)
    usdc_after_swap = swap_notional - swap_cost
    amount0 = safe_div(usdc_after_swap, price)
    amount1 = usdc_budget - swap_notional

    liquidity = liquidity_from_amounts(amount0, amount1, price, price_lower, price_upper)
    used0, used1 = amounts_from_liquidity(liquidity, price, price_lower, price_upper)
    leftover0 = max(0.0, amount0 - used0)
    leftover1 = max(0.0, amount1 - used1)
    deployed_value = position_value_usd(used0, used1, price)

    return {
        "usdc_budget": float(usdc_budget),
        "entry_price": float(price),
        "price_lower": float(price_lower),
        "price_upper": float(price_upper),
        "tick_lower": float(price_to_tick(price_lower)),
        "tick_upper": float(price_to_tick(price_upper)),
        "amount0": used0,
        "amount1": used1,
        "leftover_token0": leftover0,
        "leftover_usdc": leftover1,
        "liquidity": liquidity,
        "swap_cost": swap_cost,
        "deployed_value": deployed_value,
        "in_range": in_range(price, price_lower, price_upper),
        "label": "SIMULATED_POSITION",
    }


def value_position(
    liquidity: float,
    price: float,
    price_lower: float,
    price_upper: float,
    fees_token0: float = 0.0,
    fees_token1: float = 0.0,
) -> dict[str, float | bool | str]:
    amount0, amount1 = amounts_from_liquidity(liquidity, price, price_lower, price_upper)
    principal_value = position_value_usd(amount0, amount1, price)
    fees_value = fees_token0 * price + fees_token1
    active = in_range(price, price_lower, price_upper)
    status: Literal["IN_RANGE", "BELOW_RANGE", "ABOVE_RANGE"]
    if price <= price_lower:
        status = "BELOW_RANGE"
    elif price >= price_upper:
        status = "ABOVE_RANGE"
    else:
        status = "IN_RANGE"

    return {
        "price": float(price),
        "amount0": amount0,
        "amount1": amount1,
        "principal_value": principal_value,
        "fees_token0": float(fees_token0),
        "fees_token1": float(fees_token1),
        "fees_value": fees_value,
        "total_value": principal_value + fees_value,
        "in_range": active,
        "status": status,
        "inactive": not active,
    }


# Uniswap V3 subgraph liquidity is stored in raw token units.
# ETH/USDC uses 18 and 6 decimals, so human liquidity is scaled by 10**12.
UNISWAP_V3_ETH_USDC_LIQUIDITY_SCALE = 10**12


def liquidity_share(position_liquidity: float, pool_liquidity: float) -> float:
    """Return the position's share of pool liquidity, correcting raw subgraph units."""
    if position_liquidity <= 0 or pool_liquidity <= 0:
        return 0.0
    share = position_liquidity / pool_liquidity
    if share < 1e-9 and pool_liquidity >= 1e12:
        scaled = (position_liquidity * UNISWAP_V3_ETH_USDC_LIQUIDITY_SCALE) / pool_liquidity
        if 0.0 < scaled <= 1.0:
            return scaled
    return min(1.0, share)


def estimate_fee_income(
    position_liquidity: float,
    pool_liquidity: float,
    pool_volume_usd: float,
    fee_tier: float,
    in_range_flag: bool,
    days: int = 1,
    simulated_apr: float | None = None,
    position_value: float | None = None,
    data_available: bool = False,
    pool_tvl_usd: float | None = None,
    pool_fees_usd: float | None = None,
) -> dict[str, float | str | bool]:
    """Estimate LP fee income.

    If pool-level data is available, fees = volume * fee_tier * liquidity share.
    Otherwise a labelled simulated APR model is used. Fees are never guaranteed.
    Out-of-range positions earn zero fees.
    """
    require_positive("position_liquidity", position_liquidity, allow_zero=True)
    require_range("fee_tier", fee_tier, 0.0, 0.05)
    require_positive("days", float(days), allow_zero=True)

    if not in_range_flag:
        return {
            "fees_usd": 0.0,
            "method": "OUT_OF_RANGE",
            "label": "HISTORICAL" if data_available else "SIMULATED",
            "in_range": False,
            "guaranteed": False,
        }

    if data_available and pool_volume_usd >= 0 and (pool_liquidity > 0 or (pool_tvl_usd or 0) > 0):
        if pool_liquidity > 0:
            share = liquidity_share(position_liquidity, pool_liquidity)
            method = "POOL_VOLUME_SHARE"
        else:
            share = min(1.0, safe_div(float(position_value or 0.0), float(pool_tvl_usd or 0.0)))
            method = "POOL_TVL_SHARE"
        # Prefer the pool's actual collected fees. Multiplying volume by a
        # different fee tier than the stored pool overstates income.
        if pool_fees_usd is not None and pool_fees_usd >= 0:
            fees = float(pool_fees_usd) * share
            method = "POOL_FEES_SHARE"
        else:
            fees = pool_volume_usd * fee_tier * share
        return {
            "fees_usd": fees,
            "liquidity_share": share,
            "method": method,
            "label": "ESTIMATED_FROM_POOL_DATA",
            "in_range": True,
            "guaranteed": False,
        }

    apr = 0.0 if simulated_apr is None else float(simulated_apr)
    value = 0.0 if position_value is None else float(position_value)
    fees = value * apr * (days / 365.0)
    return {
        "fees_usd": fees,
        "liquidity_share": 0.0,
        "method": "SIMULATED_APR",
        "label": "SIMULATED",
        "in_range": True,
        "guaranteed": False,
        "assumption": (
            "Uniswap historical pool data unavailable for this period. "
            "Fee income is a simulated assumption, not actual Uniswap earnings."
        ),
    }


def default_range(price: float, width_pct: float = 0.20) -> tuple[float, float]:
    require_positive("price", price)
    require_range("width_pct", width_pct, 0.001, 0.95)
    return price * (1.0 - width_pct), price * (1.0 + width_pct)
