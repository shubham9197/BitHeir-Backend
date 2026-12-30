"""Shared numeric helpers used by the financial engines."""

from __future__ import annotations

import math
from typing import Iterable


def safe_div(numerator: float, denominator: float, default: float = 0.0) -> float:
    if denominator == 0 or math.isnan(denominator) or math.isinf(denominator):
        return default
    return numerator / denominator


def clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def pct_change(previous: float, current: float) -> float:
    return safe_div(current - previous, previous, 0.0)


def annualize_return(total_return: float, days: int) -> float:
    if days <= 0:
        return 0.0
    if total_return <= -1:
        return -1.0
    return (1.0 + total_return) ** (365.0 / days) - 1.0


def max_drawdown(equity_curve: Iterable[float]) -> float:
    peak = None
    max_dd = 0.0
    for value in equity_curve:
        if peak is None or value > peak:
            peak = value
        if peak and peak > 0:
            dd = (peak - value) / peak
            if dd > max_dd:
                max_dd = dd
    return max_dd


def sharpe_ratio(daily_returns: list[float], risk_free_daily: float = 0.0) -> float | None:
    if len(daily_returns) < 2:
        return None
    excess = [r - risk_free_daily for r in daily_returns]
    mean = sum(excess) / len(excess)
    variance = sum((r - mean) ** 2 for r in excess) / (len(excess) - 1)
    std = math.sqrt(variance)
    if std == 0:
        return None
    return (mean / std) * math.sqrt(365.0)
