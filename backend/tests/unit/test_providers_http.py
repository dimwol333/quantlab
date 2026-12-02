"""HTTP-based adapters, tested with respx (no network)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
import respx
from pydantic import SecretStr

from app.core.config import HttpConfig, Settings, YamlConfig, get_settings, get_yaml_config
from app.core.enums import AssetClass, EarningsHour, ImpactLevel, Timeframe
from app.providers.adapters import oanda_fx
from app.providers.adapters.alphavantage_fx import AlphaVantageFxProvider, parse_fx_daily
from app.providers.adapters.finnhub_calendars import (
    FinnhubEarningsCalendar,
    FinnhubEconomicCalendar,
    parse_earnings,
    parse_economic,
)
from app.providers.adapters.fred_release_calendar import FredReleaseCalendar, parse_release_dates
from app.providers.adapters.oanda_fx import OandaFxProvider, parse_oanda_time
from app.providers.base import ProviderRequestError, ProviderUnavailableError
from app.providers.http import HttpClient, HttpStatusError


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def keyed_settings() -> Settings:
    return get_settings().model_copy(
        update={
            "oanda_api_token": SecretStr("tok"),
            "alphavantage_api_key": SecretStr("av"),
            "finnhub_api_key": SecretStr("fh"),
            "fred_api_key": SecretStr("fr"),
        }
    )


@pytest.fixture
async def http() -> AsyncIterator[HttpClient]:
    client = HttpClient(HttpConfig(timeout_seconds=5, max_retries=1, backoff_seconds=0))
    yield client
    await client.aclose()


@pytest.fixture
def cfg() -> YamlConfig:
    return get_yaml_config()


# ----------------------------------------------------------------- http client


@respx.mock
async def test_http_retries_then_succeeds(http: HttpClient) -> None:
    route = respx.get("https://x.test/a").mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json={"ok": 1})]
    )
    assert await http.get_json("https://x.test/a") == {"ok": 1}
    assert route.call_count == 2


@respx.mock
async def test_http_gives_up_and_raises(http: HttpClient) -> None:
    respx.get("https://x.test/b").mock(return_value=httpx.Response(503, text="busy"))
    with pytest.raises(HttpStatusError) as exc:
        await http.get_json("https://x.test/b")
    assert exc.value.status_code == 503


@respx.mock
async def test_http_no_retry_on_404_and_transport_errors(http: HttpClient) -> None:
    route = respx.get("https://x.test/c").mock(return_value=httpx.Response(404))
    with pytest.raises(HttpStatusError):
        await http.get_json("https://x.test/c")
    assert route.call_count == 1
    respx.get("https://x.test/d").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(HttpStatusError, match="transport error"):
        await http.get_json("https://x.test/d")


# ----------------------------------------------------------------- oanda


def _candle(t: str, c: str = "1.1000", complete: bool = True) -> dict[str, object]:
    return {
        "time": t,
        "complete": complete,
        "volume": 42,
        "mid": {"o": "1.0990", "h": "1.1010", "l": "1.0980", "c": c},
    }


def test_oanda_time_parsing() -> None:
    assert parse_oanda_time("2024-01-02T22:00:00.000000000Z") == utc(2024, 1, 2, 22)
    assert parse_oanda_time("2024-01-02T22:00:00Z") == utc(2024, 1, 2, 22)


def test_oanda_disabled_without_token(http: HttpClient, cfg: YamlConfig) -> None:
    status = OandaFxProvider(get_settings(), cfg, http).status()
    assert not status.enabled
    assert status.reason == "missing OANDA_API_TOKEN"


@respx.mock
async def test_oanda_paginates_and_uses_practice_host(
    http: HttpClient, cfg: YamlConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oanda_fx, "PAGE_SIZE", 2)
    route = respx.get("https://api-fxpractice.oanda.com/v3/instruments/EUR_USD/candles").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "candles": [
                        _candle("2024-01-08T00:00:00.000000000Z"),
                        _candle("2024-01-08T01:00:00.000000000Z"),
                    ]
                },
            ),
            httpx.Response(
                200, json={"candles": [_candle("2024-01-08T02:00:00.000000000Z", complete=False)]}
            ),
        ]
    )
    prov = OandaFxProvider(keyed_settings(), cfg, http)
    batch = await prov.fetch_ohlcv(
        "EUR_USD", AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 8, 5)
    )
    assert [b.ts.hour for b in batch.bars] == [0, 1, 2]
    assert batch.bars[0].close == Decimal("1.1000")
    assert batch.bars[0].volume == 42
    assert batch.bars[2].complete is False
    first = route.calls[0].request
    assert first.headers["Authorization"] == "Bearer tok"
    assert first.url.params["granularity"] == "H1"
    assert first.url.params["dailyAlignment"] == "17"
    assert route.calls[1].request.url.params["from"] == "2024-01-08T01:00:01Z"


@respx.mock
async def test_oanda_stops_at_end_and_maps_errors(
    http: HttpClient, cfg: YamlConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oanda_fx, "PAGE_SIZE", 2)
    url = "https://api-fxpractice.oanda.com/v3/instruments/EUR_USD/candles"
    respx.get(url).mock(
        return_value=httpx.Response(
            200,
            json={"candles": [_candle("2024-01-08T00:00:00Z"), _candle("2024-01-08T09:00:00Z")]},
        )
    )
    prov = OandaFxProvider(keyed_settings(), cfg, http)
    batch = await prov.fetch_ohlcv(
        "EUR_USD", AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 8, 5)
    )
    assert [b.ts.hour for b in batch.bars] == [0]
    respx.get(url).mock(return_value=httpx.Response(401, json={"errorMessage": "bad token"}))
    with pytest.raises(ProviderUnavailableError):
        await prov.fetch_ohlcv(
            "EUR_USD", AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 8, 5)
        )
    respx.get(url).mock(return_value=httpx.Response(400, json={"errorMessage": "bad"}))
    with pytest.raises(ProviderRequestError):
        await prov.fetch_ohlcv(
            "EUR_USD", AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 8, 5)
        )


async def test_secret_required_at_call_time(http: HttpClient, cfg: YamlConfig) -> None:
    with pytest.raises(ProviderUnavailableError, match="OANDA_API_TOKEN"):
        await OandaFxProvider(get_settings(), cfg, http).fetch_ohlcv(
            "EUR_USD", AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 9)
        )


# ----------------------------------------------------------------- alpha vantage

AV_OK = {
    "Meta Data": {},
    "Time Series FX (Daily)": {
        "2024-01-09": {
            "1. open": "1.0940",
            "2. high": "1.0960",
            "3. low": "1.0920",
            "4. close": "1.0930",
        },
        "2024-01-08": {
            "1. open": "1.0950",
            "2. high": "1.0970",
            "3. low": "1.0930",
            "4. close": "1.0940",
        },
    },
}


def test_alphavantage_parse() -> None:
    bars = parse_fx_daily(AV_OK)
    assert [b.ts for b in bars] == [utc(2024, 1, 8), utc(2024, 1, 9)]
    assert bars[0].volume is None
    assert bars[0].close == Decimal("1.0940")


@pytest.mark.parametrize(
    ("payload", "exc"),
    [
        ({"Error Message": "Invalid API call"}, ProviderRequestError),
        ({"Note": "rate limit"}, ProviderUnavailableError),
        ({"Information": "premium endpoint"}, ProviderUnavailableError),
        ({"unexpected": 1}, ProviderRequestError),
    ],
)
def test_alphavantage_errors(payload: dict[str, object], exc: type[Exception]) -> None:
    with pytest.raises(exc):
        parse_fx_daily(payload)


@respx.mock
async def test_alphavantage_fetch(http: HttpClient, cfg: YamlConfig) -> None:
    route = respx.get("https://www.alphavantage.co/query").mock(
        return_value=httpx.Response(200, json=AV_OK)
    )
    prov = AlphaVantageFxProvider(keyed_settings(), cfg, http)
    batch = await prov.fetch_ohlcv(
        "EUR_USD", AssetClass.FX, Timeframe.D1, utc(2024, 1, 9), utc(2024, 1, 10)
    )
    assert [b.ts.day for b in batch.bars] == [9]
    assert route.calls[0].request.url.params["from_symbol"] == "EUR"
    assert any("compact" in w for w in batch.warnings)
    respx.get("https://www.alphavantage.co/query").mock(return_value=httpx.Response(500))
    with pytest.raises(ProviderRequestError):
        await prov.fetch_ohlcv(
            "EUR_USD", AssetClass.FX, Timeframe.D1, utc(2024, 1, 9), utc(2024, 1, 10)
        )


# ----------------------------------------------------------------- finnhub

ECON = {
    "economicCalendar": [
        {
            "actual": 3.1,
            "country": "US",
            "estimate": 3.2,
            "event": "CPI YoY",
            "impact": "high",
            "prev": 3.4,
            "time": "2024-01-11 13:30:00",
            "unit": "%",
        },
        {
            "actual": None,
            "country": "JP",
            "estimate": "",
            "event": "BoJ Rate",
            "impact": "weird",
            "prev": "abc",
            "time": "2024-01-23 03:00:00",
            "unit": "",
        },
    ]
}

EARN = {
    "earningsCalendar": [
        {
            "date": "2024-02-01",
            "epsActual": 2.18,
            "epsEstimate": 2.1,
            "hour": "amc",
            "quarter": 1,
            "revenueActual": 119575000000,
            "revenueEstimate": 117900000000,
            "symbol": "AAPL",
            "year": 2024,
        },
        {
            "date": "2024-02-02",
            "epsActual": 1.0,
            "epsEstimate": None,
            "hour": "",
            "quarter": 1,
            "revenueActual": None,
            "revenueEstimate": None,
            "symbol": "MSFT",
            "year": 2024,
        },
        {
            "date": "2024-02-03",
            "epsActual": None,
            "epsEstimate": 1,
            "hour": "bmo",
            "quarter": 1,
            "revenueActual": None,
            "revenueEstimate": None,
            "symbol": "JPM",
            "year": 2024,
        },
        {"date": "2024-02-01", "symbol": "ZZZZ", "hour": "bmo"},
    ]
}


def test_finnhub_parse_economic() -> None:
    cpi, boj = parse_economic(ECON, "finnhub_economic")
    assert cpi.scheduled_at == utc(2024, 1, 11, 13, 30)
    assert cpi.impact is ImpactLevel.HIGH
    assert cpi.currency == "USD"
    assert cpi.actual == Decimal("3.1")
    assert cpi.published_at == cpi.scheduled_at
    assert boj.impact is ImpactLevel.LOW
    assert boj.currency == "JPY"
    assert boj.forecast is None
    assert boj.previous is None
    assert boj.published_at is None
    assert boj.unit is None


def test_finnhub_parse_earnings() -> None:
    aapl, msft, jpm = parse_earnings(EARN, "finnhub_earnings", {"AAPL", "MSFT", "JPM"})
    assert aapl.hour is EarningsHour.AMC
    assert aapl.scheduled_at == utc(2024, 2, 1, 21, 30)
    assert aapl.published_at == aapl.scheduled_at
    assert aapl.revenue_actual == Decimal("119575000000")
    assert msft.hour is EarningsHour.UNKNOWN
    assert msft.scheduled_at == utc(2024, 2, 2, 5)
    assert msft.published_at == utc(2024, 2, 3, 4, 59, 59)  # end of report day, ET
    assert jpm.hour is EarningsHour.BMO
    assert jpm.published_at is None


@respx.mock
async def test_finnhub_fetch_uses_header_token(http: HttpClient, cfg: YamlConfig) -> None:
    econ = respx.get("https://finnhub.io/api/v1/calendar/economic").mock(
        return_value=httpx.Response(200, json=ECON)
    )
    respx.get("https://finnhub.io/api/v1/calendar/earnings").mock(
        return_value=httpx.Response(200, json=EARN)
    )
    events = await FinnhubEconomicCalendar(keyed_settings(), cfg, http).fetch_economic_events(
        date(2024, 1, 1), date(2024, 1, 31)
    )
    assert len(events) == 2
    req = econ.calls[0].request
    assert req.headers["X-Finnhub-Token"] == "fh"
    assert "token" not in req.url.params
    earn = await FinnhubEarningsCalendar(keyed_settings(), cfg, http).fetch_earnings(
        date(2024, 2, 1), date(2024, 2, 3), ["AAPL"]
    )
    assert [e.ticker for e in earn] == ["AAPL"]


@respx.mock
async def test_finnhub_access_denied_and_errors(http: HttpClient, cfg: YamlConfig) -> None:
    url = "https://finnhub.io/api/v1/calendar/economic"
    respx.get(url).mock(return_value=httpx.Response(403, json={"error": "You don't have access"}))
    prov = FinnhubEconomicCalendar(keyed_settings(), cfg, http)
    with pytest.raises(ProviderUnavailableError, match="plan"):
        await prov.fetch_economic_events(date(2024, 1, 1), date(2024, 1, 2))
    respx.get(url).mock(return_value=httpx.Response(422))
    with pytest.raises(ProviderRequestError):
        await prov.fetch_economic_events(date(2024, 1, 1), date(2024, 1, 2))


# ----------------------------------------------------------------- fred

FRED = {
    "release_dates": [
        {"release_id": 10, "release_name": "Consumer Price Index", "date": "2024-01-11"},
        {"release_id": 999, "release_name": "Not configured", "date": "2024-01-11"},
        {"release_id": 50, "release_name": "Employment Situation", "date": "2024-07-05"},
    ]
}


def test_fred_parse_filters_and_times(cfg: YamlConfig) -> None:
    events = parse_release_dates(FRED, cfg.economic_calendar.fred_releases, "fred_release_calendar")
    assert [e.event_name for e in events] == ["Consumer Price Index", "Employment Situation"]
    assert events[0].scheduled_at == utc(2024, 1, 11, 13, 30)  # 08:30 EST
    assert events[1].scheduled_at == utc(2024, 7, 5, 12, 30)  # 08:30 EDT
    assert events[0].impact is ImpactLevel.HIGH
    assert events[0].external_id == "10:2024-01-11"


@respx.mock
async def test_fred_fetch_and_errors(http: HttpClient, cfg: YamlConfig) -> None:
    url = "https://api.stlouisfed.org/fred/releases/dates"
    route = respx.get(url).mock(return_value=httpx.Response(200, json=FRED))
    prov = FredReleaseCalendar(keyed_settings(), cfg, http)
    assert len(await prov.fetch_economic_events(date(2024, 1, 1), date(2024, 12, 31))) == 2
    assert route.calls[0].request.url.params["include_release_dates_with_no_data"] == "true"
    respx.get(url).mock(
        return_value=httpx.Response(400, json={"error_message": "api_key is not registered"})
    )
    with pytest.raises(ProviderUnavailableError):
        await prov.fetch_economic_events(date(2024, 1, 1), date(2024, 1, 2))
    respx.get(url).mock(return_value=httpx.Response(400, json={"error_message": "bad date"}))
    with pytest.raises(ProviderRequestError):
        await prov.fetch_economic_events(date(2024, 1, 1), date(2024, 1, 2))
