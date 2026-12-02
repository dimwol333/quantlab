"""Shared async HTTP client with bounded retries.

Never logs query strings or headers: several providers pass API keys there.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from app.core.config import HttpConfig

logger = logging.getLogger(__name__)
# httpx logs full request URLs (including api keys in query strings) at INFO.
logging.getLogger("httpx").setLevel(logging.WARNING)

_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class HttpStatusError(Exception):
    def __init__(self, status_code: int, url: str, body: str) -> None:
        super().__init__(f"HTTP {status_code} from {url}: {body[:200]}")
        self.status_code = status_code


class HttpClient:
    def __init__(self, cfg: HttpConfig, client: httpx.AsyncClient | None = None) -> None:
        self._cfg = cfg
        self._client = client or httpx.AsyncClient(timeout=cfg.timeout_seconds)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        """GET ``url`` and return the body as text (same retry policy as get_json)."""
        response = await self._get(url, params=params, headers=headers)
        return response.text

    async def get_json(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """GET ``url`` and decode JSON. Retries transport errors, 429 and 5xx."""
        response = await self._get(url, params=params, headers=headers)
        return response.json()

    async def _get(
        self, url: str, *, params: dict[str, str] | None, headers: dict[str, str] | None
    ) -> httpx.Response:
        attempt = 0
        while True:
            try:
                response = await self._client.get(url, params=params, headers=headers)
            except httpx.TransportError as exc:
                if attempt >= self._cfg.max_retries:
                    raise HttpStatusError(0, url, f"transport error: {type(exc).__name__}") from exc
            else:
                if response.status_code < 400:
                    return response
                if response.status_code not in _RETRY_STATUS or attempt >= self._cfg.max_retries:
                    raise HttpStatusError(response.status_code, url, response.text)
            attempt += 1
            delay = self._cfg.backoff_seconds * (2 ** (attempt - 1))
            logger.warning("retrying GET %s (attempt %d) in %.1fs", url, attempt, delay)
            await asyncio.sleep(delay)
