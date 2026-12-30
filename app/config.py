"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "BitHeir Simulator"
    app_version: str = "1.0.0"
    mongodb_uri: str = ""
    mongodb_db: str = "bitheir"
    frontend_origin: str = "http://localhost:5173"

    coingecko_api_key: str = ""
    the_graph_api_key: str = ""
    aave_api_key: str = ""

    yahoo_finance_enabled: bool = True
    binance_enabled: bool = True
    coingecko_enabled: bool = True

    default_network: str = "ethereum"
    default_aave_market: str = "aave-v3-ethereum"

    request_timeout_seconds: float = 30.0
    http_retry_count: int = 3
    http_retry_backoff_seconds: float = 0.6

    # Uniswap V3 Ethereum launched 2021-05-05. Never fabricate earlier pool history.
    uniswap_v3_launch_date: str = "2021-05-05"

    data_dir: Path = BASE_DIR / "data"
    sample_dir: Path = BASE_DIR / "data" / "sample"


@lru_cache
def get_settings() -> Settings:
    return Settings()
