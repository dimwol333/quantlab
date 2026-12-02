from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.agents.market_data.agent import MarketDataAgent
from app.agents.market_data.gaps import detect_gaps
from app.agents.market_data.models import MarketDataInput, MarketDataSnapshot, RawBar
from app.agents.market_data.validation import validate_bar
from app.core.enums import AssetClass, Timeframe, VolumeType
from tests.fakes import make_bars


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def bar(
    ts: datetime, o: str = "10", h: str = "11", low: str = "9", c: str = "10.5", **kw: object
) -> RawBar:
    return RawBar(ts=ts, open=Decimal(o), high=Decimal(h), low=Decimal(low), close=Decimal(c), **kw)  # type: ignore[arg-type]


# ----------------------------------------------------------------- validation


def test_valid_bar_has_no_reasons() -> None:
    assert validate_bar(bar(utc(2024, 1, 2))) == []


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"h": "10.2"}, "high_below_max_open_close"),
        ({"low": "10.4"}, "low_above_min_open_close"),
        ({"o": "0"}, "open_not_positive"),
        ({"c": "-1"}, "close_not_positive"),
        ({"h": "8", "low": "9", "o": "8", "c": "8"}, "high_below_low"),
    ],
)
def test_invalid_ohlc(kw: dict[str, str], reason: str) -> None:
    assert reason in validate_bar(bar(utc(2024, 1, 2), **kw))  # type: ignore[arg-type]


def test_nan_price_rejected_at_model_level() -> None:
    with pytest.raises(ValidationError, match="finite"):
        bar(utc(2024, 1, 2), h="NaN")


def test_volume_and_adjusted_rules() -> None:
    assert "volume_negative" in validate_bar(bar(utc(2024, 1, 2), volume=-1))
    partial = bar(utc(2024, 1, 2), adj_close=Decimal("5"))
    assert validate_bar(partial) == ["adjusted_prices_incomplete"]
    bad_adj = bar(
        utc(2024, 1, 2),
        adj_open=Decimal("5"),
        adj_high=Decimal("4"),
        adj_low=Decimal("3"),
        adj_close=Decimal("5"),
    )
    assert "adj_high_below_max_open_close" in validate_bar(bad_adj)


# ----------------------------------------------------------------- gaps


def test_detect_gaps_groups_consecutive_missing() -> None:
    expected = [utc(2024, 1, 1, h) for h in range(10)]
    present = [expected[i] for i in (0, 1, 4, 5, 7, 9)]
    gaps = detect_gaps(expected, present)
    assert [(g.start.hour, g.end.hour, g.missing_bars) for g in gaps] == [
        (2, 3, 2),
        (6, 6, 1),
        (8, 8, 1),
    ]


def test_detect_gaps_edges() -> None:
    expected = [utc(2024, 1, 1, h) for h in range(5)]
    assert detect_gaps(expected, []) == []
    assert detect_gaps(expected, expected[2:4]) == []  # before first / after last are not gaps
    # last present timestamp off-grid: trailing missing run is still reported
    gaps = detect_gaps(expected, [expected[0], utc(2024, 1, 1, 4, 30)])
    assert gaps[-1].missing_bars == 4


# ----------------------------------------------------------------- agent

AS_OF = utc(2024, 1, 20)
W_START = utc(2024, 1, 8)
W_END = utc(2024, 1, 8, 23)


def _inp(
    asset: AssetClass = AssetClass.FX,
    tf: Timeframe = Timeframe.H1,
    start: datetime = W_START,
    end: datetime = W_END,
    as_of: datetime = AS_OF,
) -> MarketDataInput:
    return MarketDataInput(
        symbol="EUR_USD",
        as_of=as_of,
        asset_class=asset,
        timeframe=tf,
        window_start=start,
        window_end=end,
    )


def _snap(bars: list[RawBar], **kw: object) -> MarketDataSnapshot:
    return MarketDataSnapshot(source="fake_fx", volume_type=VolumeType.TICK, raw_bars=bars, **kw)  # type: ignore[arg-type]


