"""Configuration.

* Secrets and deployment values come from environment variables (``Settings``),
  loaded by pydantic-settings. See ``.env.example``.
* Behavioural configuration (schedules, provider order, universe, thresholds)
  comes from ``config/*.yaml`` (``YamlConfig``).
"""

from __future__ import annotations

import csv
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.enums import AssetClass, ImpactLevel, Timeframe

INSECURE_DEFAULTS = frozenset(
    {"", "change-me", "dev-only-change-me", "dev-only-insecure-jwt-secret-change-me", "admin"}
)
MIN_JWT_SECRET_BYTES = 32  # HS256 key length recommended by RFC 7518 section 3.2


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    app_env: Literal["dev", "test", "production"] = "dev"
    log_level: str = "INFO"
    app_config_dir: Path = Path("/config")
    git_commit: str = "unknown"

    database_url: str = "postgresql+asyncpg://quantlab:quantlab@db:5432/quantlab"
    redis_url: str = "redis://redis:6379/0"

    jwt_secret: SecretStr = SecretStr("")
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60

    admin_username: str = "admin"
    admin_password: SecretStr = SecretStr("")

    # Optional provider credentials. Missing => adapter disabled with a warning.
    oanda_api_token: SecretStr | None = None
    oanda_environment: Literal["practice", "live"] = "practice"
    alphavantage_api_key: SecretStr | None = None
    finnhub_api_key: SecretStr | None = None
    fred_api_key: SecretStr | None = None
    # SEC requires a descriptive User-Agent with contact details for EDGAR APIs,
    # e.g. "QuantLab research you@example.com". Unset => SEC adapter disabled.
    sec_user_agent: SecretStr | None = None
    # Optional: enables the Claude news summariser when config/news.yaml selects it.
    anthropic_api_key: SecretStr | None = None

    @model_validator(mode="after")
    def _require_secrets(self) -> Settings:
        if not self.jwt_secret.get_secret_value():
            raise ValueError("JWT_SECRET must be set")
        if not self.admin_password.get_secret_value():
            raise ValueError("ADMIN_PASSWORD must be set")
        if self.app_env == "production":
            minimum = {"jwt_secret": MIN_JWT_SECRET_BYTES, "admin_password": 16}
            for name, min_len in minimum.items():
                value = getattr(self, name).get_secret_value()
                if value in INSECURE_DEFAULTS or len(value.encode()) < min_len:
                    raise ValueError(f"{name.upper()} is insecure for production")
        return self

    def secret(self, name: str) -> str | None:
        """Return a provider secret value, or None when unset/blank."""
        value = getattr(self, name)
        if value is None:
            return None
        raw = value.get_secret_value() if isinstance(value, SecretStr) else str(value)
        return raw.strip() or None


# --------------------------------------------------------------------------- yaml


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ScheduleConfig(_Strict):
    ohlcv_1h_cron: str
    ohlcv_4h_cron: str
    ohlcv_1d_cron: str
    calendars_cron: str
    gap_scan_cron: str
    fundamentals_cron: str
    macro_cron: str
    news_cron: str


class MarketDataConfig(_Strict):
    timeframes: list[Timeframe]
    backfill_lookback_days: dict[AssetClass, dict[Timeframe, int]]
    incremental_overlap_bars: int = Field(ge=0)
    calendar_lookback_days: int = Field(ge=0)
    calendar_lookahead_days: int = Field(ge=1)
    schedule: ScheduleConfig


class HttpConfig(_Strict):
    timeout_seconds: float = Field(gt=0)
    max_retries: int = Field(ge=0)
    backoff_seconds: float = Field(ge=0)


class ProvidersConfig(_Strict):
    ohlcv: dict[AssetClass, list[str]]
    economic_calendar: list[str]
    earnings_calendar: list[str]
    fundamentals: list[str]
    macro: list[str]
    news: list[str]
    http: HttpConfig
    alphavantage_fx_outputsize: Literal["compact", "full"]


