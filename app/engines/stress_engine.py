"""Configurable stress testing for BTC, ETH, Aave, Uniswap, and costs."""

from __future__ import annotations

from copy import deepcopy
from itertools import product
from typing import Any

from app.engines.liquidation_engine import liquidation_snapshot
from app.engines.uniswap_lp_engine import default_range, open_position, value_position

BTC_SHOCKS = (0.20, 0.50, -0.20, -0.30, -0.50, -0.70)
ETH_SHOCKS = (0.20, 0.50, -0.20, -0.50, -0.80)


def apply_stress(base: dict[str, Any], shocks: dict[str, Any]) -> dict[str, Any]:
    state = deepcopy(base)
    btc_price = float(state["btc_price"]) * (1.0 + float(shocks.get("btc_move", 0.0)))
    eth_price = float(state["eth_price"]) * (1.0 + float(shocks.get("eth_move", 0.0)))
    apy = float(state["borrow_apy"]) * (1.0 + float(shocks.get("apy_move", 0.0)))
    volume = float(state.get("pool_volume", 0.0)) * (1.0 + float(shocks.get("volume_move", 0.0)))
    liquidity = float(state.get("pool_liquidity", 0.0)) * (1.0 + float(shocks.get("liquidity_move", 0.0)))
    gas = float(state.get("gas_costs", 0.0)) * (1.0 + float(shocks.get("gas_move", 0.0)))
    swap = float(state.get("swap_costs", 0.0)) * (1.0 + float(shocks.get("swap_move", 0.0)))
    fee_pct = float(state.get("platform_fee_pct", 0.0)) * (1.0 + float(shocks.get("platform_fee_move", 0.0)))

    liq = liquidation_snapshot(
        float(state["btc_quantity"]),
        btc_price,
        float(state["total_debt"]),
        float(state["liquidation_threshold"]),
    )

    pos = None
    if state.get("lp_liquidity"):
        pos = value_position(
            float(state["lp_liquidity"]),
            eth_price,
            float(state["price_lower"]),
            float(state["price_upper"]),
            float(state.get("fees_token0", 0.0)),
            float(state.get("fees_token1", 0.0)),
        )

    return {
        "shocks": shocks,
        "btc_price": btc_price,
        "eth_price": eth_price,
        "borrow_apy": max(0.0, apy),
        "pool_volume": max(0.0, volume),
        "pool_liquidity": max(0.0, liquidity),
        "gas_costs": max(0.0, gas),
        "swap_costs": max(0.0, swap),
        "platform_fee_pct": max(0.0, fee_pct),
        "liquidation": liq,
        "lp_position": pos,
        "label": "STRESS_SIMULATION",
    }


def run_standard_stress_grid(base: dict[str, Any], combine: bool = False) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for move in BTC_SHOCKS:
        results.append(apply_stress(base, {"btc_move": move, "name": f"BTC {move:+.0%}"}))
    for move in ETH_SHOCKS:
        results.append(apply_stress(base, {"eth_move": move, "name": f"ETH {move:+.0%}"}))

    extra = [
        {"apy_move": 0.50, "name": "Aave APY +50%"},
        {"apy_move": -0.50, "name": "Aave APY -50%"},
        {"volume_move": -0.50, "name": "Uniswap volume -50%"},
        {"volume_move": 0.50, "name": "Uniswap volume +50%"},
        {"liquidity_move": 0.50, "name": "Uniswap liquidity +50%"},
        {"gas_move": 1.00, "name": "Gas costs +100%"},
        {"swap_move": 1.00, "name": "Swap costs +100%"},
        {"platform_fee_move": 1.00, "name": "Platform fee +100%"},
        {"eth_move": 0.80, "name": "ETH exits range (approx +80%)"},
    ]
    for shock in extra:
        results.append(apply_stress(base, shock))

    if combine:
        for btc_move, eth_move, apy_move in product((-0.30, -0.50), (-0.50, 0.50), (0.50,)):
            results.append(
                apply_stress(
                    base,
                    {
                        "btc_move": btc_move,
                        "eth_move": eth_move,
                        "apy_move": apy_move,
                        "name": f"COMBINED BTC {btc_move:+.0%} ETH {eth_move:+.0%} APY {apy_move:+.0%}",
                    },
                )
            )
    return results


def baseline_from_inputs(
    btc_quantity: float,
    btc_price: float,
    eth_price: float,
    total_debt: float,
    liquidation_threshold: float,
    borrow_apy: float,
    usdc_budget: float,
    range_width: float = 0.20,
) -> dict[str, Any]:
    lower, upper = default_range(eth_price, range_width)
    opened = open_position(usdc_budget, eth_price, lower, upper)
    return {
        "btc_quantity": btc_quantity,
        "btc_price": btc_price,
        "eth_price": eth_price,
        "total_debt": total_debt,
        "liquidation_threshold": liquidation_threshold,
        "borrow_apy": borrow_apy,
        "lp_liquidity": opened["liquidity"],
        "price_lower": lower,
        "price_upper": upper,
        "pool_volume": 0.0,
        "pool_liquidity": 0.0,
        "gas_costs": 90.0,
        "swap_costs": opened["swap_cost"],
        "platform_fee_pct": 0.01,
    }
