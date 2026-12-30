"""Historical scenario testing, classification, and profitability ranking.

Windows are selected from actual BTC/ETH price history. Parameter shocks that are
not observed in stored Aave or Uniswap history are labelled ASSUMED or SIMULATED.
Regime names describe the price path only. Profit, loss, and liquidation are
assigned only after the backtest calculates net profit.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from typing import Any

import pandas as pd

from app.engines.backtesting_engine import BacktestConfig, MarketFrame, run_backtest

LTV_LEVELS = (0.10, 0.15, 0.20, 0.25, 0.30, 0.35)
APY_LEVELS = (0.02, 0.05, 0.12)
DURATION_LEVELS = (91, 182, 365)
BREAK_EVEN_RETURN = 0.005
AAVE_MAX_LTV = 0.73


def _to_date(value: Any) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return pd.Timestamp(value).date()


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            return value
    return value


def _prep(frame: MarketFrame) -> pd.DataFrame:
    df = frame.bars.copy()
    df["bar_date"] = pd.to_datetime(df["bar_date"]).dt.date
    return df.sort_values("bar_date").drop_duplicates("bar_date").reset_index(drop=True)


def _window_stats(df: pd.DataFrame, start_idx: int, length: int) -> dict[str, Any] | None:
    end_idx = start_idx + length
    if end_idx >= len(df) or start_idx < 0:
        return None
    sl = df.iloc[start_idx : end_idx + 1]
    btc0 = float(sl.iloc[0]["btc_close"])
    btc1 = float(sl.iloc[-1]["btc_close"])
    eth0 = float(sl.iloc[0]["eth_close"])
    eth1 = float(sl.iloc[-1]["eth_close"])
    if min(btc0, eth0) <= 0:
        return None
    daily = sl["btc_close"].astype(float).pct_change().dropna()
    eth_min = float(sl["eth_close"].min()) / eth0 - 1.0
    eth_max = float(sl["eth_close"].max()) / eth0 - 1.0
    return {
        "start": sl.iloc[0]["bar_date"],
        "end": sl.iloc[-1]["bar_date"],
        "days": int(length),
        "btc_start": btc0,
        "btc_end": btc1,
        "eth_start": eth0,
        "eth_end": eth1,
        "btc_return": btc1 / btc0 - 1.0,
        "eth_return": eth1 / eth0 - 1.0,
        "btc_vol": float(daily.std()) if len(daily) else 0.0,
        "worst_7d": float(sl["btc_close"].astype(float).pct_change(7).min()) if len(sl) > 7 else 0.0,
        "eth_min_return": eth_min,
        "eth_max_return": eth_max,
        "eth_stayed_in_default_range": eth_min >= -0.20 and eth_max <= 0.20,
    }


def scan_windows(df: pd.DataFrame, length: int, step: int = 14) -> list[dict[str, Any]]:
    found = []
    if length < 2 or len(df) <= length:
        return found
    for start in range(0, len(df) - length, step):
        stats = _window_stats(df, start, length)
        if stats:
            found.append(stats)
    return found


def _pick(windows: list[dict[str, Any]], key, reverse: bool = False, predicate=None) -> dict[str, Any] | None:
    pool = [w for w in windows if predicate is None or predicate(w)]
    if not pool:
        return None
    return sorted(pool, key=key, reverse=reverse)[0]


def find_volume_windows(df: pd.DataFrame, uniswap_days: pd.DataFrame | None, window_days: int) -> dict[str, dict[str, Any]]:
    if uniswap_days is None or uniswap_days.empty:
        return {}
    pool = uniswap_days.copy()
    pool["bar_date"] = pd.to_datetime(pool["bar_date"]).dt.date
    merged = df.merge(pool[["bar_date", "volume_usd"]], on="bar_date", how="inner")
    if len(merged) <= window_days:
        return {}
    scored = []
    for start in range(0, len(merged) - window_days, 14):
        stats = _window_stats(merged, start, window_days)
        if not stats:
            continue
        sl = merged.iloc[start : start + window_days + 1]
        stats["avg_volume"] = float(sl["volume_usd"].astype(float).mean())
        scored.append(stats)
    if not scored:
        return {}
    high = _pick(scored, lambda w: w["avg_volume"], reverse=True)
    low = _pick(scored, lambda w: w["avg_volume"])
    median_vol = sorted(w["avg_volume"] for w in scored)[len(scored) // 2]
    medium = _pick(scored, lambda w: abs(w["avg_volume"] - median_vol))
    found = {}
    if high:
        found["high_volume"] = {**high, "regime": "high_volume"}
    if medium:
        found["medium_volume"] = {**medium, "regime": "medium_volume"}
    if low:
        found["low_volume"] = {**low, "regime": "low_volume"}
    return found


def find_market_windows(df: pd.DataFrame, window_days: int = 180) -> dict[str, dict[str, Any]]:
    windows = scan_windows(df, window_days)
    crash_len = min(45, max(14, window_days // 4))
    crash_windows = scan_windows(df, crash_len, step=7)
    if not windows:
        raise ValueError("Not enough overlapping BTC and ETH history to build scenario windows.")

    selected: dict[str, dict[str, Any]] = {}
    strong = _pick(windows, lambda w: w["btc_return"], reverse=True)
    if strong:
        selected["strong_bull"] = {**strong, "regime": "strong_bull"}
    moderate = _pick(
        windows,
        lambda w: abs(w["btc_return"] - 0.25),
        predicate=lambda w: 0.12 <= w["btc_return"] <= 0.45,
    ) or _pick([w for w in windows if w["btc_return"] > 0], lambda w: w["btc_return"], reverse=True)
    if moderate:
        selected["moderate_bull"] = {**moderate, "regime": "moderate_bull"}
    bear = _pick(windows, lambda w: w["btc_return"])
    if bear:
        selected["bear"] = {**bear, "regime": "bear"}
    sideways = _pick(windows, lambda w: abs(w["btc_return"]) + abs(w["eth_return"]))
    if sideways:
        selected["sideways"] = {**sideways, "regime": "sideways"}
    high_vol = _pick(windows, lambda w: w["btc_vol"], reverse=True)
    if high_vol:
        selected["high_volatility"] = {**high_vol, "regime": "high_volatility"}
    crash = _pick(crash_windows or windows, lambda w: w["worst_7d"])
    if crash:
        selected["sudden_crash"] = {**crash, "regime": "sudden_crash"}
        crash_span = _pick(
            windows,
            lambda w: w["worst_7d"],
            predicate=lambda w: w["start"] <= crash["start"] <= w["end"] or w["start"] <= crash["end"] <= w["end"],
        ) or _pick(windows, lambda w: w["worst_7d"])
        if crash_span:
            selected["crash_comparable"] = {**crash_span, "regime": "sudden_crash"}

    recovery = None
    if crash:
        later = [w for w in windows if w["start"] >= crash["end"]]
        recovery = _pick(later, lambda w: w["start"], predicate=lambda w: w["btc_return"] > 0)
    if recovery is None:
        recovery = _pick(windows, lambda w: w["btc_return"], reverse=True, predicate=lambda w: w["worst_7d"] <= -0.15)
    if recovery:
        selected["recovery"] = {**recovery, "regime": "recovery"}

    eth_in = _pick(
        windows,
        lambda w: max(abs(w["eth_min_return"]), abs(w["eth_max_return"])),
        predicate=lambda w: w["eth_stayed_in_default_range"],
    ) or _pick(windows, lambda w: max(abs(w["eth_min_return"]), abs(w["eth_max_return"])))
    if eth_in:
        selected["eth_in_range"] = {**eth_in, "regime": "eth_in_range"}
    eth_up = _pick(windows, lambda w: w["eth_return"], reverse=True)
    if eth_up:
        selected["eth_above_range"] = {**eth_up, "regime": "eth_above_range"}
    eth_down = _pick(windows, lambda w: w["eth_return"])
    if eth_down:
        selected["eth_below_range"] = {**eth_down, "regime": "eth_below_range"}
    high_il = _pick(windows, lambda w: abs(w["eth_return"]), reverse=True)
    if high_il:
        selected["high_impermanent_loss"] = {**high_il, "regime": "high_impermanent_loss"}
    low_il = _pick(windows, lambda w: abs(w["eth_return"]))
    if low_il:
        selected["low_impermanent_loss"] = {**low_il, "regime": "low_impermanent_loss"}

    both_up = _pick(
        windows,
        lambda w: w["btc_return"] + w["eth_return"],
        reverse=True,
        predicate=lambda w: w["btc_return"] > 0 and w["eth_return"] > 0,
    )
    if both_up:
        selected["btc_up_eth_up"] = {**both_up, "regime": "btc_up_eth_up"}
    btc_up_eth_flat = _pick(
        windows,
        lambda w: abs(w["eth_return"]) - w["btc_return"],
        predicate=lambda w: w["btc_return"] > 0.08 and abs(w["eth_return"]) <= 0.12,
    ) or _pick(windows, lambda w: abs(w["eth_return"]), predicate=lambda w: w["btc_return"] > 0)
    if btc_up_eth_flat:
        selected["btc_up_eth_sideways"] = {**btc_up_eth_flat, "regime": "btc_up_eth_sideways"}
    sideways_in_range = _pick(
        windows,
        lambda w: abs(w["btc_return"]) + abs(w["eth_return"]),
        predicate=lambda w: abs(w["btc_return"]) <= 0.12 and w["eth_stayed_in_default_range"],
    ) or selected.get("sideways")
    if sideways_in_range:
        selected["btc_sideways_eth_in_range"] = {**sideways_in_range, "regime": "btc_sideways_eth_in_range"}
    both_down = _pick(
        windows,
        lambda w: w["btc_return"] + w["eth_return"],
        predicate=lambda w: w["btc_return"] < 0 and w["eth_return"] < 0,
    )
    if both_down:
        selected["btc_down_eth_down"] = {**both_down, "regime": "btc_down_eth_down"}
    return selected


def _min_health_factor(result: dict[str, Any]) -> float | None:
    values = [
        point.get("health_factor")
        for point in result.get("curve") or []
        if point.get("health_factor") is not None
    ]
    if not values:
        final = (result.get("final_liquidation") or {}).get("health_factor")
        return None if final is None else float(final)
    return float(min(values))


def classify_outcome(net_pnl: float, start_equity: float, min_hf: float | None, liquidation_events: int) -> str:
    if liquidation_events > 0 or (min_hf is not None and min_hf <= 1.0):
        return "liquidation"
    ret = net_pnl / start_equity if start_equity else 0.0
    if abs(ret) <= BREAK_EVEN_RETURN:
        return "break_even"
    if net_pnl > 0:
        return "profit"
    return "loss"


def _split_realized(result: dict[str, Any], start_equity: float) -> tuple[float, float]:
    """BTC mark-to-market is unrealized unless BTC is sold. Strategy cash flows are realized after exit."""
    curve = result.get("curve") or []
    if not curve:
        return 0.0, float(result["net_profit_loss"])
    start_coll = float(curve[0].get("collateral_value") or start_equity)
    end_coll = float(curve[-1].get("collateral_value") or start_coll)
    unrealized = end_coll - start_coll
    realized = float(result["net_profit_loss"]) - unrealized
    return realized, unrealized


def _summarize(
    *,
    name: str,
    family: str,
    result: dict[str, Any],
    hold: dict[str, Any],
    window: dict[str, Any],
    config: BacktestConfig,
    frame: MarketFrame,
    assumptions: list[str],
    comparable: bool,
) -> dict[str, Any]:
    pnl = result.get("pnl") or {}
    il = result.get("impermanent_loss") or {}
    exit_info = result.get("exit") or {}
    borrow = result.get("borrow") or {}
    min_hf = _min_health_factor(result)
    start_equity = float(result["start_equity"])
    net_pnl = float(result["net_profit_loss"])
    realized, unrealized = _split_realized(result, start_equity)
    outcome = classify_outcome(net_pnl, start_equity, min_hf, int(result.get("liquidation_events") or 0))
    lp_labels = result.get("lp_income_labels") or ["SIMULATED"]
    start_btc = float(window.get("btc_start") or 0.0)
    return {
        "scenario_name": name,
        "family": family,
        "regime": window.get("regime"),
        "comparable_period": comparable,
        "date_range": f"{result['window']['start']} to {result['window']['end']}",
        "start_date": result["window"]["start"],
        "end_date": result["window"]["end"],
        "days": result["window"]["days"],
        "btc_start": window.get("btc_start"),
        "btc_end": window.get("btc_end"),
        "btc_price_movement": window.get("btc_return"),
        "eth_start": window.get("eth_start"),
        "eth_end": window.get("eth_end"),
        "eth_price_movement": window.get("eth_return"),
        "initial_btc_collateral": config.btc_quantity,
        "borrowing_capacity": float(borrow.get("borrowing_capacity") or start_equity * config.ltv),
        "usdc_borrowed": result.get("principal"),
        "ltv": config.ltv,
        "borrow_apy": config.fixed_borrow_apy,
        "aave_interest": result.get("accrued_interest"),
        "uniswap_fees_earned": result.get("fees_earned"),
        "impermanent_loss": il.get("impermanent_loss_usd"),
        "gas_and_swap_costs": float(pnl.get("gas_and_swap_costs") or 0.0) + float(pnl.get("other_costs") or 0.0),
        "platform_fee": pnl.get("platform_fee"),
        "final_lp_position_value": exit_info.get("unrealized_lp_value_before_exit") or pnl.get("lp_principal_value"),
        "outstanding_debt": exit_info.get("remaining_debt", result.get("principal")),
        "final_user_equity": result.get("end_equity"),
        "net_profit_loss": net_pnl,
        "realized_profit_loss": realized,
        "unrealized_profit_loss": unrealized,
        "return_pct": result.get("total_return"),
        "max_drawdown": result.get("max_drawdown"),
        "min_health_factor": min_hf,
        "liquidation_status": "LIQUIDATION_RISK" if outcome == "liquidation" else "NO_LIQUIDATION",
        "liquidation_events": result.get("liquidation_events"),
        "outcome": outcome,
        "hold_equity": hold.get("end_equity"),
        "hold_net_profit_loss": hold.get("net_profit_loss"),
        "vs_hold": float(result["end_equity"]) - float(hold["end_equity"]),
        "sharpe": result.get("sharpe"),
        "price_source": frame.price_source,
        "price_label": frame.price_label,
        "aave_rate_label": "ASSUMED",
        "lp_income_label": ",".join(lp_labels),
        "fee_tier": config.fee_tier,
        "simulated_lp_apr": config.simulated_lp_apr,
        "range_width_pct": config.range_width_pct,
        "gas_entry_usd": config.gas_entry_usd,
        "gas_exit_usd": config.gas_exit_usd,
        "platform_fee_pct": config.platform_fee_pct,
        "assumptions": assumptions + list(result.get("warnings") or []),
        "exit_case": exit_info.get("case"),
        "collateral_release_status": exit_info.get("collateral_release_status"),
        "initial_collateral_usd": start_btc * config.btc_quantity if start_btc else start_equity,
    }


def _base_config(btc_quantity: float, strategy: str) -> BacktestConfig:
    return BacktestConfig(
        btc_quantity=btc_quantity,
        ltv=0.15,
        duration_days=10_000,
        strategy=strategy,  # type: ignore[arg-type]
        fixed_borrow_apy=0.05,
        simulated_lp_apr=0.08,
        platform_fee_pct=0.01,
        platform_fee_model="net_profit",
        market_max_ltv=AAVE_MAX_LTV,
        liquidation_threshold=0.78,
    )


def _apply_window(config: BacktestConfig, window: dict[str, Any]) -> BacktestConfig:
    return replace(
        config,
        start_date=_to_date(window["start"]),
        end_date=_to_date(window["end"]),
        duration_days=10_000,
    )


def run_scenario_lab(
    frame: MarketFrame,
    btc_quantity: float = 1.0,
    window_days: int = 180,
    strategy: str = "SINGLE",
) -> dict[str, Any]:
    df = _prep(frame)
    windows = find_market_windows(df, window_days)
    windows.update(find_volume_windows(df, frame.uniswap_days, window_days))
    base = _base_config(btc_quantity, strategy)
    rows: list[dict[str, Any]] = []
    hold_cache: dict[tuple[str, str], dict[str, Any]] = {}

    def add(
        name: str,
        family: str,
        window: dict[str, Any],
        config: BacktestConfig,
        assumptions: list[str],
        comparable: bool = True,
    ) -> None:
        cfg = _apply_window(config, window)
        key = (str(window["start"]), str(window["end"]))
        result = run_backtest(frame, cfg)
        if key not in hold_cache:
            hold_cache[key] = run_backtest(frame, replace(cfg, strategy="HOLD"))
        rows.append(
            _summarize(
                name=name,
                family=family,
                result=result,
                hold=hold_cache[key],
                window=window,
                config=cfg,
                frame=frame,
                assumptions=assumptions,
                comparable=comparable,
            )
        )

    market_names = {
        "strong_bull": "Strong bull market",
        "moderate_bull": "Moderate bull market",
        "bear": "Bear market",
        "sideways": "Sideways market",
        "high_volatility": "High-volatility period",
        "crash_comparable": "Sudden market crash (comparable window)",
        "recovery": "Market recovery",
    }
    price_assumptions = [
        "Price path is historical BTC/ETH data.",
        "Aave APY is ASSUMED at 5% unless historical rates are loaded.",
        "Uniswap fee income is SIMULATED unless pool history is stored.",
        "Regime names describe the historical price path. Profit is calculated, not assumed.",
    ]
    for key, label in market_names.items():
        if key in windows:
            add(label, "market", windows[key], base, price_assumptions, comparable=True)

    if "sudden_crash" in windows:
        add(
            "Sudden market crash (short historical event)",
            "crash_event",
            windows["sudden_crash"],
            base,
            price_assumptions + ["This short crash window is reported separately from the 180-day ranking set."],
            comparable=False,
        )

    reference = windows.get("sideways") or windows.get("moderate_bull") or next(iter(windows.values()))
    for ltv in LTV_LEVELS:
        if ltv > AAVE_MAX_LTV:
            continue
        add(
            f"LTV {ltv:.0%} on reference window",
            "aave_ltv",
            reference,
            replace(base, ltv=ltv),
            [
                "LTV is validated against the Aave market maximum of 73%.",
                "Same historical window and identical starting BTC collateral.",
            ],
        )
    for apy in APY_LEVELS:
        add(
            f"Aave APY {apy:.0%} ASSUMED",
            "aave_apy",
            reference,
            replace(base, fixed_borrow_apy=apy),
            ["Borrow APY is an ASSUMED scenario rate, not a historical Aave observation."],
        )

    latest_end = df.iloc[-1]["bar_date"]
    for days in DURATION_LEVELS:
        if len(df) <= days:
            continue
        duration_window = _window_stats(df, len(df) - days - 1, days)
        if not duration_window:
            continue
        duration_window["regime"] = "duration"
        add(
            f"Duration {days} days ending {latest_end}",
            "duration",
            duration_window,
            base,
            ["Duration scenarios use the latest available historical window of that length and are ranked separately."],
            comparable=False,
        )

    if {"high_volume", "medium_volume", "low_volume"} <= set(windows):
        add(
            "High trading volume historical pool window",
            "uniswap_volume",
            windows["high_volume"],
            base,
            [
                "Volume is taken from stored Uniswap pool day data.",
                "LP fee income is estimated from pool volume and liquidity share.",
                "High volume is not treated as guaranteed LP profit.",
            ],
        )
        add(
            "Medium trading volume historical pool window",
            "uniswap_volume",
            windows["medium_volume"],
            base,
            ["Volume is taken from stored Uniswap pool day data.", "LP fee income is estimated from historical pool data."],
        )
        add(
            "Low trading volume historical pool window",
            "uniswap_volume",
            windows["low_volume"],
            base,
            ["Volume is taken from stored Uniswap pool day data.", "LP fee income is estimated from historical pool data."],
        )
    else:
        volume_map = {
            "High trading volume assumption": 0.25,
            "Medium trading volume assumption": 0.08,
            "Low trading volume assumption": 0.015,
        }
        uni_window = windows.get("sideways") or reference
        for label, apr in volume_map.items():
            add(
                label,
                "uniswap_volume",
                uni_window,
                replace(base, simulated_lp_apr=apr),
                [
                    "LP income uses a SIMULATED volume/APR assumption because actual pool volume is unavailable for this comparison.",
                    "High assumed volume is not treated as guaranteed LP profit.",
                ],
            )
    uni_window = windows.get("medium_volume") or windows.get("sideways") or reference
    for tier, label in ((0.0005, "Low fee tier 0.05%"), (0.003, "Medium fee tier 0.30%"), (0.01, "High fee tier 1.00%")):
        add(
            label,
            "uniswap_fee_tier",
            uni_window,
            replace(base, fee_tier=tier),
            ["Fee tier changes swap cost and simulated fee share. Actual pool fee history is used only when stored."],
        )

    if "eth_in_range" in windows:
        add(
            "ETH stayed near the LP range",
            "uniswap_range",
            windows["eth_in_range"],
            replace(base, range_width_pct=0.25),
            ["Range outcome is measured from the historical ETH path, not assumed in advance."],
        )
    if "eth_above_range" in windows:
        add(
            "ETH moved above the LP range",
            "uniswap_range",
            windows["eth_above_range"],
            replace(base, range_width_pct=0.15),
            ["A narrow range is used so a large historical ETH rise can leave the position inactive."],
        )
    if "eth_below_range" in windows:
        add(
            "ETH moved below the LP range",
            "uniswap_range",
            windows["eth_below_range"],
            replace(base, range_width_pct=0.15),
            ["A narrow range is used so a large historical ETH decline can leave the position inactive."],
        )
    if "high_impermanent_loss" in windows:
        add(
            "High impermanent-loss ETH move",
            "uniswap_il",
            windows["high_impermanent_loss"],
            base,
            ["Impermanent loss is calculated from the LP position and is not deducted twice."],
        )
    if "low_impermanent_loss" in windows:
        add(
            "Low impermanent-loss ETH move",
            "uniswap_il",
            windows["low_impermanent_loss"],
            base,
            ["Impermanent loss is calculated from the LP position and is not deducted twice."],
        )

    combined = [
        (
            "C1 BTC up, ETH up, high volume assumption, low Aave APY",
            windows.get("btc_up_eth_up") or windows.get("strong_bull"),
            replace(base, simulated_lp_apr=0.25, fixed_borrow_apy=0.02),
            ["BTC and ETH directions come from the historical window. Volume and APY are scenario assumptions."],
        ),
        (
            "C2 BTC up, ETH sideways, medium volume assumption",
            windows.get("btc_up_eth_sideways") or windows.get("moderate_bull"),
            replace(base, simulated_lp_apr=0.08),
            ["Uses a historical window where BTC rose and ETH stayed comparatively flat. LP APR is SIMULATED."],
        ),
        (
            "C3 Sideways BTC and ETH in LP range, high volume assumption",
            windows.get("btc_sideways_eth_in_range") or windows.get("sideways"),
            replace(base, simulated_lp_apr=0.25, range_width_pct=0.30),
            ["Sideways classification comes from historical prices. Volume remains SIMULATED."],
        ),
        (
            "C4 BTC down, ETH down, low volume assumption",
            windows.get("btc_down_eth_down") or windows.get("bear"),
            replace(base, simulated_lp_apr=0.015),
            ["Bear classification comes from historical prices. Low volume is SIMULATED."],
        ),
        (
            "C5 Historical crash window with higher ASSUMED Aave APY",
            windows.get("crash_comparable") or windows.get("sudden_crash"),
            replace(base, fixed_borrow_apy=0.12, ltv=0.35),
            [
                "Crash dates are historical. Actual BTC and ETH moves are reported; 30%/40% declines are not fabricated.",
                "The 12% APY and 35% LTV are stress assumptions within the Aave max LTV.",
            ],
        ),
        (
            "C6 ETH outside range while interest accrues",
            windows.get("eth_above_range") or windows.get("eth_below_range"),
            replace(base, range_width_pct=0.10, fixed_borrow_apy=0.08),
            ["Out-of-range positions earn zero LP fees while Aave interest continues."],
        ),
        (
            "C7 LP income insufficient versus Aave interest",
            windows.get("bear") or windows.get("sideways"),
            replace(base, simulated_lp_apr=0.005, fixed_borrow_apy=0.12),
            ["Low SIMULATED LP APR and high ASSUMED APY test whether fees cover interest."],
        ),
        (
            "C8 BTC recovery after a crash",
            windows.get("recovery"),
            base,
            ["Recovery window is selected from historical prices after a crash."],
        ),
        (
            "C9 High gas costs and low LP fees",
            windows.get("sideways") or reference,
            replace(base, simulated_lp_apr=0.01, gas_entry_usd=400, gas_exit_usd=400),
            ["Gas costs are ASSUMED stress inputs."],
        ),
        (
            "C10 High platform fee and moderate LP income",
            windows.get("moderate_bull") or reference,
            replace(base, simulated_lp_apr=0.08, platform_fee_pct=0.05),
            ["Platform fee is charged only on positive eligible net profit."],
        ),
    ]
    for name, window, cfg, assumptions in combined:
        if window:
            add(name, "combined", window, cfg, assumptions, comparable=True)

    # Liquidation search: highest allowed test LTV on the worst historical crash window.
    liq_window = windows.get("crash_comparable") or windows.get("bear")
    if liq_window:
        add(
            "Liquidation search: 35% LTV on crash window",
            "liquidation_search",
            liq_window,
            replace(base, ltv=0.35, fixed_borrow_apy=0.12),
            [
                "35% LTV is within the Aave max LTV of 73%.",
                "Liquidation is recorded only if calculated health factor reaches 1.0 or below.",
            ],
        )

    return rank_scenarios(_jsonable(rows), frame, windows)


def rank_scenarios(rows: list[dict[str, Any]], frame: MarketFrame, windows: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        raise ValueError("No scenarios were produced.")

    comparable = [r for r in rows if r.get("comparable_period")]
    ranking_pool = comparable or rows
    profitable = [r for r in ranking_pool if r["net_profit_loss"] > 0 and r["outcome"] != "liquidation"]
    losses = [r for r in ranking_pool if r["net_profit_loss"] < 0]
    break_even = [r for r in ranking_pool if r["outcome"] == "break_even"]
    liquidations = [r for r in rows if r["outcome"] == "liquidation"]
    market_rows = [r for r in rows if r["family"] == "market"]

    highest = max(ranking_pool, key=lambda r: r["net_profit_loss"])
    lowest_positive = min(profitable, key=lambda r: r["net_profit_loss"]) if profitable else None
    moderate = None
    if profitable:
        ordered = sorted(profitable, key=lambda r: r["net_profit_loss"])
        moderate = ordered[len(ordered) // 2]
    highest_loss = min(ranking_pool, key=lambda r: r["net_profit_loss"])
    highest_liq_risk = min(
        [r for r in rows if r["min_health_factor"] is not None],
        key=lambda r: r["min_health_factor"],
        default=None,
    )

    def risk_score(row: dict[str, Any]) -> float:
        if row["outcome"] == "liquidation":
            return -1e9
        if row.get("sharpe") is not None:
            return float(row["sharpe"])
        dd = float(row.get("max_drawdown") or 0.0)
        return float(row.get("return_pct") or 0.0) / max(dd, 0.01)

    best_risk = max(ranking_pool, key=risk_score)
    market_best = max(market_rows, key=lambda r: r["net_profit_loss"]) if market_rows else highest
    market_worst = min(market_rows, key=lambda r: r["net_profit_loss"]) if market_rows else highest_loss

    answer = {
        "highest_user_profit": _answer_line(market_best, "highest calculated net profit"),
        "lowest_user_profit": _answer_line(market_worst, "lowest calculated net profit among standardized market windows"),
        "loss_condition": (
            _answer_line(market_worst, "a calculated loss")
            if market_worst["net_profit_loss"] < 0
            else "No standardized market window produced a net loss."
        ),
        "liquidation_condition": (
            _answer_line(highest_liq_risk, "the lowest minimum health factor")
            if highest_liq_risk and highest_liq_risk["outcome"] == "liquidation"
            else (
                "No tested scenario reached Aave liquidation. "
                + (
                    _answer_line(highest_liq_risk, "the lowest minimum health factor")
                    if highest_liq_risk
                    else "Health factor was unavailable."
                )
            )
        ),
        "note": (
            "Market labels describe the historical price path only. Profit, loss, and liquidation "
            "are assigned only after the backtest. A bull window is not treated as profitable in advance. "
            "User net profit includes BTC collateral mark-to-market; vs HOLD shows whether the strategy beat holding BTC. "
            "Ranking uses identical starting capital and comparable historical windows."
        ),
    }

    return {
        "question": "Under which market conditions does BitHeir generate the highest user profit, the lowest user profit, a loss, or liquidation risk?",
        "answer": answer,
        "ranking": {
            "highest_net_profit": highest,
            "moderate_net_profit": moderate,
            "lowest_positive_net_profit": lowest_positive,
            "break_even": break_even,
            "highest_net_loss": highest_loss,
            "highest_liquidation_risk": highest_liq_risk,
            "best_risk_adjusted": best_risk,
            "liquidations": liquidations,
            "top_10_profitable": sorted(profitable, key=lambda r: r["net_profit_loss"], reverse=True)[:10],
            "top_10_loss_making": sorted(losses, key=lambda r: r["net_profit_loss"])[:10],
        },
        "classifications": {
            "maximum_net_profit": highest,
            "moderate_net_profit": moderate,
            "minimum_net_profit": lowest_positive,
            "break_even": break_even,
            "net_loss": losses,
            "aave_liquidation": liquidations,
        },
        "scenarios": rows,
        "windows": {
            name: {
                "start": str(win["start"]),
                "end": str(win["end"]),
                "days": win["days"],
                "btc_return": win["btc_return"],
                "eth_return": win["eth_return"],
                "regime": win.get("regime"),
            }
            for name, win in windows.items()
        },
        "data_source": {
            "price_source": frame.price_source,
            "price_label": frame.price_label,
            "aave_label": frame.aave_label,
            "uniswap_label": frame.uniswap_label,
            "uniswap_note": (
                "Stored Uniswap pool days are used when the scenario window overlaps that history. "
                "Otherwise LP income is SIMULATED and labelled on the row."
            ),
        },
        "rules": [
            "Ranking uses calculated net profit, not regime names.",
            "Every levered scenario is compared with HOLD on the same dates and the same starting BTC.",
            "Standardized market windows use the same length and starting capital.",
            "SIMULATED LP income and ASSUMED Aave APY are labelled on each row.",
            "Impermanent loss is reported and is already reflected in LP value.",
            "Realized P/L is the strategy cash result after simulated exit. Unrealized P/L is BTC collateral mark-to-market.",
        ],
        "scenario_count": len(rows),
        "comparable_count": len(ranking_pool),
    }


def _answer_line(row: dict[str, Any] | None, phrase: str) -> str:
    if not row:
        return "No scenario matched this category."
    hf = row.get("min_health_factor")
    hf_text = "n/a" if hf is None else f"{float(hf):.2f}"
    btc_move = row.get("btc_price_movement")
    eth_move = row.get("eth_price_movement")
    btc_text = "n/a" if btc_move is None else f"{float(btc_move):.2%}"
    eth_text = "n/a" if eth_move is None else f"{float(eth_move):.2%}"
    return (
        f"{row['scenario_name']} ({row['date_range']}) produced {phrase}: "
        f"net P/L {float(row['net_profit_loss']):.2f} USD, return {float(row['return_pct']):.2%}, "
        f"BTC {btc_text}, ETH {eth_text}, "
        f"vs HOLD {float(row['vs_hold']):.2f} USD, min HF {hf_text}."
    )