class UniverseEntry(_Strict):
    ticker: str
    asset_class: AssetClass
    name: str | None = None
    exchange: str | None = None
    currency: str | None = None
    sector: str | None = None


class UniverseConfig(_Strict):
    symbols: list[UniverseEntry]


class FredReleaseConfig(_Strict):
    release_id: int
    name: str
    impact: ImpactLevel
    time_et: str = Field(pattern=r"^\d{2}:\d{2}$")
    country: str
    currency: str


class EconomicCalendarConfig(_Strict):
    fred_releases: list[FredReleaseConfig]


class IndicatorParams(_Strict):
    sma_fast: int = Field(ge=2)
    sma_mid: int = Field(ge=2)
    sma_slow: int = Field(ge=2)
    rsi: int = Field(ge=2)
    macd_fast: int = Field(ge=2)
    macd_slow: int = Field(ge=2)
    macd_signal: int = Field(ge=2)
    atr: int = Field(ge=2)
    adx: int = Field(ge=2)
    bb_period: int = Field(ge=2)
    bb_std: float = Field(gt=0)
    vwap_daily_window: int = Field(ge=2)


class SupportResistanceConfig(_Strict):
    cluster_atr_mult: float = Field(gt=0)
    half_life_bars: float = Field(gt=0)
    max_levels: int = Field(ge=1)


class VolatilityConfig(_Strict):
    percentile_lookback: int = Field(ge=20)
    low_percentile: float = Field(gt=0, lt=1)
    high_percentile: float = Field(gt=0, lt=1)


class VolumeConfig(_Strict):
    relative_window: int = Field(ge=2)


class TechnicalWeights(_Strict):
    trend: float = Field(ge=0)
    structure: float = Field(ge=0)
    momentum: float = Field(ge=0)
    volume: float = Field(ge=0)


class TechnicalConfig(_Strict):
    lookback_bars: int = Field(ge=50)
    min_bars: int = Field(ge=30)
    indicators: IndicatorParams
    rsi_overbought: float
    rsi_oversold: float
    adx_trend_threshold: float
    swing_window: int = Field(ge=1)
    support_resistance: SupportResistanceConfig
    volatility: VolatilityConfig
    volume: VolumeConfig
    weights: TechnicalWeights
    bias_threshold: float = Field(gt=0, lt=1)
    gap_penalty_factor: float = Field(ge=0)


class StockFundamentalConfig(_Strict):
    concepts: dict[str, list[str]]
    history_years: int = Field(ge=1)
    relative_margin: float = Field(ge=0)
    stale_filing_days: int = Field(ge=1)
    bias_threshold: float = Field(gt=0, lt=1)


class FxFundamentalConfig(_Strict):
    rate_differential_pp: float = Field(ge=0)
    yield_spread_pp: float = Field(ge=0)
    yield_spread_change_pp: float = Field(ge=0)
    gdp_growth_differential_pp: float = Field(ge=0)
    unemployment_change_differential_pp: float = Field(ge=0)
    stance_lookback_days: int = Field(ge=1)
    spread_change_days: int = Field(ge=1)
    bias_threshold: float = Field(gt=0, lt=1)


class FundamentalConfig(_Strict):
    stocks: StockFundamentalConfig
    fx: FxFundamentalConfig


class MacroSeriesConfig(_Strict):
    series_id: str
    transform: Literal["level", "yoy_pct"]
    vintages: bool
    publication_lag_days: int = Field(ge=0)
    max_age_days: int = Field(ge=1)


MACRO_INDICATORS = ("policy_rate", "cpi_yoy", "gdp_growth", "unemployment", "yield_2y")


class CurrencyMacroConfig(_Strict):
    policy_rate: MacroSeriesConfig | None
    cpi_yoy: MacroSeriesConfig | None
    gdp_growth: MacroSeriesConfig | None
    unemployment: MacroSeriesConfig | None
    yield_2y: MacroSeriesConfig | None

    def series(self) -> dict[str, MacroSeriesConfig]:
        out: dict[str, MacroSeriesConfig] = {}
        for name in MACRO_INDICATORS:
            cfg = getattr(self, name)
            if cfg is not None:
                out[name] = cfg
        return out


