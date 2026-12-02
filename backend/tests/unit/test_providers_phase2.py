"""SEC EDGAR and FRED macro adapters (respx, no network)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
import respx
from pydantic import SecretStr

from app.core.config import HttpConfig, Settings, get_settings, get_yaml_config
from app.providers.adapters import fred_macro
from app.providers.adapters.fred_macro import FredMacro, parse_observations
from app.providers.adapters.sec_edgar import (
    SecEdgarFundamentals,
    parse_company_facts,
    parse_ticker_map,
)
from app.providers.base import ProviderRequestError, ProviderUnavailableError
from app.providers.http import HttpClient

TICKERS = {
    "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
    "1": {"cik_str": 1067983, "ticker": "BRK-B", "title": "Berkshire"},
}
FACTS = {
    "cik": 320193,
    "entityName": "Apple Inc.",
    "facts": {
        "dei": {
            "EntityCommonStockSharesOutstanding": {
                "units": {
                    "shares": [
                        {
                            "end": "2023-10-20",
                            "val": 15552752000,
                            "accn": "0000320193-23-000106",
                            "fy": 2023,
                            "fp": "FY",
                            "form": "10-K",
                            "filed": "2023-11-03",
                        }
                    ]
                }
            }
        },
        "us-gaap": {
            "Revenues": {
                "units": {
                    "USD": [
                        {
                            "start": "2022-09-25",
                            "end": "2023-09-30",
                            "val": 383285000000,
                            "accn": "0000320193-23-000106",
                            "fy": 2023,
                            "fp": "FY",
                            "form": "10-K",
                            "filed": "2023-11-03",
                            "frame": "CY2023",
                        },
                        {
                            "start": "2022-09-25",
                            "end": "2023-09-30",
                            "val": "bad",
                            "accn": "x",
                            "form": "10-K",
                            "filed": "2023-11-03",
                        },
                    ]
                }
            },
            "Unwanted": {
                "units": {
                    "USD": [
                        {
                            "end": "2023-09-30",
                            "val": 1,
                            "accn": "y",
                            "form": "10-K",
                            "filed": "2023-11-03",
                        }
                    ]
                }
            },
        },
    },
}
WANTED = {"us-gaap:Revenues", "dei:EntityCommonStockSharesOutstanding"}


def keyed() -> Settings:
    return get_settings().model_copy(
        update={
            "sec_user_agent": SecretStr("QuantLab tests test@example.invalid"),
            "fred_api_key": SecretStr("fr"),
        }
    )


@pytest.fixture
async def http() -> AsyncIterator[HttpClient]:
    client = HttpClient(HttpConfig(timeout_seconds=5, max_retries=0, backoff_seconds=0))
    yield client
    await client.aclose()


def test_parse_sec() -> None:
    assert parse_ticker_map(TICKERS) == {"AAPL": "0000320193", "BRK-B": "0001067983"}
    cf = parse_company_facts(FACTS, WANTED)
    assert cf.cik == "0000320193"
    assert cf.entity_name == "Apple Inc."
    by = {f.concept: f for f in cf.facts}
    assert set(by) == WANTED
    rev = by["us-gaap:Revenues"]
    assert rev.value == Decimal("383285000000")
    assert rev.period_start == date(2022, 9, 25)
    assert rev.published_at == datetime(2023, 11, 4, 3, 59, 59, tzinfo=UTC)  # 23:59:59 EDT
    assert by["dei:EntityCommonStockSharesOutstanding"].period_start is None
    assert parse_company_facts({}, WANTED).facts == []


@respx.mock
async def test_sec_fetch(http: HttpClient) -> None:
    t = respx.get("https://www.sec.gov/files/company_tickers.json").mock(
        return_value=httpx.Response(200, json=TICKERS)
    )
    f = respx.get("https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json").mock(
        return_value=httpx.Response(200, json=FACTS)
    )
    prov = SecEdgarFundamentals(keyed(), get_yaml_config(), http)
    cf = await prov.fetch_company_facts("aapl", WANTED)
    assert len(cf.facts) == 2
    assert t.calls[0].request.headers["User-Agent"].startswith("QuantLab tests")
    assert f.call_count == 1
    assert await prov.cik_for("BRK.B") == "0001067983"
    assert t.call_count == 1  # map cached
    with pytest.raises(ProviderRequestError, match="no CIK"):
        await prov.cik_for("ZZZZ")
    respx.get("https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json").mock(
        return_value=httpx.Response(403)
    )
    with pytest.raises(ProviderUnavailableError):
        await prov.fetch_company_facts("AAPL", WANTED)
    respx.get("https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json").mock(
        return_value=httpx.Response(404)
    )
    with pytest.raises(ProviderRequestError):
        await prov.fetch_company_facts("AAPL", WANTED)


def test_sec_disabled_without_user_agent(http: HttpClient) -> None:
    st = SecEdgarFundamentals(get_settings(), get_yaml_config(), http).status()
    assert not st.enabled
    assert st.reason == "missing SEC_USER_AGENT"


OBS_V = {
    "count": 3,
    "observations": [
        {
            "realtime_start": "2024-02-13",
            "realtime_end": "2024-03-11",
            "date": "2024-01-01",
            "value": "308.4",
        },
        {
            "realtime_start": "2024-03-12",
            "realtime_end": "9999-12-31",
            "date": "2024-01-01",
            "value": "308.5",
        },
        {
            "realtime_start": "2024-03-12",
            "realtime_end": "9999-12-31",
            "date": "2024-02-01",
            "value": ".",
        },
    ],
}


def test_parse_fred_vintages_and_lag() -> None:
    v = parse_observations(OBS_V, "CPIAUCSL", vintages=True, publication_lag_days=0)
    assert len(v) == 2
    assert v[0].published_at == datetime(2024, 2, 14, 4, 59, 59, tzinfo=UTC)
    assert v[0].vintage_end is not None
    assert v[1].vintage_end is None
    lag = parse_observations(OBS_V, "CPIAUCSL", vintages=False, publication_lag_days=10)
    assert lag[0].published_at == datetime(2024, 1, 12, 4, 59, 59, tzinfo=UTC)


@respx.mock
async def test_fred_fetch_paginates_and_falls_back(
    http: HttpClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fred_macro, "PAGE", 2)
    url = "https://api.stlouisfed.org/fred/series/observations"
    route = respx.get(url).mock(
        side_effect=[
            httpx.Response(200, json={"count": 3, "observations": OBS_V["observations"][:2]}),
            httpx.Response(200, json={"count": 3, "observations": OBS_V["observations"][2:]}),
        ]
    )
    prov = FredMacro(keyed(), get_yaml_config(), http)
    batch = await prov.fetch_series(
        "CPIAUCSL", date(2000, 1, 1), vintages=True, publication_lag_days=5
    )
    assert len(batch.observations) == 2
    assert batch.warnings == []
    assert route.calls[0].request.url.params["output_type"] == "1"
    assert route.calls[1].request.url.params["offset"] == "2"

    respx.get(url).mock(
        side_effect=[
            httpx.Response(400, json={"error_message": "too many vintage dates"}),
            httpx.Response(200, json={"count": 1, "observations": OBS_V["observations"][:1]}),
        ]
    )
    fb = await prov.fetch_series("DGS2", date(2000, 1, 1), vintages=True, publication_lag_days=1)
    assert "vintages refused" in fb.warnings[0]
    assert fb.observations[0].published_at == datetime(2024, 1, 3, 4, 59, 59, tzinfo=UTC)

    respx.get(url).mock(
        return_value=httpx.Response(400, json={"error_message": "api_key not registered"})
    )
    with pytest.raises(ProviderUnavailableError):
        await prov.fetch_series("DGS2", date(2000, 1, 1), vintages=False, publication_lag_days=1)
    respx.get(url).mock(return_value=httpx.Response(500))
    with pytest.raises(ProviderRequestError):
        await prov.fetch_series("DGS2", date(2000, 1, 1), vintages=False, publication_lag_days=1)
