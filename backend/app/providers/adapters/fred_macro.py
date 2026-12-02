"""Macro series from FRED, with real-time vintages from ALFRED when requested.

With vintages, every revision of every observation is returned
(``output_type=1``) and ``published_at`` = end of the vintage's
``realtime_start`` day (New York). Without vintages (market series such as
yields and policy rates, which are not revised) ``published_at`` =
observation date + ``publication_lag_days``. If FRED refuses a vintage request
(HTTP 400), the adapter falls back to that rule and returns a warning.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.timeutil import end_of_day_new_york
from app.providers.base import (
    MacroBatch,
    MacroObservationRecord,
    MacroProvider,
    ProviderRequestError,
    ProviderUnavailableError,
)
from app.providers.http import HttpStatusError
from app.providers.registry import register_provider

URL = "https://api.stlouisfed.org/fred/series/observations"
PAGE = 100_000
OPEN_END = "9999-12-31"


def parse_observations(
    payload: dict[str, Any], series_id: str, *, vintages: bool, publication_lag_days: int
) -> list[MacroObservationRecord]:
    out: list[MacroObservationRecord] = []
    for row in payload.get("observations", []) or []:
        try:
            value = Decimal(str(row["value"]))
        except InvalidOperation:
            continue  # FRED uses "." for missing values
        if not value.is_finite():
            continue
        obs_date = date.fromisoformat(row["date"])
        if vintages:
            published = end_of_day_new_york(date.fromisoformat(row["realtime_start"]))
            end = row.get("realtime_end")
            vintage_end = (
                None if not end or end == OPEN_END else end_of_day_new_york(date.fromisoformat(end))
            )
        else:
            published = end_of_day_new_york(obs_date + timedelta(days=publication_lag_days))
            vintage_end = None
        out.append(
            MacroObservationRecord(
                series_id=series_id,
                observation_date=obs_date,
                value=value,
                published_at=published,
                vintage_end=vintage_end,
            )
        )
    return out


@register_provider
class FredMacro(MacroProvider):
    name = "fred_macro"
    required_secrets = ("fred_api_key",)

    async def _pages(self, params: dict[str, str]) -> list[dict[str, Any]]:
        pages: list[dict[str, Any]] = []
        offset = 0
        while True:
            payload = await self.http.get_json(URL, params={**params, "offset": str(offset)})
            pages.append(payload)
            count = int(payload.get("count", 0))
            offset += PAGE
            if offset >= count:
                return pages

    async def fetch_series(
        self, series_id: str, observation_start: date, *, vintages: bool, publication_lag_days: int
    ) -> MacroBatch:
        base = {
            "api_key": self._secret("fred_api_key"),
            "file_type": "json",
            "series_id": series_id,
            "observation_start": observation_start.isoformat(),
            "limit": str(PAGE),
            "sort_order": "asc",
        }
        warnings: list[str] = []
        use_vintages = vintages
        try:
            if vintages:
                try:
                    pages = await self._pages(
                        {
                            **base,
                            "realtime_start": "1776-07-04",
                            "realtime_end": OPEN_END,
                            "output_type": "1",
                        }
                    )
                except HttpStatusError as exc:
                    if exc.status_code != 400 or "api_key" in str(exc):
                        raise
                    warnings.append(
                        f"{series_id}: vintages refused by FRED; using current vintage with a "
                        f"{publication_lag_days}-day publication lag"
                    )
                    use_vintages = False
                    pages = await self._pages(base)
            else:
                pages = await self._pages(base)
        except HttpStatusError as exc:
            if exc.status_code in (400, 401, 403) and "api_key" in str(exc):
                raise ProviderUnavailableError("fred: API key rejected") from exc
            raise ProviderRequestError(f"fred {series_id}: HTTP {exc.status_code}") from exc
        obs: list[MacroObservationRecord] = []
        for page in pages:
            obs.extend(
                parse_observations(
                    page,
                    series_id,
                    vintages=use_vintages,
                    publication_lag_days=publication_lag_days,
                )
            )
        return MacroBatch(observations=obs, warnings=warnings)