class MacroConfig(_Strict):
    observation_start: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    currencies: dict[str, CurrencyMacroConfig]

    def all_series(self) -> dict[str, MacroSeriesConfig]:
        """Unique series by id."""
        out: dict[str, MacroSeriesConfig] = {}
        for cur in self.currencies.values():
            for cfg in cur.series().values():
                out[cfg.series_id] = cfg
        return out


class RssFeedConfig(_Strict):
    name: str
    url: str
    publisher: str
    category: str


class TickerFeedConfig(_Strict):
    name: str
    url_template: str = Field(description="Must contain {ticker}")
    publisher: str


class DedupConfig(_Strict):
    similarity_threshold: float = Field(gt=0, le=1)
    window_hours: int = Field(ge=1)
    shingle_size: int = Field(ge=1)


class SentimentModelConfig(_Strict):
    model_dir: Path
    max_length: int = Field(ge=8, le=512)
    batch_size: int = Field(ge=1)


class SummarizerConfig(_Strict):
    kind: Literal["extractive", "anthropic"]
    max_chars: int = Field(ge=80)
    anthropic_model: str
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"]
    anthropic_max_tokens: int = Field(ge=256)


class ImpactConfig(_Strict):
    high_keywords: list[str]
    medium_keywords: list[str]


class AggregationConfig(_Strict):
    window_hours: int = Field(ge=1)
    half_life_hours: float = Field(gt=0)
    impact_weights: dict[ImpactLevel, float]
    bias_threshold: float = Field(gt=0, lt=1)
    coverage_scale: float = Field(gt=0)
    max_items_in_output: int = Field(ge=1)


class NewsConfig(_Strict):
    lookback_hours: int = Field(ge=1)
    http_user_agent: str
    rss_feeds: list[RssFeedConfig]
    ticker_feeds: list[TickerFeedConfig]
    dedup: DedupConfig
    sentiment: SentimentModelConfig
    summarizer: SummarizerConfig
    impact: ImpactConfig
    currency_keywords: dict[str, list[str]]
    aggregation: AggregationConfig


class CorrelationConfig(_Strict):
    lookback_days: int = Field(ge=10)
    min_observations: int = Field(ge=5)
    threshold: float = Field(gt=0, le=1)
    max_correlated_risk: float = Field(gt=0)


class UnitRule(_Strict):
    step: int = Field(ge=1)
    min: int = Field(ge=1)


class MetalSpec(_Strict):
    """Conventions for a precious metal quoted like an FX pair (e.g. XAU_USD)."""

    pip: float = Field(gt=0, description="price increment counted as one pip")
    contract_size: int = Field(ge=1, description="units (troy ounces) per standard lot")
    units: UnitRule
    spread_pips: float = Field(ge=0)
    slippage_pips: float = Field(ge=0)


class RiskConfig(_Strict):
    risk_per_trade: float = Field(gt=0, lt=1)
    max_risk_per_trade: float = Field(gt=0, lt=1)
    max_total_open_risk: float = Field(gt=0)
    max_drawdown: float = Field(gt=0, lt=1)
    max_sector_exposure: float = Field(gt=0)
    max_currency_exposure: float = Field(gt=0)
    correlation: CorrelationConfig
    default_atr_multiple: float = Field(gt=0)
    take_profit_r: list[float]
    units: dict[AssetClass, UnitRule]
    metals: dict[str, MetalSpec] = Field(
        default_factory=dict, description="keyed by base, e.g. XAU"
    )


class CostConfig(_Strict):
    spread_bps: float = Field(default=0.0, ge=0)
    slippage_bps: float = Field(default=0.0, ge=0)
    spread_pips: float = Field(default=0.0, ge=0)
    slippage_pips: float = Field(default=0.0, ge=0)
    commission_per_unit: float = Field(ge=0)
    min_commission: float = Field(ge=0)
    swap_long_annual: float = 0.0
    swap_short_annual: float = 0.0


