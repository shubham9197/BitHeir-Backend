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


def _price_move(result: dict[str, Any]) -> dict[str, float | None]:
    curve = result.get("curve") or []
    if not curve:
        return {"btc_start": None, "btc_end": None, "btc_return": None, "eth_start": None, "eth_end": None, "eth_return": None}
    first = curve[0]
    last = curve[-1]
    btc_start = float(first.get("btc_price") or 0.0)
    btc_end = float(last.get("btc_price") or 0.0)
    eth_start = float(first.get("eth_price") or 0.0)
    eth_end = float(last.get("eth_price") or 0.0)
    return {
        "btc_start": btc_start,
        "btc_end": btc_end,
        "btc_return": (btc_end / btc_start - 1.0) if btc_start else None,
        "eth_start": eth_start,
        "eth_end": eth_end,
        "eth_return": (eth_end / eth_start - 1.0) if eth_start else None,
    }


def _row(market: dict[str, Any], ltv: float, result: dict[str, Any], hold_btc: float) -> dict[str, Any]:
    final_btc = float(result.get("final_btc_after_loan") or result.get("final_btc_quantity") or 0.0)
    start_btc = float((result.get("config") or {}).get("btc_quantity") or 1.0)
    if result.get("strategy") == "HOLD":
        start_btc = float(result.get("final_btc_quantity") or start_btc)
        final_btc = float(result.get("final_btc_quantity") or start_btc)
    exit_info = result.get("exit") or {}
    return {
        "market": market["id"],
        "market_label": market["label"],
        "window_start": (result.get("window") or {}).get("start"),
        "window_end": (result.get("window") or {}).get("end"),
        "ltv": None if result.get("strategy") == "HOLD" else ltv,
        "strategy": result.get("strategy"),
        "strategy_label": {
            "HOLD": "Only holding BTC",
            "SINGLE": "Borrow once",
            "LOOP": "Loop",
        }.get(str(result.get("strategy")), str(result.get("strategy"))),
        "starting_btc": start_btc,
        "income_earned": float(result.get("fees_earned") or 0.0),
        "interest_paid": float(result.get("accrued_interest") or 0.0),
        "costs_paid": _costs(result),
        "final_btc": final_btc,
        "btc_liquidated": float(result.get("btc_liquidated") or 0.0),
        "liquidation_events": int(result.get("liquidation_events") or 0),
        "loan_cleared": True if result.get("strategy") == "HOLD" else bool(result.get("loan_cleared")),
        "remaining_debt": 0.0 if result.get("strategy") == "HOLD" else float(exit_info.get("remaining_debt") or 0.0),
        "more_btc_than_hold": final_btc > hold_btc + 1e-9,
        "btc_vs_hold": final_btc - hold_btc,
        "net_profit_loss": float(result.get("net_profit_loss") or 0.0),
    }


def run_client_report(frame: MarketFrame, btc_quantity: float = 1.0) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    answers: list[dict[str, Any]] = []
    cases: list[dict[str, Any]] = []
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
        hold_row = _row(market, 0.0, hold, hold_btc)
        rows.append(hold_row)
        loans: list[dict[str, Any]] = []
        market_answers: list[dict[str, Any]] = []
        for ltv in REPORT_LTVS:
            loan_case: dict[str, Any] = {"ltv": ltv, "single": None, "loop": None}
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
                loan_case["single" if strategy == "SINGLE" else "loop"] = row
                answer = {
                    "market": market["label"],
                    "ltv": ltv,
                    "strategy": strategy,
                    "more_btc_than_hold": row["more_btc_than_hold"],
                    "final_btc": row["final_btc"],
                    "hold_btc": hold_btc,
                    "loan_cleared": row["loan_cleared"],
                    "plain": (
                        f"{row['strategy_label']} at {int(ltv * 100)}% in the {market['label'].lower()} "
                        + (
                            "ended with more BTC than holding."
                            if row["more_btc_than_hold"]
                            else "did not end with more BTC than holding."
                        )
                    ),
                }
                answers.append(answer)
                market_answers.append(answer)
            loans.append(loan_case)
        beat = sum(1 for item in market_answers if item["more_btc_than_hold"])
        prices = _price_move(hold)
        cases.append(
            {
                "id": market["id"],
                "label": market["label"],
                "plain": market["plain"],
                "start": str(market["start"]),
                "end": str(market["end"]),
                **prices,
                "hold": hold_row,
                "loans": loans,
                "beat_hold_count": beat,
                "borrow_case_count": len(market_answers),
                "answer": (
                    f"In the {market['label'].lower()}, {beat} of {len(market_answers)} borrow cases "
                    "ended with more BTC than holding."
                ),
            }
        )
    beat_hold = [row for row in answers if row["more_btc_than_hold"]]
    return {
        "title": "BitHeir client report",
        "question": "If the user starts with BTC, does borrowing and using Uniswap leave more BTC than simply holding?",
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
        "cases": cases,
        "rows": rows,
        "answers": answers,
        "summary": (
            f"{len(beat_hold)} of {len(answers)} borrow cases ended with more BTC than holding."
            if answers
            else "No comparison rows were produced."
        ),
        "notes": [
            "HOLD means keeping the starting BTC and doing nothing else.",
            "Borrow once means borrowing USDC one time and putting that loan into Uniswap.",
            "Loop means LP income buys more BTC, then the extra BTC is used to borrow again.",
            "Each case starts with the same BTC and uses the same dates.",
            "Final BTC is the BTC left after the loan is cleared. Leftover cash is converted back to BTC.",
            "If the loan cannot be fully repaid, the BTC stays locked and leftover cash is not returned.",
            "A liquidation reduces the user's BTC. The loan is not treated as if the full BTC stayed untouched.",
        ],
    }
