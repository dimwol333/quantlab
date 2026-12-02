"""Config, security, symbols, registry, hashing, beat schedule."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import jwt
import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings, YamlConfig, get_settings, get_yaml_config, load_yaml_config
from app.core.enums import AssetClass, Timeframe
from app.core.hashing import canonical_json, sha256_of
from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.core.symbols import parse_symbol
from app.core.timeutil import ensure_utc, isoformat_z, utcnow
from app.providers.base import DataProvider, OHLCVProvider
from app.providers.http import HttpClient
from app.providers.registry import ProviderRegistry, register_provider, registered_names
from app.workers.celery_app import build_beat_schedule, parse_cron
from tests.fakes import fake_config


def test_settings_require_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET", "")
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        Settings()
    monkeypatch.setenv("JWT_SECRET", "x" * 32)
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    with pytest.raises(ValidationError, match="ADMIN_PASSWORD"):
        Settings()


def test_production_rejects_insecure_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("JWT_SECRET", "dev-only-change-me")
    monkeypatch.setenv("ADMIN_PASSWORD", "a-long-and-random-admin-password")
    with pytest.raises(ValidationError, match="insecure"):
        Settings()
    monkeypatch.setenv("JWT_SECRET", "a" * 48)
    assert Settings().app_env == "production"


def test_settings_secret_helper() -> None:
    s = get_settings().model_copy(
        update={"finnhub_api_key": SecretStr("  "), "fred_api_key": SecretStr("k")}
    )
    assert s.secret("finnhub_api_key") is None
    assert s.secret("fred_api_key") == "k"
    assert s.secret("oanda_api_token") is None


def test_yaml_config_loads_and_is_strict(tmp_path: Path) -> None:
    cfg = get_yaml_config()
    assert Timeframe.H4 in cfg.market_data.timeframes
    assert cfg.providers.ohlcv[AssetClass.FX][0] == "oanda"
    for src in get_settings().app_config_dir.glob("*.yaml"):
        (tmp_path / src.name).write_text(src.read_text())
    (tmp_path / "providers.yaml").write_text(
        (tmp_path / "providers.yaml").read_text() + "\nunknown_key: 1\n"
    )
    with pytest.raises(ValidationError):
        load_yaml_config(tmp_path)


def test_password_hashing_and_tokens() -> None:
    h = hash_password("s3cret")
    assert verify_password("s3cret", h)
    assert not verify_password("nope", h)
    assert not verify_password("x", "not-a-bcrypt-hash")
    settings = get_settings()
    token, ttl = create_access_token("admin", settings)
    assert ttl == settings.jwt_expire_minutes * 60
    assert decode_access_token(token, settings) == "admin"
    expired = settings.model_copy(update={"jwt_expire_minutes": -1})
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_access_token(create_access_token("admin", expired)[0], settings)
    wrong_type = jwt.encode(
        {"sub": "admin", "iat": utcnow(), "exp": utcnow() + timedelta(minutes=5), "typ": "refresh"},
        settings.jwt_secret.get_secret_value(),
    )
    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(wrong_type, settings)
    bad_sub = jwt.encode(
        {"sub": 5, "iat": utcnow(), "exp": utcnow() + timedelta(minutes=5), "typ": "access"},
        settings.jwt_secret.get_secret_value(),
    )
    with pytest.raises(jwt.InvalidTokenError):
        decode_access_token(bad_sub, settings)


@pytest.mark.parametrize(
    ("ticker", "asset", "ok"),
    [
        ("EUR_USD", AssetClass.FX, True),
        ("EURUSD", AssetClass.FX, False),
        ("EUR_EUR", AssetClass.FX, False),
        ("AAPL", AssetClass.STOCK, True),
        ("BRK.B", AssetClass.STOCK, True),
        ("aapl", AssetClass.STOCK, False),
        ("EUR_USD", AssetClass.STOCK, False),
    ],
)
def test_symbol_conventions(ticker: str, asset: AssetClass, ok: bool) -> None:
    if ok:
        parsed = parse_symbol(ticker, asset)
        assert parsed.ticker == ticker
        if asset is AssetClass.FX:
            assert (parsed.base_currency, parsed.quote_currency) == tuple(ticker.split("_"))
    else:
        with pytest.raises(ValueError):  # noqa: PT011
            parse_symbol(ticker, asset)


def test_hashing_and_time_helpers() -> None:
    assert canonical_json({"b": 1, "a": 2}) == '{"a":2,"b":1}'
    assert sha256_of({"a": 1}) == sha256_of({"a": 1})
    assert isoformat_z(ensure_utc(utcnow())).endswith("Z")


async def test_registry_statuses_and_ordering() -> None:
    cfg: YamlConfig = get_yaml_config()
    http = HttpClient(cfg.providers.http)
    reg = ProviderRegistry(get_settings(), cfg, http)
    statuses = {s.name: s for s in reg.statuses()}
    assert statuses["yfinance"].enabled
    assert not statuses["oanda"].enabled
    assert "OANDA_API_TOKEN" in (statuses["oanda"].reason or "")
    assert [p.name for p in reg.ohlcv_providers(AssetClass.STOCK, Timeframe.H4)] == ["yfinance"]
    assert reg.ohlcv_providers(AssetClass.FX, Timeframe.H1) == []  # no keys in tests
    assert [p.name for p in reg.ohlcv_providers(AssetClass.FX, Timeframe.D1)] == ["yfinance_fx"]
    assert reg.economic_calendar_providers() == []
    with pytest.raises(KeyError):
        reg.get("nope")
    faked = ProviderRegistry(get_settings(), fake_config(cfg), http)
    assert [p.name for p in faked.ohlcv_providers(AssetClass.FX, Timeframe.D1)] == [
        "fake_fx",
        "fake_fx_daily",
    ]
    assert [p.name for p in faked.ohlcv_providers(AssetClass.FX, Timeframe.H1)] == ["fake_fx"]
    bad = cfg.model_copy(
        update={"providers": cfg.providers.model_copy(update={"economic_calendar": ["yfinance"]})}
    )
    with pytest.raises(TypeError):
        ProviderRegistry(get_settings(), bad, http).economic_calendar_providers()
    await http.aclose()


def test_register_provider_rejects_duplicate_names() -> None:
    assert "oanda" in registered_names()

    class Dup(OHLCVProvider):
        name = "oanda"

    with pytest.raises(ValueError, match="duplicate"):
        register_provider(Dup)  # type: ignore[type-abstract]
    assert issubclass(Dup, DataProvider)


def test_beat_schedule_from_config() -> None:
    sched = build_beat_schedule(get_yaml_config().market_data.schedule, "0 1 * * *")
    assert set(sched) == {
        "ohlcv-1h",
        "ohlcv-4h",
        "ohlcv-1d",
        "calendars",
        "gap-scan",
        "fundamentals",
        "macro",
        "news",
        "pipelines",
    }
    assert sched["ohlcv-4h"]["args"] == ("ohlcv_update_all", {"timeframes": ["4h"]})
    assert parse_cron("5 * * * *").minute == {5}
    with pytest.raises(ValueError, match="5 fields"):
        parse_cron("* * *")
