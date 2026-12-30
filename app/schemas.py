"""Pydantic request and response models."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class SimulationRequest(BaseModel):
    btc_quantity: float = Field(1.0, gt=0)
    btc_price: float | None = Field(None, gt=0)
    collateral_token: str = "WBTC"
    network: str = "ethereum"
    aave_market: str = "aave-v3-ethereum"
    ltv: float = Field(0.15, ge=0, le=1)
    borrow_amount: float | None = Field(None, ge=0)
    borrow_apy: float = Field(0.05, ge=0, le=2)
    use_historical_apy: bool = False
    duration_days: int = Field(365, ge=1, le=4000)
    interest_method: Literal["simple", "daily_compound", "aave_apr"] = "daily_compound"
    start_date: date | None = None
    end_date: date | None = None
    uniswap_version: str = "v3"
    pool_pair: Literal["ETH/USDC", "WBTC/USDC"] = "ETH/USDC"
    fee_tier: float = Field(0.003, ge=0, le=0.05)
    range_width_pct: float = Field(0.20, gt=0, lt=1)
    lower_price: float | None = Field(None, gt=0)
    upper_price: float | None = Field(None, gt=0)
    eth_allocation_pct: float = Field(0.50, ge=0, le=1)
    swap_fee_rate: float = Field(0.0005, ge=0, le=0.05)
    gas_entry_usd: float = Field(50.0, ge=0)
    gas_exit_usd: float = Field(40.0, ge=0)
    simulated_lp_apr: float = Field(0.08, ge=0, le=2)
    platform_fee_pct: float = Field(0.01, ge=0, le=1)
    platform_fee_model: Literal["gross_lp_income", "net_profit", "fixed", "none"] = "net_profit"
    platform_fixed_fee: float = Field(0.0, ge=0)
    strategy: Literal["HOLD", "SINGLE", "REINVEST", "LOOP"] = "SINGLE"
    reinvest_pct: float = Field(0.50, ge=0, le=1)
    loop_max_iterations: int = Field(3, ge=1, le=10)
    loop_min_health_factor: float = Field(2.0, ge=1)
    loop_max_ltv: float = Field(0.35, ge=0, le=1)
    market_max_ltv: float | None = Field(None, ge=0, le=1)
    liquidation_threshold: float | None = Field(None, ge=0, le=1)


class SnapshotRequest(BaseModel):
    btc_quantity: float = Field(1.0, gt=0)
    btc_price: float = Field(..., gt=0)
    eth_price: float = Field(..., gt=0)
    ltv: float = Field(0.15, ge=0, le=1)
    borrow_amount: float | None = None
    borrow_apy: float = Field(0.05, ge=0)
    duration_days: int = Field(365, ge=0)
    liquidation_threshold: float = Field(0.78, ge=0, le=1)
    market_max_ltv: float = Field(0.73, ge=0, le=1)
    range_width_pct: float = Field(0.20, gt=0, lt=1)
    fee_tier: float = Field(0.003, ge=0)
    platform_fee_pct: float = Field(0.01, ge=0, le=1)
    platform_fee_model: Literal["gross_lp_income", "net_profit", "fixed", "none"] = "net_profit"
    simulated_lp_apr: float = Field(0.08, ge=0)
    gas_entry_usd: float = 50.0
    gas_exit_usd: float = 40.0
    gross_lp_income: float | None = None
    aave_interest: float | None = None
    gas_and_swap_costs: float | None = None


class StressRequest(BaseModel):
    btc_quantity: float = 1.0
    btc_price: float = 100000.0
    eth_price: float = 3500.0
    ltv: float = 0.15
    liquidation_threshold: float = 0.78
    borrow_apy: float = 0.05
    combine: bool = False
    shocks: dict | None = None


class CollectRequest(BaseModel):
    years: int = Field(10, ge=1, le=15)
    force: bool = False


class ScenarioSaveRequest(BaseModel):
    name: str
    description: str = ""
    config: SimulationRequest


class ScenarioLabRequest(BaseModel):
    btc_quantity: float = Field(1.0, gt=0)
    window_days: int = Field(180, ge=30, le=730)
    strategy: Literal["SINGLE", "REINVEST", "LOOP"] = "SINGLE"
