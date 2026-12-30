from app.engines.aave_interest_engine import accrue_interest, accrue_interest_series, outstanding_debt
from app.engines.liquidation_engine import (
    additional_collateral_required,
    apply_liquidation,
    health_factor,
    liquidation_price,
    liquidation_snapshot,
    repayment_required_for_hf,
    risk_level,
    stress_btc_moves,
)


def test_simple_interest_one_year():
    result = accrue_interest(15_000, 0.05, 365, method="simple")
    assert abs(result["period_interest"] - 750) < 1e-9
    assert abs(result["total_outstanding_debt"] - 15_750) < 1e-9


def test_daily_compound_exceeds_simple_for_same_apy():
    simple = accrue_interest(10_000, 0.10, 365, method="simple")
    compound = accrue_interest(10_000, 0.10, 365, method="daily_compound")
    assert compound["period_interest"] > simple["period_interest"]


def test_variable_apy_series_is_deterministic():
    a = accrue_interest_series(10_000, [0.04, 0.05, 0.06])
    b = accrue_interest_series(10_000, [0.04, 0.05, 0.06])
    assert a["total_outstanding_debt"] == b["total_outstanding_debt"]
    assert a["days"] == 3


def test_health_factor_formula():
    hf = health_factor(100_000, 0.78, 15_000)
    assert abs(hf - (100_000 * 0.78) / 15_000) < 1e-12


def test_risk_bands():
    assert risk_level(2.5) == "Safe"
    assert risk_level(1.7) == "Warning"
    assert risk_level(1.2) == "High Risk"
    assert risk_level(1.0) == "Liquidation Zone"


def test_liquidation_price_sets_hf_to_one():
    price = liquidation_price(1.0, 0.78, 15_000)
    hf = health_factor(price * 1.0, 0.78, 15_000)
    assert abs(hf - 1.0) < 1e-12


def test_btc_crash_increases_risk():
    snaps = stress_btc_moves(1.0, 100_000, 15_000, 0.78)
    hf_10 = snaps[0]["health_factor"]
    hf_70 = snaps[-1]["health_factor"]
    assert hf_70 < hf_10
    assert snaps[-1]["btc_move_pct"] == -0.70


def test_restore_actions():
    add = additional_collateral_required(50_000, 0.78, 30_000, target_hf=2.0, btc_price=50_000)
    repay = repayment_required_for_hf(50_000, 0.78, 30_000, target_hf=2.0)
    assert add["additional_collateral_usd"] > 0
    assert repay > 0


def test_partial_and_full_repayment():
    partial = outstanding_debt(10_000, 500, repaid=200)
    assert partial["fully_cleared"] is False
    assert partial["remaining_debt"] == 10_300
    full = outstanding_debt(10_000, 500, repaid=10_500)
    assert full["fully_cleared"] is True
    assert full["remaining_debt"] == 0


def test_high_apy_raises_debt_and_lowers_hf():
    low = accrue_interest(20_000, 0.03, 365)
    high = accrue_interest(20_000, 0.25, 365)
    hf_low = health_factor(100_000, 0.78, low["total_outstanding_debt"])
    hf_high = health_factor(100_000, 0.78, high["total_outstanding_debt"])
    assert high["total_outstanding_debt"] > low["total_outstanding_debt"]
    assert hf_high < hf_low


def test_snapshot_alert_on_crash():
    snap = liquidation_snapshot(1.0, 15_000, 15_000, 0.78)
    assert snap["liquidatable"] is True
    assert snap["alert"] is True


def test_liquidation_seizes_btc_and_reduces_debt():
    result = apply_liquidation(1.0, 15_000, 15_000, 0.0, 0.78, 0.05)
    assert result["liquidated"] is True
    assert result["btc_quantity"] < 1.0
    assert result["debt"] < 15_000
