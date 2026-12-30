"""BTC / WBTC collateral valuation."""

from __future__ import annotations

from app.utils.calculations import pct_change, safe_div
from app.utils.validators import require_positive


def collateral_value(btc_quantity: float, btc_price: float) -> float:
    require_positive("btc_quantity", btc_quantity, allow_zero=True)
    require_positive("btc_price", btc_price)
    return float(btc_quantity) * float(btc_price)


def current_ltv(loan_amount: float, collateral_usd: float) -> float:
    require_positive("loan_amount", loan_amount, allow_zero=True)
    if collateral_usd <= 0:
        return float("inf") if loan_amount > 0 else 0.0
    return safe_div(loan_amount, collateral_usd)


def collateral_snapshot(
    btc_quantity: float,
    initial_btc_price: float,
    current_btc_price: float,
    loan_amount: float,
) -> dict[str, float]:
    initial_value = collateral_value(btc_quantity, initial_btc_price)
    current_value = collateral_value(btc_quantity, current_btc_price)
    return {
        "btc_quantity": float(btc_quantity),
        "initial_btc_price": float(initial_btc_price),
        "current_btc_price": float(current_btc_price),
        "initial_collateral_value": initial_value,
        "current_collateral_value": current_value,
        "collateral_value_change": current_value - initial_value,
        "collateral_value_change_pct": pct_change(initial_value, current_value),
        "loan_amount": float(loan_amount),
        "current_ltv": current_ltv(loan_amount, current_value),
    }
