import pytest

from app.engines.borrowing_engine import borrowing_capacity, validate_borrow
from app.engines.collateral_engine import collateral_value, current_ltv
from app.utils.validators import ValidationError


def test_collateral_value_one_btc():
    assert collateral_value(1.0, 100_000) == 100_000


def test_borrowing_capacity_15_percent():
    assert borrowing_capacity(100_000, 0.15) == 15_000


def test_current_ltv():
    assert current_ltv(15_000, 100_000) == 0.15


def test_validate_borrow_respects_market_max_ltv():
    result = validate_borrow(1.0, 100_000, 0.15, 0.73, 0.78)
    assert result["actual_loan_amount"] == 15_000
    assert result["liquidation_threshold"] == 0.78
    assert result["market_max_ltv"] == 0.73


def test_requested_ltv_cannot_exceed_market():
    with pytest.raises(ValidationError):
        validate_borrow(1.0, 100_000, 0.80, 0.73, 0.78)


def test_custom_borrow_cannot_exceed_selected_ltv():
    with pytest.raises(ValidationError):
        validate_borrow(1.0, 100_000, 0.15, 0.73, 0.78, requested_borrow=20_000)
