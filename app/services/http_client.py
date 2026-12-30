"""HTTP helper with retries, timeouts, and rate-limit handling."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)


class DataFetchError(RuntimeError):
    pass


def get_json(url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> Any:
    settings = get_settings()
    last_error: Exception | None = None
    merged_headers = {"User-Agent": "BitHeirSimulator/1.0", "Accept": "application/json"}
    if headers:
        merged_headers.update(headers)

    for attempt in range(settings.http_retry_count):
        try:
            with httpx.Client(timeout=settings.request_timeout_seconds, follow_redirects=True) as client:
                response = client.get(url, params=params, headers=merged_headers)
                if response.status_code == 429:
                    sleep_for = settings.http_retry_backoff_seconds * (attempt + 2)
                    logger.warning("Rate limited by %s; sleeping %.1fs", url, sleep_for)
                    time.sleep(sleep_for)
                    continue
                response.raise_for_status()
                return response.json()
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            time.sleep(settings.http_retry_backoff_seconds * (attempt + 1))
    raise DataFetchError(f"Failed to fetch {url}: {last_error}")


def post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
    settings = get_settings()
    last_error: Exception | None = None
    merged_headers = {"User-Agent": "BitHeirSimulator/1.0", "Content-Type": "application/json"}
    if headers:
        merged_headers.update(headers)
    for attempt in range(settings.http_retry_count):
        try:
            with httpx.Client(timeout=settings.request_timeout_seconds, follow_redirects=True) as client:
                response = client.post(url, json=payload, headers=merged_headers)
                if response.status_code == 429:
                    time.sleep(settings.http_retry_backoff_seconds * (attempt + 2))
                    continue
                response.raise_for_status()
                return response.json()
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            time.sleep(settings.http_retry_backoff_seconds * (attempt + 1))
    raise DataFetchError(f"Failed to POST {url}: {last_error}")
