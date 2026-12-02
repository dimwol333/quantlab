"""Economic and earnings calendars from Finnhub.

The economic calendar endpoint may require a paid plan; a 401/403 response
makes the adapter report itself unavailable and the next configured provider
is used. The API key is sent in the ``X-Finnhub-Token`` header, never in URLs.
"""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.enums import EarningsHour, ImpactLevel
from app.core.hashing import sha256_of
from app.core.timeutil import NEW_YORK
from app.providers.base import (
    EarningsCalendarProvider,
    EarningsEventRecord,
    EconomicCalendarProvider,
    EconomicEventRecord,
    ProviderRequestError,
    ProviderUnavailableError,
)
from app.providers.http import HttpClient, HttpStatusError
from app.providers.registry import register_provider

BASE = "https://finnhub.io/api/v1"

COUNTRY_CURRENCY = {
    "US": "USD",
    "EU": "EUR",
    "EMU": "EUR",
    "DE": "EUR",
    "FR": "EUR",
    "IT": "EUR",
    "ES": "EUR",
    "NL": "EUR",
    "IE": "EUR",
    "PT": "EUR",
    "AT": "EUR",
    "BE": "EUR",
    "FI": "EUR",
    "GR": "EUR",
    "GB": "GBP",
    "UK": "GBP",
    "JP": "JPY",
    "AU": "AUD",
    "NZ": "NZD",
    "CA": "CAD",
    "CH": "CHF",
    "CN": "CNY",
    "SE": "SEK",
    "NO": "NOK",
}

_IMPACT = {"low": ImpactLevel.LOW, "medium": ImpactLevel.MEDIUM, "high": ImpactLevel.HIGH}

# Earnings release time is approximate; published_at errs late (point-in-time safe).
_HOUR_TIME = {
    EarningsHour.BMO: time(8, 0),
    EarningsHour.AMC: time(16, 30),
    EarningsHour.DMH: time(12, 0),
    EarningsHour.UNKNOWN: time(0, 0),
}


def _num(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        out = Decimal(str(value))
    except InvalidOperation:
        return None
    return out if out.is_finite() else None


def parse_economic(payload: dict[str, Any], source: str) -> list[EconomicEventRecord]:
    out: list[EconomicEventRecord] = []
    for item in payload.get("economicCalendar", []) or []:
        scheduled = datetime.fromisoformat(f"{item['time']}+00:00")
        country = str(item.get("country") or "").upper()
        actual = _num(item.get("actual"))
        out.append(
            EconomicEventRecord(
                source=source,
                external_id=sha256_of([country, item["event"], item["time"]])[:32],
                event_name=str(item["event"])[:200],
                country=country[:8],
                currency=COUNTRY_CURRENCY.get(country),
                impact=_IMPACT.get(str(item.get("impact", "")).lower(), ImpactLevel.LOW),
                scheduled_at=scheduled,
                actual=actual,
                forecast=_num(item.get("estimate")),
                previous=_num(item.get("prev")),
                unit=(item.get("unit") or None),
                published_at=scheduled if actual is not None else None,
            )
        )
    return out


def parse_earnings(
    payload: dict[str, Any], source: str, tickers: set[str]
) -> list[EarningsEventRecord]:
    out: list[EarningsEventRecord] = []
    for item in payload.get("earningsCalendar", []) or []:
        ticker = str(item.get("symbol", "")).upper()
        if ticker not in tickers:
            continue
        day = date.fromisoformat(item["date"])
        try:
            hour = EarningsHour(str(item.get("hour") or "").upper())
        except ValueError:
            hour = EarningsHour.UNKNOWN
        scheduled = datetime.combine(day, _HOUR_TIME[hour], tzinfo=NEW_YORK)
        eps_actual = _num(item.get("epsActual"))
        rev_actual = _num(item.get("revenueActual"))
        published = None
        if eps_actual is not None or rev_actual is not None:
            published = (
                datetime.combine(day, time(23, 59, 59), tzinfo=NEW_YORK)
                if hour is EarningsHour.UNKNOWN
                else scheduled
            )
        out.append(
            EarningsEventRecord(
                source=source,
                ticker=ticker,
                report_date=day,
                hour=hour,
                scheduled_at=scheduled,
                fiscal_year=item.get("year"),
                fiscal_quarter=item.get("quarter"),
                eps_estimate=_num(item.get("epsEstimate")),
                eps_actual=eps_actual,
                revenue_estimate=_num(item.get("revenueEstimate")),
                revenue_actual=rev_actual,
                published_at=published,
            )
        )
    return out


async def _finnhub_get(
    name: str, http: HttpClient, path: str, params: dict[str, str], token: str
) -> Any:
    try:
        return await http.get_json(
            f"{BASE}{path}", params=params, headers={"X-Finnhub-Token": token}
        )
    except HttpStatusError as exc:
        if exc.status_code in (401, 403):
            raise ProviderUnavailableError(
                f"{name}: access denied (plan may not include this endpoint)"
            ) from exc
        raise ProviderRequestError(f"{name}: HTTP {exc.status_code}") from exc


@register_provider
class FinnhubEconomicCalendar(EconomicCalendarProvider):
    name = "finnhub_economic"
    required_secrets = ("finnhub_api_key",)

    async def fetch_economic_events(self, start: date, end: date) -> list[EconomicEventRecord]:
        payload = await _finnhub_get(
            self.name,
            self.http,
            "/calendar/economic",
            {"from": start.isoformat(), "to": end.isoformat()},
            self._secret("finnhub_api_key"),
        )
        return parse_economic(payload, self.name)


@register_provider
class FinnhubEarningsCalendar(EarningsCalendarProvider):
    name = "finnhub_earnings"
    required_secrets = ("finnhub_api_key",)

    async def fetch_earnings(
        self, start: date, end: date, tickers: list[str]
    ) -> list[EarningsEventRecord]:
        payload = await _finnhub_get(
            self.name,
            self.http,
            "/calendar/earnings",
            {"from": start.isoformat(), "to": end.isoformat()},
            self._secret("finnhub_api_key"),
        )
        return parse_earnings(payload, self.name, set(tickers))