class WalkForwardConfig(_Strict):
    windows: int = Field(ge=2)
    train_fraction: float = Field(gt=0, lt=1)


class MonteCarloConfig(_Strict):
    runs: int = Field(ge=100)
    seed: int


class SensitivityConfig(_Strict):
    shift: float = Field(gt=0, lt=1)
    collapse_ratio: float = Field(gt=0, le=1)


class RejectionConfig(_Strict):
    min_trades_in_sample: int = Field(ge=0)
    min_trades_out_of_sample: int = Field(ge=0)
    min_oos_to_is_sharpe: float
    min_walk_forward_efficiency: float
    min_profitable_window_fraction: float = Field(ge=0, le=1)
    max_mc_drawdown_p95: float = Field(gt=0, le=1)
    min_deflated_sharpe: float = Field(ge=0, le=1)


class BacktestConfig(_Strict):
    initial_equity: float = Field(gt=0)
    account_currency: str = Field(pattern=r"^[A-Z]{3}$")
    holdout_fraction: float = Field(gt=0, lt=1)
    walk_forward: WalkForwardConfig
    optimization_metric: Literal["sharpe", "cagr", "profit_factor"]
    costs: dict[AssetClass, CostConfig]
    monte_carlo: MonteCarloConfig
    sensitivity: SensitivityConfig
    rejection: RejectionConfig
    smt_companions: dict[str, str] = Field(
        default_factory=dict, description="symbol -> correlated symbol for SMT divergence"
    )


class NewsReleaseSeries(_Strict):
    """One recurring scheduled release; dates are local, with an optional own time."""

    name: str
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    time: str = Field(pattern=r"^\d{2}:\d{2}$")
    timezone: str = "America/New_York"
    dates: list[str] = Field(description='"YYYY-MM-DD" or "YYYY-MM-DD HH:MM"')

    def times(self) -> list[datetime]:
        """Release times in UTC."""
        tz = ZoneInfo(self.timezone)
        return [
            datetime.strptime(d if " " in d else f"{d} {self.time}", "%Y-%m-%d %H:%M")
            .replace(tzinfo=tz)
            .astimezone(UTC)
            for d in self.dates
        ]


class NewsCalendarConfig(_Strict):
    """Scheduled high-impact releases used by backtests (config/news_calendar.yaml)."""

    before_minutes: int = Field(ge=0)
    after_minutes: int = Field(ge=0)
    coverage_start: date
    coverage_end: date
    releases: list[NewsReleaseSeries]
    events_file: str | None = None
    events_complete_until: date | None = None
    events: list[datetime] = Field(default=[], repr=False, description="All red-folder times")

    @model_validator(mode="after")
    def _check(self) -> NewsCalendarConfig:
        for r in self.releases:
            days = [d[:10] for d in r.dates]
            if days != sorted(set(days)):
                raise ValueError(f"{r.name}: dates must be ascending and unique")
            r.times()  # raises on a malformed date
        return self

    def times_for(self, currencies: set[str]) -> list[datetime]:
        """The main releases (``releases``) of these currencies."""
        return sorted({t for r in self.releases if r.currency in currencies for t in r.times()})

    def all_times(self) -> list[datetime]:
        """Every red-folder event of every currency, and the main releases."""
        return sorted({*self.events, *(t for r in self.releases for t in r.times())})


class BootstrapConfig(_Strict):
    window: int = Field(ge=50)
    paths: int = Field(ge=100)
    seed: int


class GarchConfig(_Strict):
    window: int = Field(ge=100)


class EvaluationConfig(_Strict):
    origins: int = Field(ge=1)
    min_train_bars: int = Field(ge=50)


class CalibrationConfig(_Strict):
    bins: int = Field(ge=2)
    max_ece: float = Field(gt=0, lt=1)
    min_origins: int = Field(ge=1)


