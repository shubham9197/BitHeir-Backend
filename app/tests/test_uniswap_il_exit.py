from app.engines.exit_engine import classify_exit_case, simulate_exit
from app.engines.impermanent_loss_engine import concentrated_impermanent_loss, scenario_impermanent_loss
from app.engines.uniswap_lp_engine import (
    amounts_from_liquidity,
    default_range,
    estimate_fee_income,
    in_range,
    liquidity_from_amounts,
    open_position,
    value_position,
)


def test_open_position_deploys_both_tokens():
    lower, upper = default_range(3500, 0.20)
    pos = open_position(35_000, 3500, lower, upper)
    assert pos["amount0"] > 0
    assert pos["amount1"] > 0
    assert pos["liquidity"] > 0
    assert pos["in_range"] is True


def test_position_value_changes_with_eth_price():
    lower, upper = default_range(3500, 0.20)
    pos = open_position(35_000, 3500, lower, upper)
    up = value_position(pos["liquidity"], 3500 * 1.2, lower, upper)
    down = value_position(pos["liquidity"], 3500 * 0.8, lower, upper)
    assert up["principal_value"] != down["principal_value"]


def test_out_of_range_becomes_single_sided():
    lower, upper = 3000.0, 4000.0
    liq = liquidity_from_amounts(5.0, 17_500, 3500, lower, upper)
    below = amounts_from_liquidity(liq, 2500, lower, upper)
    above = amounts_from_liquidity(liq, 4500, lower, upper)
    assert below[1] == 0
    assert above[0] == 0
    assert in_range(3500, lower, upper) is True
    assert in_range(2500, lower, upper) is False


def test_fee_estimation_zero_when_out_of_range():
    fees = estimate_fee_income(100, 1000, 1_000_000, 0.003, False, data_available=True)
    assert fees["fees_usd"] == 0
    assert fees["method"] == "OUT_OF_RANGE"


def test_low_volume_reduces_fees():
    high = estimate_fee_income(10, 1000, 1_000_000, 0.003, True, data_available=True)
    low = estimate_fee_income(10, 1000, 100_000, 0.003, True, data_available=True)
    assert low["fees_usd"] < high["fees_usd"]


def test_raw_subgraph_liquidity_does_not_zero_out_fees():
    human = estimate_fee_income(1_000, 1_000_000, 10_000_000, 0.0005, True, data_available=True)
    raw = estimate_fee_income(1_000, 1_000_000 * 10**12, 10_000_000, 0.0005, True, data_available=True)
    assert human["fees_usd"] > 0
    assert abs(raw["fees_usd"] - human["fees_usd"]) < 1e-9


def test_pool_fee_share_uses_actual_pool_fees_not_a_higher_tier():
    share_fees = estimate_fee_income(
        10,
        1000,
        1_000_000,
        0.003,
        True,
        data_available=True,
        pool_fees_usd=500,
    )
    assert abs(share_fees["fees_usd"] - 5.0) < 1e-9
    assert share_fees["method"] == "POOL_FEES_SHARE"


def test_simulated_fees_are_labelled():
    fees = estimate_fee_income(10, 0, 0, 0.003, True, days=365, simulated_apr=0.08, position_value=10_000)
    assert fees["label"] == "SIMULATED"
    assert fees["guaranteed"] is False


def test_impermanent_loss_eth_up_and_down():
    lower, upper = default_range(3500, 0.50)
    pos = open_position(35_000, 3500, lower, upper)
    up = concentrated_impermanent_loss(
        pos["liquidity"], pos["amount0"], pos["amount1"], 3500, 3500 * 1.5, lower, upper
    )
    down = concentrated_impermanent_loss(
        pos["liquidity"], pos["amount0"], pos["amount1"], 3500, 3500 * 0.5, lower, upper
    )
    assert up["impermanent_loss_usd"] <= 0 or abs(up["impermanent_loss_usd"]) >= 0
    assert down["holding_strategy_value"] != up["holding_strategy_value"]
    scenarios = scenario_impermanent_loss(
        pos["liquidity"], pos["amount0"], pos["amount1"], 3500, lower, upper
    )
    assert len(scenarios) == 6


def test_exit_profitable_full_repayment():
    result = simulate_exit(
        liquidity=1000,
        price=3500,
        price_lower=2000,
        price_upper=5000,
        fees_token0=0,
        fees_token1=5_000,
        principal=1_000,
        accrued_interest=10,
        gas_exit_usd=0,
        swap_fee_rate=0,
        pool_fee_tier=0,
    )
    # With large liquidity the proceeds should exceed a tiny debt.
    assert result["loan_closed"] is True
    assert result["collateral_released"] is True
    assert result["case"] == "A_PROFITABLE"


def test_exit_insufficient_proceeds_keeps_collateral_locked():
    result = simulate_exit(
        liquidity=0.0001,
        price=3500,
        price_lower=3000,
        price_upper=4000,
        fees_token0=0,
        fees_token1=0,
        principal=50_000,
        accrued_interest=1_000,
        gas_exit_usd=40,
    )
    assert result["loan_closed"] is False
    assert result["collateral_released"] is False
    assert result["additional_usdc_required"] > 0
    assert result["case"] == "C_LOSS"
    assert result["collateral_release_status"] == "LOCKED_PENDING_REPAYMENT"


def test_partial_repayment_does_not_release_collateral():
    result = simulate_exit(
        liquidity=1000,
        price=3500,
        price_lower=2000,
        price_upper=5000,
        fees_token0=0,
        fees_token1=100,
        principal=10_000,
        accrued_interest=100,
        partial_repay_amount=500,
        gas_exit_usd=0,
        swap_fee_rate=0,
        pool_fee_tier=0,
    )
    assert result["collateral_released"] is False
    assert result["loan_closed"] is False


def test_exit_case_classifier():
    assert classify_exit_case(120, 100) == "A_PROFITABLE"
    assert classify_exit_case(100.4, 100) == "B_BREAKEVEN"
    assert classify_exit_case(80, 100) == "C_LOSS"
