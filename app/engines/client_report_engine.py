"""Client report: HOLD vs borrow-once vs LOOP across markets and loan levels."""

from __future__ import annotations

from datetime import date
from typing import Any

from app.engines.backtesting_engine import BacktestConfig, MarketFrame, run_backtest

REPORT_MARKETS = (
    {
        "id": "good",
        "label": "Good market",
        "plain": "BTC rose strongly",
        "start": date(2023, 1, 1),
        "end": date(2023, 12, 31),
    },
    {
        "id": "bad",
        "label": "Bad market",
        "plain": "BTC fell sharply",
        "start": date(2022, 1, 1),
        "end": date(2022, 12, 31),
    },
    {
        "id": "flat",
        "label": "Flat market",
        "plain": "BTC finished close to where it started",
        "start": date(2025, 1, 1),
        "end": date(2025, 12, 31),
    },
)
REPORT_LTVS = (0.30, 0.35, 0.40)
REPORT_STRATEGIES = ("HOLD", "SINGLE", "LOOP")


def _costs(result: dict[str, Any]) -> float:
    pnl = result.get("pnl") or {}
    return float(result.get("accrued_interest") or 0.0) + float(pnl.get("gas_and_swap_costs") or 0.0) + float(
        pnl.get("platform_fee") or 0.0
    )


def _row(market: dict[str, Any], ltv: float, result: dict[str, Any], hold_btc: float) -> dict[str, Any]:
    final_btc = float(result.get("final_btc_after_loan") or result.get("final_btc_quantity") or 0.0)
    start_btc = float((result.get("config") or {}).get("btc_quantity") or 1.0)
    if result.get("strategy") == "HOLD":
        start_btc = float(result.get("final_btc_quantity") or start_btc)
        final_btc = float(result.get("final_btc_quantity") or start_btc)
    return {
        "market": market["id"],
        "market_label": market["label"],
        "window_start": (result.get("window") or {}).get("start"),
        "window_end": (result.get("window") or {}).get("end"),
        "ltv": None if result.get("strategy") == "HOLD" else ltv,
        "strategy": result.get("strategy"),
        "starting_btc": start_btc,
        "income_earned": float(result.get("fees_earned") or 0.0),
        "interest_paid": float(result.get("accrued_interest") or 0.0),
        "costs_paid": _costs(result),
        "final_btc": final_btc,
        "btc_liquidated": float(result.get("btc_liquidated") or 0.0),
        "liquidation_events": int(result.get("liquidation_events") or 0),
        "loan_cleared": True if result.get("strategy") == "HOLD" else bool(result.get("loan_cleared")),
        "more_btc_than_hold": final_btc > hold_btc + 1e-9,
        "btc_vs_hold": final_btc - hold_btc,
        "net_profit_loss": float(result.get("net_profit_loss") or 0.0),
    }


def run_client_report(frame: MarketFrame, btc_quantity: float = 1.0) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    answers: list[dict[str, Any]] = []
    for market in REPORT_MARKETS:
        hold = run_backtest(
            frame,
            BacktestConfig(
                btc_quantity=btc_quantity,
                strategy="HOLD",
                start_date=market["start"],
                end_date=market["end"],
                duration_days=400,
                use_historical_apy=True,
            ),
        )
        hold_btc = float(hold.get("final_btc_quantity") or btc_quantity)
        rows.append(_row(market, 0.0, hold, hold_btc))
        for ltv in REPORT_LTVS:
            for strategy in ("SINGLE", "LOOP"):
                result = run_backtest(
                    frame,
                    BacktestConfig(
                        btc_quantity=btc_quantity,
                        strategy=strategy,  # type: ignore[arg-type]
                        ltv=ltv,
                        start_date=market["start"],
                        end_date=market["end"],
                        duration_days=400,
                        use_historical_apy=True,
                        loop_max_ltv=max(0.50, ltv),
                        fee_tier=0.003,
                        pool_pair="ETH/USDC",
                    ),
                )
                row = _row(market, ltv, result, hold_btc)
                rows.append(row)
                answers.append(
                    {
                        "market": market["label"],
                        "ltv": ltv,
                        "strategy": strategy,
                        "more_btc_than_hold": row["more_btc_than_hold"],
                        "final_btc": row["final_btc"],
                        "hold_btc": hold_btc,
                        "plain": (
                            f"{strategy} at {int(ltv * 100)}% in the {market['label'].lower()} "
                            + (
                                "ended with more BTC than holding."
                                if row["more_btc_than_hold"]
                                else "did not end with more BTC than holding."
                            )
                        ),
                    }
                )
    beat_hold = [row for row in answers if row["more_btc_than_hold"]]
    return {
        "title": "BitHeir client report",
        "btc_quantity": btc_quantity,
        "markets": [
            {
                "id": m["id"],
                "label": m["label"],
                "plain": m["plain"],
                "start": str(m["start"]),
                "end": str(m["end"]),
            }
            for m in REPORT_MARKETS
        ],
        "ltvs": list(REPORT_LTVS),
        "strategies": list(REPORT_STRATEGIES),
        "rows": rows,
        "answers": answers,
        "summary": (
            f"{len(beat_hold)} of {len(answers)} borrow cases ended with more BTC than holding."
            if answers
            else "No comparison rows were produced."
        ),
        "notes": [
            "HOLD means keeping the starting BTC and doing nothing else.",
            "SINGLE means borrowing once and putting that loan into Uniswap.",
            "LOOP means LP income buys more BTC, then the extra BTC is used to borrow again.",
            "Final BTC is the BTC left after the loan is cleared. Leftover cash is converted back to BTC.",
            "A liquidation reduces the user's BTC. The loan is not treated as if the full BTC stayed untouched.",
        ],
    }
