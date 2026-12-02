# Data sources

Every key is optional. A missing key disables that adapter with a warning at
API startup (`data provider X disabled: missing KEY`), and
`GET /api/v1/market-data/providers` shows the reason. A missing key never
causes a crash. Provider order is set in `config/providers.yaml`.

Free-tier terms below were checked on 2026-12-02 using public documentation
and third-party summaries. They change often; re-check before relying on them.

| Adapter | Capability | Key env var | Terms / limits (as checked) | Notes |
|---|---|---|---|---|
| `yfinance` | Stocks OHLCV 1h/4h/1d, splits, dividends | none | Unofficial Yahoo scraper. **Development only.** Yahoo's terms do not grant redistribution or commercial use. Intraday history is limited to about 730 days. | 4h built from 1h. Raw and adjusted prices are rebuilt from split and dividend data (ASSUMPTIONS A-21). |
| `yfinance_fx` | FX OHLCV 1d | none | Same unofficial Yahoo source and terms as above. Default FX source when OANDA is not configured. | Daily only; bars stamped 00:00 UTC of the London date; no volume (A-124). |
| `histdata` (import) | FX/metals 1-minute history -> 1h/4h/1d | none | Free downloads from histdata.com, imported with `app.cli import-csv`; check their terms for your use. Bid prices; EST without daylight saving (UTC-5). | Not live: import newer files to extend a series (A-134). |
| `oanda` | FX OHLCV 1h/4h/1d (mid, tick volume) | `OANDA_API_TOKEN`, `OANDA_ENVIRONMENT=practice` | Free demo (practice) account; the token is generated under "Manage API Access". Host `api-fxpractice.oanda.com`. | Only `GET /v3/instruments/{i}/candles` is called. **No order or trade endpoint is used anywhere.** Paged in 5000-candle requests. |
| `alphavantage_fx` | FX daily OHLC (fallback) | `ALPHAVANTAGE_API_KEY` | Free key widely reported at 25 requests/day and 5/min. `outputsize=full` is premium; free keys get `compact` (latest ~100 points). | Daily only, no volume. `Note`/`Information` responses (rate limit or premium) disable it for that run. |
| `finnhub_economic` | Economic calendar | `FINNHUB_API_KEY` | Free tier 60 calls/min. `/calendar/economic` is reported as **premium**; a 403 makes the adapter step aside for the FRED fallback. | Key is sent in the `X-Finnhub-Token` header, never in URLs. |
| `finnhub_earnings` | Earnings calendar | `FINNHUB_API_KEY` | Tier for `/calendar/earnings` not confirmed by public sources; if denied, it is reported as unavailable. | Filtered to the stock universe. |
| `fred_release_calendar` | US economic release dates | `FRED_API_KEY` | Free API key from the St. Louis Fed. | Dates only; time and impact come from `config/economic_calendar.yaml`. The key goes in the query string (FRED requirement); httpx URL logging is suppressed. |
| `sec_edgar` | Stock fundamentals (XBRL company facts) | `SEC_USER_AGENT` (your app name and contact email) | Free. The SEC requires a descriptive User-Agent and allows at most 10 requests per second. | `company_tickers.json` maps ticker to CIK (cached per process). Only the concepts listed in `config/fundamental.yaml` are stored. |
| `fred_macro` | Macro series per currency | `FRED_API_KEY` | Free key. ALFRED vintages are used for revised series. | Series IDs are in `config/macro.yaml`. Stale or discontinued series are excluded with a warning. |

| `rss` | News: RSS/Atom feeds | none | Feeds are listed in `config/news.yaml`: the Federal Reserve and ECB press feeds, plus Yahoo per-ticker headline feeds (unofficial, development only). Check each publisher's terms. | Stores title, link, publisher, publication time and description (excerpt). |
| `finnhub_news` | News: company news and forex headlines | `FINNHUB_API_KEY` | Free tier 60 calls/min; `/company-news` covers recent history. | Key sent in a header. |

### Local models and LLMs

| Component | Needs | Notes |
|---|---|---|
| FinBERT (ProsusAI/finbert) sentiment | `make finbert` once (downloads from huggingface.co and the PyTorch CPU index) | Runs locally with onnxruntime. Check the model card's licence before commercial use. |
| Claude summariser (optional) | `ANTHROPIC_API_KEY` and `summarizer.kind: anthropic` in `config/news.yaml` | Sends only stored article text to the Anthropic API. Off by default. |

## Adding a provider

1. Subclass `OHLCVProvider`, `EconomicCalendarProvider`,
   `EarningsCalendarProvider`, `FundamentalsProvider`, `MacroProvider` or `NewsProvider` (in
   `app/providers/base.py`). Set `name`,
   `required_secrets`, and for OHLCV also `asset_classes`, `timeframes`,
   `volume_type` and `fx_daily_alignment`.
2. Decorate the class with `@register_provider`, and import its module in
   `app/providers/adapters/__init__.py`.
3. Add its name to `config/providers.yaml`.

## Sources consulted for terms

- [Finnhub economic calendar tier (third-party summary)](https://www.financecalendar.com/?p=2927)
- [Alpha Vantage documentation](https://www.alphavantage.co/documentation/) and [premium page](https://www.alphavantage.co/premium)
- [Alpha Vantage free-tier limits (third-party guide)](https://alphalog.ai/blog/alphavantage-api-complete-guide)
- [OANDA: generating a v20 API token](https://help.oanda.com/us/en/faqs/rest-v20-api-troubleshooting-guide.htm)
- [OANDA v20 instrument endpoints](https://developer.oanda.com/rest-live-v20/instrument-ep)
- [FRED: Bank of England policy rate series (BOERUKM, historical only)](https://fred.stlouisfed.org/series/BOERUKM)
- [FRED: Japan central bank rate (OECD)](https://fred.stlouisfed.org/series/IRSTCB01JPM156N)
