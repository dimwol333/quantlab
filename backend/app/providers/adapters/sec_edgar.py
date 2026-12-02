"""SEC EDGAR XBRL company facts (stock fundamentals).

* ticker to CIK: https://www.sec.gov/files/company_tickers.json
* facts: https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json

The SEC requires a descriptive User-Agent with contact details (SEC_USER_AGENT)
and allows at most 10 requests per second. Company facts carry only the filing
*date*, so ``published_at`` is set to the end of that day in New York, which
can only make data appear later, never earlier.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.timeutil import end_of_day_new_york
from app.providers.base import (
    CompanyFacts,
    FundamentalFactRecord,
    FundamentalsProvider,
    ProviderRequestError,
    ProviderUnavailableError,
)
from app.providers.http import HttpStatusError
from app.providers.registry import register_provider

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"


def parse_ticker_map(payload: dict[str, Any]) -> dict[str, str]:
    """ticker -> zero-padded 10 digit CIK. SEC uses '-' where we may use '.' (BRK.B)."""
    out: dict[str, str] = {}
    for row in payload.values():
        out[str(row["ticker"]).upper()] = f"{int(row['cik_str']):010d}"
    return out


def parse_company_facts(payload: dict[str, Any], concepts: set[str]) -> CompanyFacts:
    records: list[FundamentalFactRecord] = []
    for taxonomy, body in (payload.get("facts") or {}).items():
        for concept, data in body.items():
            qualified = f"{taxonomy}:{concept}"
            if qualified not in concepts:
                continue
            for unit, items in (data.get("units") or {}).items():
                for it in items:
                    try:
                        value = Decimal(str(it["val"]))
                    except (InvalidOperation, KeyError):
                        continue
                    records.append(
                        FundamentalFactRecord(
                            concept=qualified,
                            unit=unit,
                            period_start=date.fromisoformat(it["start"])
                            if it.get("start")
                            else None,
                            period_end=date.fromisoformat(it["end"]),
                            fiscal_year=it.get("fy"),
                            fiscal_period=it.get("fp"),
                            form=str(it.get("form") or ""),
                            value=value,
                            accession=str(it["accn"]),
                            published_at=end_of_day_new_york(date.fromisoformat(it["filed"])),
                        )
                    )
    cik = payload.get("cik")
    return CompanyFacts(
        cik=f"{int(cik):010d}" if cik is not None else "",
        entity_name=payload.get("entityName"),
        facts=records,
    )


@register_provider
class SecEdgarFundamentals(FundamentalsProvider):
    name = "sec_edgar"
    required_secrets = ("sec_user_agent",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._tickers: dict[str, str] | None = None

    def _headers(self) -> dict[str, str]:
        return {"User-Agent": self._secret("sec_user_agent"), "Accept": "application/json"}

    async def _get(self, url: str) -> Any:
        try:
            return await self.http.get_json(url, headers=self._headers())
        except HttpStatusError as exc:
            if exc.status_code == 403:
                raise ProviderUnavailableError(
                    "sec_edgar: request refused (check SEC_USER_AGENT and rate limits)"
                ) from exc
            raise ProviderRequestError(f"sec_edgar: HTTP {exc.status_code}") from exc

    async def cik_for(self, ticker: str) -> str:
        if self._tickers is None:
            self._tickers = parse_ticker_map(await self._get(TICKERS_URL))
        key = ticker.upper()
        cik = self._tickers.get(key) or self._tickers.get(key.replace(".", "-"))
        if cik is None:
            raise ProviderRequestError(f"sec_edgar: no CIK for ticker {ticker}")
        return cik

    async def fetch_company_facts(self, ticker: str, concepts: set[str]) -> CompanyFacts:
        cik = await self.cik_for(ticker)
        facts = parse_company_facts(await self._get(FACTS_URL.format(cik=cik)), concepts)
        return facts.model_copy(update={"cik": cik})