class ForecastConfig(_Strict):
    horizon_bars: int = Field(ge=1)
    neutral_atr_multiple: float = Field(gt=0)
    lookback_bars: int = Field(ge=100)
    min_history_bars: int = Field(ge=50)
    regime_min_samples: int = Field(ge=5)
    bootstrap: BootstrapConfig
    garch: GarchConfig
    evaluation: EvaluationConfig
    calibration: CalibrationConfig


class DecisionWeights(_Strict):
    technical: float = Field(ge=0)
    strategy: float = Field(ge=0)
    forecast: float = Field(ge=0)
    fundamental: float = Field(ge=0)
    sentiment: float = Field(ge=0)

    @model_validator(mode="after")
    def _sum(self) -> DecisionWeights:
        total = self.technical + self.strategy + self.forecast + self.fundamental + self.sentiment
        if abs(total - 1.0) > 1e-9:
            raise ValueError(f"decision weights must sum to 1, got {total}")
        return self


class EventWindow(_Strict):
    before: float = Field(ge=0)
    after: float = Field(ge=0)


class DecisionConfig(_Strict):
    weights: DecisionWeights
    action_threshold: float = Field(gt=0, le=1)
    watchlist_threshold: float = Field(gt=0, le=1)
    min_risk_reward: float = Field(gt=0)
    max_signal_age_bars: int = Field(ge=0)
    event_window_hours: EventWindow
    stale_data_hours: dict[Timeframe, float]
    max_output_age_hours: dict[str, float]
    default_equity: float = Field(gt=0)
    default_account_currency: str = Field(pattern=r"^[A-Z]{3}$")
    pipeline_timeframe: Timeframe
    pipeline_cron: str
    disclaimer: str


class YamlConfig(_Strict):
    market_data: MarketDataConfig
    providers: ProvidersConfig
    universe: UniverseConfig
    economic_calendar: EconomicCalendarConfig
    technical: TechnicalConfig
    fundamental: FundamentalConfig
    macro: MacroConfig
    news: NewsConfig
    risk: RiskConfig
    backtest: BacktestConfig
    news_calendar: NewsCalendarConfig
    forecast: ForecastConfig
    decision: DecisionConfig


def _read_yaml(path: Path) -> object:
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _read_news_calendar(config_dir: Path) -> object:
    """news_calendar.yaml plus the event times of its ``events_file`` (time_utc,currencies)."""
    cal = _read_yaml(config_dir / "news_calendar.yaml")
    if isinstance(cal, dict) and cal.get("events_file"):
        with (config_dir / cal["events_file"]).open("r", encoding="utf-8", newline="") as fh:
            cal["events"] = [
                datetime.strptime(row["time_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
                for row in csv.DictReader(fh)
            ]
    return cal


def load_yaml_config(config_dir: Path) -> YamlConfig:
    return YamlConfig.model_validate(
        {
            "market_data": _read_yaml(config_dir / "market_data.yaml"),
            "providers": _read_yaml(config_dir / "providers.yaml"),
            "universe": _read_yaml(config_dir / "symbols.yaml"),
            "economic_calendar": _read_yaml(config_dir / "economic_calendar.yaml"),
            "technical": _read_yaml(config_dir / "technical.yaml"),
            "fundamental": _read_yaml(config_dir / "fundamental.yaml"),
            "macro": _read_yaml(config_dir / "macro.yaml"),
            "news": _read_yaml(config_dir / "news.yaml"),
            "risk": _read_yaml(config_dir / "risk.yaml"),
            "backtest": _read_yaml(config_dir / "backtest.yaml"),
            "news_calendar": _read_news_calendar(config_dir),
            "forecast": _read_yaml(config_dir / "forecast.yaml"),
            "decision": _read_yaml(config_dir / "decision.yaml"),
        }
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


@lru_cache(maxsize=1)
def get_yaml_config() -> YamlConfig:
    return load_yaml_config(get_settings().app_config_dir)
