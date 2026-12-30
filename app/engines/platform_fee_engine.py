"""BitHeir platform fee models.

Primary model: fee on positive eligible net profit only.
No profit-based fee is charged when eligible profit is not positive.
The comparison does not recommend a fee; it presents results for review.
"""

from __future__ import annotations

from typing import Literal

from app.utils.validators import ValidationError, require_positive, require_range

FeeModel = Literal["gross_lp_income", "net_profit", "fixed", "none"]
PRESET_FEES = (0.005, 0.01, 0.02, 0.03, 0.05)


def eligible_net_profit(
    gross_lp_income: float,
    aave_interest: float,
    gas_and_swap_costs: float,
    other_costs: float = 0.0,
) -> float:
    return float(gross_lp_income) - float(aave_interest) - float(gas_and_swap_costs) - float(other_costs)


def compute_platform_fee(
    fee_model: FeeModel,
    fee_pct: float,
    gross_lp_income: float,
    eligible_profit: float,
    fixed_fee: float = 0.0,
) -> dict[str, float | str | bool]:
    require_range("fee_pct", fee_pct, 0.0, 1.0)
    require_positive("fixed_fee", fixed_fee, allow_zero=True)

    charged = False
    unfair = False
    reason = ""

    if fee_model == "none":
        fee = 0.0
        reason = "No platform fee."
    elif fee_model == "fixed":
        fee = float(fixed_fee)
        charged = fee > 0
        if eligible_profit <= 0 and fee > 0:
            unfair = True
            reason = "Fixed fee charged while eligible profit is not positive."
        else:
            reason = "Fixed platform fee."
    elif fee_model == "gross_lp_income":
        fee = max(0.0, float(gross_lp_income) * fee_pct)
        charged = fee > 0
        if eligible_profit <= 0 and fee > 0:
            unfair = True
            reason = "Fee charged on gross LP income even though eligible net profit is not positive."
        else:
            reason = "Fee on gross LP income."
    elif fee_model == "net_profit":
        if eligible_profit > 0:
            fee = eligible_profit * fee_pct
            charged = fee > 0
            reason = "Fee on positive eligible net profit."
        else:
            fee = 0.0
            reason = "No profit-based fee because eligible net profit is not positive."
    else:
        raise ValidationError(f"Unknown fee model: {fee_model}")

    return {
        "fee_model": fee_model,
        "fee_pct": float(fee_pct),
        "platform_fee": float(fee),
        "platform_revenue": float(fee),
        "charged": charged,
        "unfair_result": unfair,
        "reason": reason,
        "eligible_net_profit": float(eligible_profit),
    }


def compare_platform_fees(
    gross_lp_income: float,
    aave_interest: float,
    gas_and_swap_costs: float,
    other_costs: float = 0.0,
    fee_pcts: tuple[float, ...] = PRESET_FEES,
    models: tuple[FeeModel, ...] = ("gross_lp_income", "net_profit", "fixed", "none"),
    fixed_fee: float = 100.0,
    user_profit_before_platform_fee: float | None = None,
) -> dict[str, object]:
    eligible = eligible_net_profit(
        gross_lp_income, aave_interest, gas_and_swap_costs, other_costs
    )
    user_before = (
        eligible if user_profit_before_platform_fee is None else float(user_profit_before_platform_fee)
    )

    rows: list[dict[str, object]] = []
    for model in models:
        pcts = (0.0,) if model == "none" else ((0.0,) if model == "fixed" else fee_pcts)
        if model == "fixed":
            pcts = (0.0,)
        for pct in pcts:
            fee_info = compute_platform_fee(model, pct if model != "fixed" else 0.0, gross_lp_income, eligible, fixed_fee)
            user_net = user_before - float(fee_info["platform_fee"])
            rows.append(
                {
                    "fee_model": model,
                    "fee_pct": 0.0 if model in ("none", "fixed") else pct,
                    "gross_lp_income": gross_lp_income,
                    "aave_interest": aave_interest,
                    "gas_and_swap_costs": gas_and_swap_costs,
                    "eligible_net_profit": eligible,
                    "platform_fee": fee_info["platform_fee"],
                    "user_net_profit": user_net,
                    "platform_revenue": fee_info["platform_revenue"],
                    "unfair_result": fee_info["unfair_result"],
                    "no_user_profit": user_net <= 0,
                    "reason": fee_info["reason"],
                }
            )

    highest_platform = max(rows, key=lambda r: float(r["platform_revenue"]))  # type: ignore[arg-type]
    highest_user = max(rows, key=lambda r: float(r["user_net_profit"]))  # type: ignore[arg-type]
    no_profit = [r for r in rows if r["no_user_profit"]]
    unfair = [r for r in rows if r["unfair_result"]]

    return {
        "eligible_net_profit": eligible,
        "rows": rows,
        "highest_platform_revenue": highest_platform,
        "highest_user_net_profit": highest_user,
        "no_profit_scenarios": no_profit,
        "unfair_scenarios": unfair,
        "recommendation": None,
        "note": (
            "No platform fee is recommended automatically. "
            "Results are presented for business review."
        ),
    }
