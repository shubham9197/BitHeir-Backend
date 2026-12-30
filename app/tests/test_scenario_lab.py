from datetime import date, timedelta

import pandas as pd

from app.engines.backtesting_engine import MarketFrame
from app.engines.scenario_testing_engine import (
    classify_outcome,
    find_market_windows,
    run_scenario_lab,
)


def _lab_market(days: int = 220) -> MarketFrame:
    start = date(2022, 1, 1)
    rows = []
    btc = 40_000.0
    eth = 2_800.0
    for i in range(days):
        if i < 50:
            btc *= 1.006
            eth *= 1.005
        elif i < 90:
            btc *= 0.992
            eth *= 0.990
        elif i < 120:
            btc *= 0.97
            eth *= 0.96
        elif i < 160:
            btc *= 1.008
            eth *= 1.006
        else:
            btc *= 1.0003
            eth *= 0.9998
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


def test_windows_use_actual_dates_from_history():
    frame = _lab_market()
    df = frame.bars.copy()
    df["bar_date"] = pd.to_datetime(df["bar_date"]).dt.date
    windows = find_market_windows(df, window_days=40)
    assert "strong_bull" in windows
    assert "bear" in windows
    assert windows["strong_bull"]["start"] >= date(2022, 1, 1)
    assert windows["bear"]["btc_return"] <= windows["strong_bull"]["btc_return"]


def test_bull_regime_is_not_labelled_profitable_in_advance():
    outcome = classify_outcome(net_pnl=-1200.0, start_equity=40_000.0, min_hf=2.4, liquidation_events=0)
    assert outcome == "loss"
    lab = run_scenario_lab(_lab_market(), btc_quantity=1.0, window_days=40, strategy="SINGLE")
    bull = next(row for row in lab["scenarios"] if row["scenario_name"] == "Strong bull market")
    assert bull["regime"] == "strong_bull"
    assert bull["outcome"] == classify_outcome(
        bull["net_profit_loss"],
        bull["initial_collateral_usd"],
        bull["min_health_factor"],
        bull["liquidation_events"],
    )


def test_ranking_uses_calculated_net_profit_and_hold_benchmark():
    lab = run_scenario_lab(_lab_market(), btc_quantity=1.0, window_days=40, strategy="SINGLE")
    ranking = lab["ranking"]
    top = ranking["top_10_profitable"]
    if len(top) >= 2:
        assert top[0]["net_profit_loss"] >= top[1]["net_profit_loss"]
    highest = ranking["highest_net_profit"]
    comparable = [row for row in lab["scenarios"] if row["comparable_period"]]
    assert highest["net_profit_loss"] == max(row["net_profit_loss"] for row in comparable)
    for row in lab["scenarios"]:
        assert "vs_hold" in row
        assert row["price_label"] == "SAMPLE"
        assert row["aave_rate_label"] == "ASSUMED"
        assert "SIMULATED" in str(row["lp_income_label"]) or row["lp_income_label"]
        assert row["realized_profit_loss"] + row["unrealized_profit_loss"] == row["net_profit_loss"] or abs(
            row["realized_profit_loss"] + row["unrealized_profit_loss"] - row["net_profit_loss"]
        ) < 1e-6
        assert row["assumptions"]


def test_ltv_sweep_stays_within_aave_limit():
    lab = run_scenario_lab(_lab_market(), window_days=40)
    ltvs = [row["ltv"] for row in lab["scenarios"] if row["family"] == "aave_ltv"]
    assert ltvs == [0.10, 0.15, 0.20, 0.25, 0.30, 0.35]
    assert max(ltvs) <= 0.73


def test_lab_answers_profit_loss_and_liquidation_question():
    lab = run_scenario_lab(_lab_market(), window_days=40)
    assert "highest user profit" in lab["question"].lower()
    assert lab["answer"]["highest_user_profit"]
    assert lab["answer"]["lowest_user_profit"]
    assert lab["data_source"]["price_source"] == "test"
    assert lab["scenario_count"] >= 20
