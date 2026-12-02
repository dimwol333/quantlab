"""US economic release calendar from FRED release dates.

FRED provides dates only; time of day and impact come from
``config/economic_calendar.yaml``. Only configured release IDs are kept.
FRED requires the key as a query parameter; it is never logged.
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

from app.core.config import FredReleaseConfig
from app.core.timeutil import NEW_YORK
from app.providers.base import (
    EconomicCalendarProvider,
    EconomicEventRecord,
    ProviderRequestError,
    ProviderUnavailableError,
)
from app.providers.http import HttpStatusError
from app.providers.registry import register_provider

URL = "https://api.stlouisfed.org/fred/releases/dates"


def parse_release_dates(
    payload: dict[str, Any], releases: list[FredReleaseConfig], source: str
) -> list[EconomicEventRecord]:
    by_id = {r.release_id: r for r in releases}
    out: list[EconomicEventRecord] = []
    for item in payload.get("release_dates", []) or []:
        cfg = by_id.get(int(item["release_id"]))
        if cfg is None:
            continue
        day = date.fromisoformat(item["date"])
        hh, mm = (int(x) for x in cfg.time_et.split(":"))
        out.append(
            EconomicEventRecord(
                source=source,
                external_id=f"{cfg.release_id}:{day.isoformat()}",
                event_name=str(item.get("release_name") or cfg.name)[:200],
                country=cfg.country,
                currency=cfg.currency,
                impact=cfg.impact,
                scheduled_at=datetime.combine(day, time(hh, mm), tzinfo=NEW_YORK),
            )
        )
    return out


@register_provider
class FredReleaseCalendar(EconomicCalendarProvider):
    name = "fred_release_calendar"
    required_secrets = ("fred_api_key",)

    async def fetch_economic_events(self, start: date, end: date) -> list[EconomicEventRecord]:
        params = {
            "api_key": self._secret("fred_api_key"),
            "file_type": "json",
            "realtime_start": start.isoformat(),
            "realtime_end": end.isoformat(),
            "include_release_dates_with_no_data": "true",
            "sort_order": "asc",
            "limit": "1000",
        }
        try:
            payload = await self.http.get_json(URL, params=params)
        except HttpStatusError as exc:
            if exc.status_code in (400, 401, 403) and "api_key" in str(exc):
                raise ProviderUnavailableError("fred: API key rejected") from exc
            raise ProviderRequestError(f"fred: HTTP {exc.status_code}") from exc
        return parse_release_dates(payload, self.config.economic_calendar.fred_releases, self.name)
