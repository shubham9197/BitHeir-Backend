"""Aave borrowing interest accrual.

Aave variable rates are not fixed. Historical APY is used when available.
Otherwise a clearly labelled assumed or simulated rate is applied.
"""

from __future__ import annotations

from typing import Iterable, Literal

from app.utils.validators import ValidationError, require_positive, require_range

InterestMethod = Literal["simple", "daily_compound", "aave_apr"]


def daily_rate_from_apy(apy: float, method: InterestMethod = "daily_compound") -> float:
    require_range("apy", apy, 0.0, 5.0)
    if method == "simple":
        return apy / 365.0
    if method in ("daily_compound", "aave_apr"):
        return (1.0 + apy) ** (1.0 / 365.0) - 1.0
    raise ValidationError(f"Unknown interest method: {method}")


def accrue_interest(
    principal: float,
    apy: float,
    days: int,
    method: InterestMethod = "daily_compound",
    accrued_interest: float = 0.0,
) -> dict[str, float | str]:
    require_positive("principal", principal, allow_zero=True)
    require_positive("days", float(days), allow_zero=True)
    require_positive("accrued_interest", accrued_interest, allow_zero=True)

    outstanding = principal + accrued_interest
    if days == 0 or outstanding == 0:
        interest = 0.0
    elif method == "simple":
        interest = principal * apy * (days / 365.0)
    else:
        rate = daily_rate_from_apy(apy, method)
        interest = outstanding * ((1.0 + rate) ** days - 1.0)

    total_interest = accrued_interest + interest
    return {
        "principal": float(principal),
        "apy": float(apy),
        "days": float(days),
        "method": method,
        "period_interest": float(interest),
        "accrued_interest": float(total_interest),
        "outstanding_principal": float(principal),
        "total_outstanding_debt": float(principal + total_interest),
        "rate_label": "ASSUMED" if method else "ASSUMED",
    }


def accrue_interest_series(
    principal: float,
    daily_apys: Iterable[float],
    method: InterestMethod = "daily_compound",
) -> dict[str, float | list[float] | str]:
    require_positive("principal", principal, allow_zero=True)
    debt = float(principal)
    accrued = 0.0
    path: list[float] = []
    days = 0
    for apy in daily_apys:
        days += 1
        if method == "simple":
            increment = principal * float(apy) / 365.0
            debt = principal + accrued + increment
        else:
            rate = daily_rate_from_apy(float(apy), method)
            increment = debt * rate
            debt = debt + increment
        accrued += increment
        path.append(debt)

    return {
        "principal": float(principal),
        "days": float(days),
        "method": method,
        "accrued_interest": float(accrued),
        "outstanding_principal": float(principal),
        "total_outstanding_debt": float(principal + accrued),
        "debt_path": path,
    }


def outstanding_debt(principal: float, accrued_interest: float, repaid: float = 0.0) -> dict[str, float]:
    require_positive("principal", principal, allow_zero=True)
    require_positive("accrued_interest", accrued_interest, allow_zero=True)
    require_positive("repaid", repaid, allow_zero=True)
    total = principal + accrued_interest
    remaining = max(0.0, total - repaid)
    interest_paid = min(repaid, accrued_interest)
    principal_paid = max(0.0, repaid - interest_paid)
    remaining_interest = max(0.0, accrued_interest - interest_paid)
    remaining_principal = max(0.0, principal - principal_paid)
    return {
        "original_principal": float(principal),
        "accrued_interest": float(accrued_interest),
        "total_debt_before_repay": float(total),
        "repaid": float(repaid),
        "interest_paid": float(interest_paid),
        "principal_paid": float(principal_paid),
        "remaining_interest": float(remaining_interest),
        "remaining_principal": float(remaining_principal),
        "remaining_debt": float(remaining),
        "fully_cleared": remaining <= 1e-9,
    }


DURATION_PRESETS = {
    "3m": 91,
    "6m": 182,
    "1y": 365,
    "2y": 730,
    "5y": 1825,
}