def test_agent_accepts_full_clean_window() -> None:
    bars = make_bars(AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 8, 23))
    out = MarketDataAgent().process(_inp(), _snap(bars))
    assert out.output.bars_accepted == 24
    assert out.output.gaps == []
    assert out.output.rejected == []
    assert out.output.first_ts == utc(2024, 1, 8)
    assert out.output.last_ts == utc(2024, 1, 8, 23)
    assert out.output.data_sources == ["fake_fx"]
    assert out.output.schema_version == "1.0"


def test_agent_rejects_drops_and_detects_gaps() -> None:
    bars = make_bars(AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 8, 23))
    bars.pop(5)  # gap at 05:00
    bars[2] = bars[2].model_copy(update={"high": Decimal("1")})  # invalid -> rejected -> gap
    bars.append(bars[0])  # identical duplicate
    bars.append(bars[1].model_copy(update={"close": bars[1].close + 1}))  # conflicting duplicate
    bars.append(bar(utc(2024, 1, 8, 3, 30)))  # off the hourly grid
    bars.append(bar(utc(2024, 1, 9, 5)))  # outside window
    res = MarketDataAgent().process(_inp(), _snap(bars, provider_warnings=["upstream note"]))
    out = res.output
    assert out.bars_received == len(bars)
    assert out.duplicates_in_batch == 2
    assert out.bars_rejected == 3
    reasons = {r.ts: r.reasons for r in out.rejected}
    assert reasons[utc(2024, 1, 8, 3, 30)] == ["timestamp_not_on_trading_calendar"]
    assert reasons[utc(2024, 1, 9, 5)] == ["outside_requested_window"]
    assert [(g.start.hour, g.missing_bars) for g in out.gaps] == [(2, 1), (5, 1)]
    assert out.warnings[0] == "upstream note"
    assert any("conflicting" in w for w in out.warnings)
    assert len(res.accepted_bars) == 22


def test_agent_drops_incomplete_bars() -> None:
    bars = make_bars(AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 8, 3))
    bars[0] = bars[0].model_copy(update={"complete": False})
    out = MarketDataAgent().run(_inp(as_of=utc(2024, 1, 8, 3, 30)), _snap(bars))
    # bar 0 flagged incomplete; bar 03:00 ends 04:00 > as_of
    assert out.bars_incomplete_dropped == 2
    assert out.bars_accepted == 2


def test_agent_uses_existing_timestamps_for_gaps() -> None:
    bars = make_bars(AssetClass.FX, Timeframe.H1, utc(2024, 1, 8, 10), utc(2024, 1, 8, 12))
    existing = [utc(2024, 1, 8, 5), utc(2024, 1, 7, 1)]  # second is outside the window
    out = MarketDataAgent().run(_inp(), _snap(bars, existing_ts=existing))
    assert [(g.start.hour, g.end.hour, g.missing_bars) for g in out.gaps] == [(6, 9, 4)]


def test_agent_is_deterministic() -> None:
    bars = make_bars(AssetClass.FX, Timeframe.H1, utc(2024, 1, 8), utc(2024, 1, 8, 23))
    a = MarketDataAgent().run(_inp(), _snap(list(reversed(bars))))
    b = MarketDataAgent().run(_inp(), _snap(bars))
    assert a == b
    assert a.model_dump_json() == b.model_dump_json()


def test_agent_requires_tick_volume_for_fx() -> None:
    snap = MarketDataSnapshot(source="x", volume_type=VolumeType.REAL, raw_bars=[])
    with pytest.raises(ValueError, match="TICK"):
        MarketDataAgent().run(_inp(), snap)


def test_agent_empty_batch() -> None:
    out = MarketDataAgent().run(_inp(), _snap([]))
    assert out.bars_accepted == 0
    assert out.first_ts is None
    assert out.gaps == []


def test_input_rejects_naive_times() -> None:
    with pytest.raises(ValueError, match="naive"):
        MarketDataInput(
            symbol="X",
            as_of=datetime(2024, 1, 1),
            asset_class=AssetClass.FX,
            timeframe=Timeframe.H1,
            window_start=AS_OF,
            window_end=AS_OF,
        )
