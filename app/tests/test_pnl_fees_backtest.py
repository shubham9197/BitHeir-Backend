from datetime import date, timedelta

import pandas as pd

from app.engines.backtesting_engine import BacktestConfig, MarketFrame, run_backtest, run_strategy_comparison
from app.engines.platform_fee_engine import compare_platform_fees, compute_platform_fee, eligible_net_profit
from app.engines.profit_loss_engine import compute_profit_loss


def test_borrowed_usdc_is_not_profit():
    pnl = compute_profit_loss(
        initial_collateral_value=100_000,
        current_collateral_value=100_000,
        btc_quantity=1,
        borrowed_principal=15_000,
        remaining_principal=15_000,
        accrued_interest=0,
        lp_principal_value=15_000,
        fees_earned=0,
        realized=False,
        platform_fee_model="none",
        platform_fee_pct=0,
    )
    assert pnl["borrowed_usdc_counted_as_profit"] is False
    assert abs(pnl["net_profit_loss"]) < 1.0


def test_impermanent_loss_not_double_counted():
    pnl = compute_profit_loss(
        initial_collateral_value=100_000,
        current_collateral_value=100_000,
        btc_quantity=1,
        borrowed_principal=15_000,
        remaining_principal=15_000,
        accrued_interest=100,
        lp_principal_value=14_000,
        fees_earned=200,
        platform_fee_model="none",
        platform_fee_pct=0,
    )
    assert pnl["impermanent_loss_double_counted"] is False
    # LP value already reflects the 1,000 decline versus the 15,000 borrow deployment.
    assert pnl["lp_principal_value"] == 14_000


def test_platform_fee_not_charged_without_profit():
    eligible = eligible_net_profit(100, 200, 50)
    fee = compute_platform_fee("net_profit", 0.02, 100, eligible)
    assert eligible < 0
    assert fee["platform_fee"] == 0


def test_platform_fee_on_positive_profit():
    fee = compute_platform_fee("net_profit", 0.10, 1000, 500)
    assert fee["platform_fee"] == 50


def test_gross_fee_can_be_unfair_when_no_profit():
    comparison = compare_platform_fees(1000, 900, 200)
    unfair = comparison["unfair_scenarios"]
    assert any(row["fee_model"] == "gross_lp_income" for row in unfair)
    assert comparison["recommendation"] is None


def _synthetic_market(days: int = 40, btc_path: str = "up") -> MarketFrame:
    start = date(2024, 1, 1)
    rows = []
    btc = 40_000.0
    eth = 2_200.0
    for i in range(days):
        if btc_path == "up":
            btc *= 1.004
            eth *= 1.003
        elif btc_path == "crash":
            btc *= 0.97 if i > 10 else 1.001
            eth *= 0.98 if i > 10 else 1.001
        else:
            btc *= 1.0002
            eth *= 0.999
        rows.append(
            {
                "bar_date": start + timedelta(days=i),
                "btc_close": btc,
                "eth_close": eth,
                "btc_open": btc,
                "eth_open": eth,
                "source": "test",
                "label": "SAMPLE",
            }
        )
    return MarketFrame(bars=pd.DataFrame(rows), price_source="test", price_label="SAMPLE")


def test_hold_backtest_profitable_market():
    frame = _synthetic_market(btc_path="up")
    result = run_backtest(frame, BacktestConfig(strategy="HOLD", duration_days=30))
    assert result["end_equity"] > result["start_equity"]
    assert result["strategy"] == "HOLD"


def test_single_strategy_loss_making_crash():
    frame = _synthetic_market(days=50, btc_path="crash")
    result = run_backtest(
        frame,
        BacktestConfig(strategy="SINGLE", duration_days=40, ltv=0.35, simulated_lp_apr=0.01, fixed_borrow_apy=0.20),
    )
    assert result["strategy"] == "SINGLE"
    assert "warnings" in result
    assert result["exit"]["collateral_release_status"] in {"RELEASED", "LOCKED_PENDING_REPAYMENT"}


def test_strategy_comparison_includes_hold_benchmark():
    frame = _synthetic_market(days=35, btc_path="sideways")
    comparison = run_strategy_comparison(frame, BacktestConfig(duration_days=30, ltv=0.15))
    names = {row["strategy"] for row in comparison["comparison"]}
    assert names == {"HOLD", "SINGLE", "REINVEST", "LOOP"}
    assert comparison["benchmark"] == "HOLD"


def test_backtest_is_deterministic():
    frame = _synthetic_market(days=25)
    cfg = BacktestConfig(strategy="SINGLE", duration_days=20, ltv=0.15)
    a = run_backtest(frame, cfg)
    b = run_backtest(frame, cfg)
    assert a["end_equity"] == b["end_equity"]
    assert a["fees_earned"] == b["fees_earned"]


def test_backtest_uses_exact_start_and_end_dates():
    frame = _synthetic_market(days=40)
    start = date(2024, 1, 10)
    end = date(2024, 1, 20)
    result = run_backtest(
        frame,
        BacktestConfig(strategy="HOLD", duration_days=365, start_date=start, end_date=end),
    )
    assert result["window"]["start"] == "2024-01-10"
    assert result["window"]["end"] == "2024-01-20"
    assert result["window"]["days"] == 10


def test_loop_buys_btc_with_income():
    frame = _synthetic_market(days=40, btc_path="up")
    result = run_backtest(
        frame,
        BacktestConfig(strategy="LOOP", duration_days=30, ltv=0.15, simulated_lp_apr=0.20, loop_max_iterations=4),
    )
    assert result["final_btc_quantity"] > 1.0
    assert result["btc_bought"] > 0


def test_crash_liquidation_reduces_btc():
    frame = _synthetic_market(days=50, btc_path="crash")
    result = run_backtest(
        frame,
        BacktestConfig(strategy="SINGLE", duration_days=40, ltv=0.70, simulated_lp_apr=0.01, fixed_borrow_apy=0.20),
    )
    assert result["liquidation_events"] >= 1
    assert result["final_btc_quantity"] < 1.0
    assert result["btc_liquidated"] > 0


def test_backtest_single_date_uses_previous_day():
    frame = _synthetic_market(days=40)
    chosen = date(2024, 1, 15)
    result = run_backtest(
        frame,
        BacktestConfig(strategy="HOLD", duration_days=1, start_date=chosen, end_date=chosen),
    )
    assert result["window"]["start"] == "2024-01-14"
    assert result["window"]["end"] == "2024-01-15"
    assert result["window"]["days"] == 1
