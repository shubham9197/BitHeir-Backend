"""Balance-sheet profit and loss for the BitHeir strategy.

Borrowed USDC is a liability, not profit.
Returned loan principal is not counted as an expense twice.
Impermanent loss is reflected in LP position value and is not deducted again.
"""

from __future__ import annotations

from app.engines.platform_fee_engine import compute_platform_fee, eligible_net_profit
from app.utils.validators import require_positive


def compute_profit_loss(
    *,
    initial_collateral_value: float,
    current_collateral_value: float,
    btc_quantity: float,
    borrowed_principal: float,
    remaining_principal: float,
    accrued_interest: float,
    lp_principal_value: float,
    fees_earned: float,
    leftover_usdc: float = 0.0,
    leftover_volatile_value: float = 0.0,
    gas_costs: float = 0.0,
    swap_costs: float = 0.0,
    entry_costs: float = 0.0,
    exit_costs: float = 0.0,
    platform_fee_model: str = "net_profit",
    platform_fee_pct: float = 0.01,
    platform_fixed_fee: float = 0.0,
    realized: bool = False,
    debt_repaid: float = 0.0,
) -> dict[str, float | str | bool | dict]:
    require_positive("btc_quantity", btc_quantity, allow_zero=True)

    other_costs = gas_costs + swap_costs + entry_costs + exit_costs
    remaining_debt = max(0.0, remaining_principal + accrued_interest - debt_repaid)
    lp_assets = lp_principal_value + leftover_usdc + leftover_volatile_value
    gross_lp_income = fees_earned

    eligible = eligible_net_profit(gross_lp_income, accrued_interest, other_costs)
    fee_info = compute_platform_fee(
        platform_fee_model,  # type: ignore[arg-type]
        platform_fee_pct,
        gross_lp_income,
        eligible,
        platform_fixed_fee,
    )
    platform_fee = float(fee_info["platform_fee"])

    # Equity = collateral + LP assets + fees + leftover cash - remaining debt - unpaid costs already spent.
    # Costs already paid reduce cash; they are included in other_costs as cash outflows.
    cash_after_costs = leftover_usdc - other_costs
    user_equity = (
        current_collateral_value
        + lp_principal_value
        + leftover_volatile_value
        + fees_earned
        + cash_after_costs
        - remaining_debt
        - platform_fee
    )
    initial_equity = initial_collateral_value
    net_pnl = user_equity - initial_equity

    realized_pnl = net_pnl if realized else 0.0
    unrealized_pnl = 0.0 if realized else net_pnl

    return {
        "gross_lp_income": gross_lp_income,
        "total_borrowing_interest": accrued_interest,
        "gas_and_swap_costs": gas_costs + swap_costs,
        "entry_costs": entry_costs,
        "exit_costs": exit_costs,
        "other_costs": other_costs,
        "eligible_net_profit": eligible,
        "platform_fee": platform_fee,
        "platform_fee_detail": fee_info,
        "borrowed_principal": borrowed_principal,
        "remaining_principal": remaining_principal,
        "accrued_interest": accrued_interest,
        "remaining_debt": remaining_debt,
        "lp_principal_value": lp_principal_value,
        "fees_earned": fees_earned,
        "remaining_btc_quantity": btc_quantity,
        "remaining_btc_collateral_value": current_collateral_value,
        "initial_collateral_value": initial_collateral_value,
        "user_equity": user_equity,
        "net_realized_profit_loss": realized_pnl,
        "unrealized_profit_loss": unrealized_pnl,
        "net_profit_loss": net_pnl,
        "realized": realized,
        "borrowed_usdc_counted_as_profit": False,
        "impermanent_loss_double_counted": False,
        "accounting_note": (
            "Borrowed USDC is a liability. LP mark-to-market already includes "
            "divergence versus holding. Platform fee is applied only according "
            "to the selected fee model."
        ),
    }
