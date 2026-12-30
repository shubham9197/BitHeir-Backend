"""Historical backtesting for HOLD, SINGLE, REINVEST, and LOOP.

Uses the actual historical sequence of daily prices when available.
LOOP is simulation-only and never executes live borrowing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

import pandas as pd

from app.engines.aave_interest_engine import daily_rate_from_apy
from app.engines.borrowing_engine import validate_borrow
from app.engines.collateral_engine import collateral_value, current_ltv
from app.engines.exit_engine import simulate_exit
from app.engines.impermanent_loss_engine import concentrated_impermanent_loss
from app.engines.liquidation_engine import apply_liquidation, health_factor, liquidation_snapshot, risk_level
from app.engines.platform_fee_engine import compute_platform_fee, eligible_net_profit
from app.engines.profit_loss_engine import compute_profit_loss
from app.engines.uniswap_lp_engine import (
    default_range,
    estimate_fee_income,
    in_range,
    open_position,
    value_position,
)
from app.utils.calculations import annualize_return, max_drawdown, sharpe_ratio
from app.utils.validators import ValidationError

StrategyName = Literal["HOLD", "SINGLE", "REINVEST", "LOOP"]

UNISWAP_V3_LAUNCH = date(2021, 5, 5)


@dataclass
class BacktestConfig:
    btc_quantity: float = 1.0
    ltv: float = 0.15
    market_max_ltv: float = 0.73
    liquidation_threshold: float = 0.78
    liquidation_bonus: float = 0.05
    duration_days: int = 365
    start_date: date | None = None
    end_date: date | None = None
    interest_method: str = "daily_compound"
    fixed_borrow_apy: float = 0.05
    use_historical_apy: bool = True
    pool_pair: str = "ETH/USDC"
    fee_tier: float = 0.003
    range_width_pct: float = 0.20
    lower_price: float | None = None
    upper_price: float | None = None
    eth_allocation_pct: float = 0.50
    swap_fee_rate: float = 0.0005
    gas_entry_usd: float = 50.0
    gas_exit_usd: float = 40.0
    platform_fee_pct: float = 0.01
    platform_fee_model: str = "net_profit"
    platform_fixed_fee: float = 0.0
    simulated_lp_apr: float = 0.08
    strategy: StrategyName = "SINGLE"
    reinvest_pct: float = 0.50
    loop_max_iterations: int = 8
    loop_min_health_factor: float = 2.0
    loop_max_ltv: float = 0.50
    network: str = "ethereum"
    aave_market: str = "aave-v3-ethereum"
    collateral_token: str = "WBTC"


@dataclass
class MarketFrame:
    bars: pd.DataFrame
    aave_rates: pd.DataFrame | None = None
    uniswap_days: pd.DataFrame | None = None
    price_source: str = "UNKNOWN"
    price_label: str = "HISTORICAL"
    aave_label: str = "ASSUMED"
    uniswap_label: str = "SIMULATED"


def _to_date(value: Any) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return pd.Timestamp(value).date()


def classify_regimes(btc: pd.Series) -> pd.DataFrame:
    close = btc.astype(float)
    ret_90 = close.pct_change(90)
    vol_30 = close.pct_change().rolling(30).std()
    crash = close.pct_change(7) <= -0.20
    recovery = crash.shift(14).fillna(False) & (close.pct_change(14) > 0.10)
    regime = pd.Series("sideways", index=close.index)
    regime = regime.mask(ret_90 > 0.20, "bull")
    regime = regime.mask(ret_90 < -0.20, "bear")
    high_vol = vol_30 > vol_30.median() * 1.5
    return pd.DataFrame(
        {
            "regime": regime,
            "high_volatility": high_vol.fillna(False),
            "crash": crash.fillna(False),
            "recovery": recovery.fillna(False),
        }
    )


def _slice_market(frame: MarketFrame, config: BacktestConfig) -> pd.DataFrame:
    df = frame.bars.copy()
    df["bar_date"] = pd.to_datetime(df["bar_date"]).dt.date
    df = df.sort_values("bar_date").drop_duplicates("bar_date")
    full = df
    if config.start_date and config.end_date and config.start_date > config.end_date:
        raise ValidationError("Start date must be on or before end date.")
    if config.start_date:
        df = df[df["bar_date"] >= config.start_date]
    if config.end_date:
        df = df[df["bar_date"] <= config.end_date]
    if (config.start_date or config.end_date) and len(df) == 1:
        # A single selected date still needs the previous day so the backtest can
        # measure the change into that date.
        selected = df.iloc[0]["bar_date"]
        previous = full[full["bar_date"] < selected]
        if not previous.empty:
            df = pd.concat([previous.tail(1), df], ignore_index=True)
    elif config.start_date is None and config.end_date is None:
        if config.duration_days and len(df) > config.duration_days + 1:
            # Default to the most recent window so a 1-year run uses current history,
            # not the oldest available year.
            df = df.iloc[-(config.duration_days + 1) :]
    elif config.start_date and config.end_date is None:
        if config.duration_days and len(df) > config.duration_days + 1:
            df = df.iloc[: config.duration_days + 1]
    elif config.end_date and config.start_date is None:
        if config.duration_days and len(df) > config.duration_days + 1:
            df = df.iloc[-(config.duration_days + 1) :]
    if len(df) < 2:
        raise ValidationError("Not enough historical bars for the selected window.")
    return df.reset_index(drop=True)


def _prepare_lookups(frame: MarketFrame) -> None:
    """Index stored Aave and Uniswap rows once. Daily backtests reuse this map."""
    if getattr(frame, "_lookups_ready", False):
        return

    apy_lookup: dict[date, tuple[float, str]] = {}
    if frame.aave_rates is not None and not frame.aave_rates.empty:
        for row in frame.aave_rates.itertuples(index=False):
            day = _to_date(getattr(row, "bar_date"))
            label = str(getattr(row, "label", "HISTORICAL") or "HISTORICAL")
            current = apy_lookup.get(day)
            if current is None or (label == "HISTORICAL" and current[1] != "HISTORICAL"):
                apy_lookup[day] = (float(getattr(row, "variable_borrow_apy")), label)

    pool_lookup: dict[tuple[date, str, float | None], dict[str, Any]] = {}
    pool_days: dict[date, list[dict[str, Any]]] = {}
    if frame.uniswap_days is not None and not frame.uniswap_days.empty:
        has_pair = "pair" in frame.uniswap_days.columns
        has_tier = "fee_tier" in frame.uniswap_days.columns
        for row in frame.uniswap_days.itertuples(index=False):
            day = _to_date(getattr(row, "bar_date"))
            pair = str(getattr(row, "pair", "") or "") if has_pair else ""
            raw_tier = getattr(row, "fee_tier", None) if has_tier else None
            tier = None if raw_tier is None or (isinstance(raw_tier, float) and pd.isna(raw_tier)) else round(float(raw_tier), 6)
            item = {
                "volume_usd": float(getattr(row, "volume_usd", 0.0) or 0.0),
                "liquidity": float(getattr(row, "liquidity", 0.0) or 0.0),
                "fees_usd": float(getattr(row, "fees_usd", 0.0) or 0.0),
                "tvl_usd": float(getattr(row, "tvl_usd", 0.0) or 0.0),
                "fee_tier": float(tier if tier is not None else 0.0),
                "label": str(getattr(row, "label", "HISTORICAL") or "HISTORICAL"),
                "pair": pair,
                "has_tier": has_tier,
            }
            pool_days.setdefault(day, []).append(item)
            key = (day, pair, tier)
            pool_lookup.setdefault(key, item)

    frame._apy_lookup = apy_lookup  # type: ignore[attr-defined]
    frame._pool_lookup = pool_lookup  # type: ignore[attr-defined]
    frame._pool_days = pool_days  # type: ignore[attr-defined]
    frame._lookups_ready = True  # type: ignore[attr-defined]


def _apy_for_day(frame: MarketFrame, config: BacktestConfig, day: date) -> tuple[float, str]:
    if config.use_historical_apy:
        _prepare_lookups(frame)
        found = getattr(frame, "_apy_lookup", {}).get(day)
        if found and found[1] == "HISTORICAL":
            return float(found[0]), "HISTORICAL"
    return float(config.fixed_borrow_apy), "ASSUMED"


def _pool_for_day(frame: MarketFrame, day: date, pair: str, fee_tier: float) -> dict[str, Any] | None:
    if frame.uniswap_days is None or frame.uniswap_days.empty:
        return None
    if day < UNISWAP_V3_LAUNCH:
        return None
    _prepare_lookups(frame)
    wanted_tier = round(float(fee_tier), 6)
    indexed = getattr(frame, "_pool_lookup", {})
    exact = indexed.get((day, pair, wanted_tier))
    if exact:
        return exact
    day_rows = getattr(frame, "_pool_days", {}).get(day) or []
    if not day_rows:
        return None
    pair_rows = [row for row in day_rows if row.get("pair") == pair] or day_rows
    if pair_rows and pair_rows[0].get("has_tier"):
        tier_rows = [row for row in pair_rows if round(float(row.get("fee_tier") or 0.0), 6) == wanted_tier]
        if not tier_rows:
            # Do not apply a 0.30% fee to a 0.05% pool. Missing tier data is unusable.
            return None
        return tier_rows[0]
    return pair_rows[0]


def _volatile_price(row: pd.Series, pair: str) -> float:
    if pair.upper().startswith("WBTC"):
        return float(row["btc_close"])
    return float(row["eth_close"])


def run_hold(df: pd.DataFrame, config: BacktestConfig) -> dict[str, Any]:
    start_price = float(df.iloc[0]["btc_close"])
    qty = config.btc_quantity
    curve = []
    equity = []
    for _, row in df.iterrows():
        price = float(row["btc_close"])
        value = qty * price
        curve.append(
            {
                "date": str(row["bar_date"]),
                "btc_price": price,
                "eth_price": float(row["eth_close"]),
                "equity": value,
                "collateral_value": value,
            }
        )
        equity.append(value)
    start_value = qty * start_price
    end_value = equity[-1]
    total_return = (end_value / start_value) - 1.0 if start_value else 0.0
    daily_rets = pd.Series(equity).pct_change().dropna().tolist()
    return {
        "strategy": "HOLD",
        "label": "HISTORICAL_PRICE_PATH",
        "start_equity": start_value,
        "end_equity": end_value,
        "total_return": total_return,
        "annualized_return": annualize_return(total_return, max(1, len(df) - 1)),
        "max_drawdown": max_drawdown(equity),
        "sharpe": sharpe_ratio(daily_rets),
        "liquidation_events": 0,
        "net_profit_loss": end_value - start_value,
        "fees_earned": 0.0,
        "accrued_interest": 0.0,
        "final_btc_quantity": qty,
        "final_btc_after_loan": qty,
        "curve": curve,
        "notes": "HOLD keeps BTC and does not borrow or provide liquidity.",
    }


def _open_lp(budget: float, price: float, config: BacktestConfig) -> dict[str, Any]:
    if config.lower_price and config.upper_price:
        lower, upper = config.lower_price, config.upper_price
    else:
        lower, upper = default_range(price, config.range_width_pct)
    return open_position(
        budget,
        price,
        lower,
        upper,
        eth_allocation_pct=config.eth_allocation_pct,
        swap_fee_rate=config.swap_fee_rate,
        pool_fee_tier=config.fee_tier,
    )


def run_levered_strategy(
    df: pd.DataFrame,
    frame: MarketFrame,
    config: BacktestConfig,
    strategy: StrategyName,
) -> dict[str, Any]:
    first = df.iloc[0]
    start_btc = float(first["btc_close"])
    start_vol = _volatile_price(first, config.pool_pair)
    btc_qty = float(config.btc_quantity)
    borrow_info = validate_borrow(
        btc_qty,
        start_btc,
        config.ltv,
        config.market_max_ltv,
        config.liquidation_threshold,
    )
    principal = float(borrow_info["actual_loan_amount"])
    accrued = 0.0
    debt = principal
    cash = 0.0
    fees_earned = 0.0
    cash_fees = 0.0
    swap_costs = 0.0
    btc_bought = 0.0
    btc_liquidated = 0.0
    gas_costs = config.gas_entry_usd
    lp = _open_lp(principal, start_vol, config)
    swap_costs += float(lp["swap_cost"])
    liquidity = float(lp["liquidity"])
    lower = float(lp["price_lower"])
    upper = float(lp["price_upper"])
    leftover0 = float(lp["leftover_token0"])
    leftover_usdc = float(lp["leftover_usdc"])
    fees0 = 0.0
    fees1 = 0.0
    loops_done = 1
    liquidations = 0
    fee_labels: set[str] = set()
    apy_labels: set[str] = set()
    curve: list[dict[str, Any]] = []
    equity_path: list[float] = []
    initial_collateral = collateral_value(btc_qty, start_btc)
    initial_lp_amount0 = float(lp["amount0"])
    initial_lp_amount1 = float(lp["amount1"])
    deposited_token0 = initial_lp_amount0
    deposited_token1 = initial_lp_amount1

    for i, row in df.iterrows():
        day = row["bar_date"]
        btc_price = float(row["btc_close"])
        vol_price = _volatile_price(row, config.pool_pair)
        if i > 0:
            apy, apy_label = _apy_for_day(frame, config, day)
            apy_labels.add(apy_label)
            rate = daily_rate_from_apy(apy, config.interest_method)  # type: ignore[arg-type]
            increment = debt * rate if config.interest_method != "simple" else principal * apy / 365.0
            accrued += increment
            debt = principal + accrued

            pos = value_position(liquidity, vol_price, lower, upper, fees0, fees1)
            pool = _pool_for_day(frame, day, config.pool_pair, config.fee_tier)
            fee_est = estimate_fee_income(
                position_liquidity=liquidity,
                pool_liquidity=0.0 if pool is None else float(pool["liquidity"] or 0.0),
                pool_volume_usd=0.0 if pool is None else float(pool["volume_usd"]),
                fee_tier=config.fee_tier if pool is None else float(pool.get("fee_tier") or config.fee_tier),
                in_range_flag=bool(pos["in_range"]),
                simulated_apr=config.simulated_lp_apr,
                position_value=float(pos["principal_value"]),
                data_available=pool is not None and float(pool.get("volume_usd", 0.0)) > 0,
                pool_tvl_usd=None if pool is None else float(pool.get("tvl_usd") or 0.0),
                pool_fees_usd=None if pool is None else float(pool.get("fees_usd") or 0.0),
            )
            fee_labels.add(str(fee_est["label"]))
            day_fees = float(fee_est["fees_usd"])
            fees_earned += day_fees
            cash_fees += day_fees
            fees1 += day_fees  # account fees in USDC terms for simulation cash

            if strategy == "REINVEST" and day_fees > 0:
                reinvest_usd = day_fees * config.reinvest_pct
                if btc_price > 0:
                    buy_cost = reinvest_usd * config.swap_fee_rate
                    bought = max(0.0, reinvest_usd - buy_cost) / btc_price
                    btc_qty += bought
                    btc_bought += bought
                    swap_costs += buy_cost
                    cash_fees -= reinvest_usd
                    fees1 -= reinvest_usd

            if strategy == "LOOP" and day_fees > 0 and btc_price > 0:
                buy_cost = day_fees * config.swap_fee_rate
                bought = max(0.0, day_fees - buy_cost) / btc_price
                btc_qty += bought
                btc_bought += bought
                swap_costs += buy_cost
                cash_fees -= day_fees
                fees1 -= day_fees

            if strategy == "LOOP":
                while loops_done < config.loop_max_iterations:
                    coll = collateral_value(btc_qty, btc_price)
                    hf_now = health_factor(coll, config.liquidation_threshold, debt)
                    current_ltv_now = current_ltv(debt, coll)
                    target_ltv = min(config.ltv, config.loop_max_ltv)
                    if hf_now < config.loop_min_health_factor or current_ltv_now >= target_ltv:
                        break
                    extra_capacity = max(0.0, coll * target_ltv - debt)
                    if extra_capacity <= 100:
                        break
                    extra_lp = _open_lp(extra_capacity, vol_price, config)
                    principal += extra_capacity
                    debt += extra_capacity
                    liquidity += float(extra_lp["liquidity"])
                    leftover0 += float(extra_lp["leftover_token0"])
                    leftover_usdc += float(extra_lp["leftover_usdc"])
                    deposited_token0 += float(extra_lp["amount0"])
                    deposited_token1 += float(extra_lp["amount1"])
                    swap_costs += float(extra_lp["swap_cost"])
                    gas_costs += config.gas_entry_usd
                    loops_done += 1

        coll = collateral_value(btc_qty, btc_price)
        pos = value_position(liquidity, vol_price, lower, upper, 0.0, 0.0)
        hf = health_factor(coll, config.liquidation_threshold, debt)
        liquidation_guard = 0
        while hf <= 1.0 and btc_qty > 0 and debt > 0 and liquidation_guard < 5:
            event = apply_liquidation(
                btc_qty,
                btc_price,
                principal,
                accrued,
                config.liquidation_threshold,
                config.liquidation_bonus,
            )
            if not event["liquidated"]:
                break
            liquidations += 1
            btc_liquidated += float(event["btc_seized"])
            btc_qty = float(event["btc_quantity"])
            principal = float(event["principal"])
            accrued = float(event["accrued_interest"])
            debt = float(event["debt"])
            coll = collateral_value(btc_qty, btc_price)
            hf = health_factor(coll, config.liquidation_threshold, debt)
            liquidation_guard += 1
        lp_value = float(pos["principal_value"]) + leftover0 * vol_price + leftover_usdc
        equity = coll + lp_value + cash_fees + cash - debt - gas_costs
        equity_path.append(equity)
        curve.append(
            {
                "date": str(day),
                "btc_price": btc_price,
                "eth_price": float(row["eth_close"]),
                "volatile_price": vol_price,
                "collateral_value": coll,
                "borrowing_capacity": coll * config.ltv,
                "loan_balance": debt,
                "accrued_interest": accrued,
                "lp_value": lp_value,
                "fees_earned": fees_earned,
                "btc_quantity": btc_qty,
                "health_factor": None if hf == float("inf") else hf,
                "ltv": current_ltv(debt, coll),
                "in_range": in_range(vol_price, lower, upper),
                "equity": equity,
                "risk_level": risk_level(hf),
            }
        )

    last = df.iloc[-1]
    last_vol = _volatile_price(last, config.pool_pair)
    last_btc = float(last["btc_close"])
    eligible = eligible_net_profit(fees_earned, accrued, gas_costs + swap_costs + config.gas_exit_usd)
    fee_info = compute_platform_fee(
        config.platform_fee_model,  # type: ignore[arg-type]
        config.platform_fee_pct,
        fees_earned,
        eligible,
        config.platform_fixed_fee,
    )
    exit_result = simulate_exit(
        liquidity=liquidity,
        price=last_vol,
        price_lower=lower,
        price_upper=upper,
        fees_token0=0.0,
        fees_token1=max(0.0, cash_fees),
        leftover_token0=leftover0,
        leftover_usdc=leftover_usdc,
        principal=principal,
        accrued_interest=accrued,
        swap_fee_rate=config.swap_fee_rate,
        pool_fee_tier=config.fee_tier,
        gas_exit_usd=config.gas_exit_usd,
        platform_fee=float(fee_info["platform_fee"]),
    )
    il = concentrated_impermanent_loss(
        liquidity,
        deposited_token0,
        deposited_token1,
        start_vol,
        last_vol,
        lower,
        upper,
    )
    end_coll = collateral_value(btc_qty, last_btc)
    released = bool(exit_result["collateral_released"])
    remaining_debt = float(exit_result["remaining_debt"])
    cash_back = float(exit_result["cash_returned_to_user"])
    end_equity = (end_coll if released else 0.0) + cash_back
    if not released:
        # Collateral still locked; equity includes collateral minus remaining debt plus any unpaid shortfall context.
        end_equity = end_coll + cash_back - remaining_debt
    # Exit gas and the platform fee are already removed from exit proceeds.
    # Entry gas is paid separately and must also reduce the final wallet result.
    end_equity -= gas_costs

    pnl = compute_profit_loss(
        initial_collateral_value=initial_collateral,
        current_collateral_value=end_coll,
        btc_quantity=btc_qty,
        borrowed_principal=principal,
        remaining_principal=principal,
        accrued_interest=accrued,
        lp_principal_value=float(exit_result["unrealized_lp_value_before_exit"]),
        fees_earned=max(0.0, cash_fees),
        leftover_usdc=leftover_usdc,
        leftover_volatile_value=leftover0 * last_vol,
        gas_costs=gas_costs + config.gas_exit_usd,
        swap_costs=swap_costs + float(exit_result["conversion"]["swap_cost"]),  # type: ignore[index]
        platform_fee_model=config.platform_fee_model,
        platform_fee_pct=config.platform_fee_pct,
        platform_fixed_fee=config.platform_fixed_fee,
        realized=True,
        debt_repaid=float(exit_result["repayment_amount"]),
    )
    pnl["gross_lp_income"] = fees_earned
    pnl["fees_earned"] = fees_earned

    start_equity = initial_collateral
    total_return = (end_equity / start_equity) - 1.0 if start_equity else 0.0
    daily_rets = pd.Series(equity_path).pct_change().dropna().tolist()
    last_liq = (
        liquidation_snapshot(
            btc_qty, last_btc, principal + accrued, config.liquidation_threshold, config.liquidation_bonus
        )
        if btc_qty > 0
        else {
            "btc_quantity": 0.0,
            "health_factor": 0.0,
            "risk_level": "Liquidation Zone",
            "liquidatable": True,
            "alert": True,
        }
    )

    warnings = []
    if "SIMULATED" in fee_labels or not fee_labels:
        warnings.append(
            "LP fee income is SIMULATED or estimated. It is not presented as actual historical Uniswap earnings."
        )
    if df.iloc[0]["bar_date"] < UNISWAP_V3_LAUNCH:
        warnings.append(
            "Selected window starts before Uniswap V3 launch (2021-05-05). "
            "No fabricated Uniswap V3 history is used for earlier dates."
        )
    if "ASSUMED" in apy_labels or not config.use_historical_apy:
        warnings.append("Aave borrow APY includes ASSUMED or simulated rates.")
    if strategy == "LOOP":
        warnings.append("LOOP is a simulation only. No automated live borrowing is executed.")

    return {
        "strategy": strategy,
        "label": "BACKTEST",
        "price_source": frame.price_source,
        "price_label": frame.price_label,
        "aave_rate_label": frame.aave_label if config.use_historical_apy else "ASSUMED",
        "lp_income_labels": sorted(fee_labels) or ["SIMULATED"],
        "warnings": warnings,
        "config": config.__dict__,
        "borrow": borrow_info,
        "initial_lp": lp,
        "start_equity": start_equity,
        "end_equity": end_equity,
        "total_return": total_return,
        "annualized_return": annualize_return(total_return, max(1, len(df) - 1)),
        "max_drawdown": max_drawdown(equity_path),
        "sharpe": sharpe_ratio(daily_rets),
        "liquidation_events": liquidations,
        "net_profit_loss": end_equity - start_equity,
        "fees_earned": fees_earned,
        "cash_fees_remaining": max(0.0, cash_fees),
        "accrued_interest": accrued,
        "principal": principal,
        "final_btc_quantity": btc_qty,
        "btc_bought": btc_bought,
        "btc_liquidated": btc_liquidated,
        "final_btc_after_loan": (
            btc_qty + (cash_back / last_btc if released and last_btc else 0.0)
        ),
        "loan_cleared": released,
        "pnl": pnl,
        "exit": exit_result,
        "impermanent_loss": il,
        "final_liquidation": last_liq,
        "loops_done": loops_done if strategy == "LOOP" else 1,
        "curve": curve,
        "profitable_days": int(sum(1 for p in equity_path if p > start_equity)),
        "loss_days": int(sum(1 for p in equity_path if p < start_equity)),
    }


def run_backtest(frame: MarketFrame, config: BacktestConfig) -> dict[str, Any]:
    _prepare_lookups(frame)
    df = _slice_market(frame, config)
    regimes = classify_regimes(df.set_index("bar_date")["btc_close"])
    if config.strategy == "HOLD":
        result = run_hold(df, config)
    else:
        result = run_levered_strategy(df, frame, config, config.strategy)
    result["window"] = {
        "start": str(df.iloc[0]["bar_date"]),
        "end": str(df.iloc[-1]["bar_date"]),
        "days": int(len(df) - 1),
        "bars": int(len(df)),
    }
    result["regimes"] = {
        "counts": regimes["regime"].value_counts().to_dict(),
        "high_volatility_days": int(regimes["high_volatility"].sum()),
        "crash_days": int(regimes["crash"].sum()),
        "recovery_days": int(regimes["recovery"].sum()),
    }
    result["price_coverage"] = {
        "source": frame.price_source,
        "label": frame.price_label,
        "rows": int(len(frame.bars)),
    }
    return result


def run_strategy_comparison(frame: MarketFrame, config: BacktestConfig) -> dict[str, Any]:
    results = {}
    for strategy in ("HOLD", "SINGLE", "REINVEST", "LOOP"):
        cfg = BacktestConfig(**{**config.__dict__, "strategy": strategy})
        results[strategy] = run_backtest(frame, cfg)

    hold_end = results["HOLD"]["end_equity"]
    comparison = []
    for name, result in results.items():
        comparison.append(
            {
                "strategy": name,
                "end_equity": result["end_equity"],
                "net_profit_loss": result["net_profit_loss"],
                "total_return": result["total_return"],
                "max_drawdown": result["max_drawdown"],
                "sharpe": result["sharpe"],
                "liquidation_events": result["liquidation_events"],
                "vs_hold": result["end_equity"] - hold_end,
            }
        )
    ranked = sorted(comparison, key=lambda r: r["end_equity"], reverse=True)
    return {
        "strategies": results,
        "comparison": comparison,
        "best": ranked[0],
        "worst": ranked[-1],
        "benchmark": "HOLD",
        "note": "Every strategy is compared with HOLD using the same historical BTC path.",
    }
