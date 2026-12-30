"""Input validation helpers."""

from __future__ import annotations


class ValidationError(ValueError):
    """Raised when a simulation or data input is invalid."""


def require_positive(name: str, value: float, allow_zero: bool = False) -> float:
    if value is None or (value < 0) or (value == 0 and not allow_zero):
        raise ValidationError(f"{name} must be {'non-negative' if allow_zero else 'positive'}.")
    return float(value)


def require_range(name: str, value: float, lower: float, upper: float) -> float:
    if value < lower or value > upper:
        raise ValidationError(f"{name} must be between {lower} and {upper}.")
    return float(value)


def require_choice(name: str, value: str, choices: set[str] | list[str] | tuple[str, ...]) -> str:
    if value not in choices:
        raise ValidationError(f"{name} must be one of: {', '.join(sorted(choices))}.")
    return value
