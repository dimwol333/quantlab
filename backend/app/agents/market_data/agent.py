"""Agent 1 — Market Data.

Takes provider bars plus the timestamps already stored for the window and
returns validated, de-duplicated, completed bars together with a list of
rejected bars and detected gaps. Pure and deterministic: ``as_of`` comes from
the input, never from the clock.

Agent 1 produces no score, so it has no confidence formula.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.agents.base import Agent
from app.agents.market_data.gaps import detect_gaps
from app.agents.market_data.models import (
    SCHEMA_VERSION,
    MarketDataInput,
    MarketDataOutput,
    MarketDataSnapshot,
    RawBar,
    RejectedBar,
)
from app.agents.market_data.validation import validate_bar
from app.core.enums import AssetClass
from app.core.hashing import sha256_of
from app.core.market_calendar import bar_end_time, expected_bar_starts


@dataclass(frozen=True, slots=True)
class MarketDataResult:
    output: MarketDataOutput
    accepted_bars: list[RawBar]


def bars_fingerprint(bars: list[RawBar]) -> str:
    return sha256_of([b.model_dump(mode="json") for b in bars])


class MarketDataAgent(Agent[MarketDataInput, MarketDataSnapshot, MarketDataOutput]):
    name = "market_data"
    version = "1.0.0"
    schema_version = SCHEMA_VERSION

    def run(self, inp: MarketDataInput, snapshot: MarketDataSnapshot) -> MarketDataOutput:
        return self.process(inp, snapshot).output

    def process(self, inp: MarketDataInput, snapshot: MarketDataSnapshot) -> MarketDataResult:
        warnings = list(snapshot.provider_warnings)
        if inp.asset_class is AssetClass.FX and snapshot.volume_type.value != "TICK":
            raise ValueError("FX volume must be TICK volume")

        expected = expected_bar_starts(
            inp.asset_class,
            inp.timeframe,
            inp.window_start,
            inp.window_end,
            snapshot.fx_daily_alignment,
        )
        expected_set = set(expected)

        ordered = sorted(snapshot.raw_bars, key=lambda b: b.ts)
        seen: dict[object, RawBar] = {}
        duplicates = 0
        conflicting = 0
        accepted: list[RawBar] = []
        rejected: list[RejectedBar] = []
        incomplete = 0
        for bar in ordered:
            if bar.ts in seen:
                duplicates += 1
                if bar != seen[bar.ts]:
                    conflicting += 1
                continue
            seen[bar.ts] = bar
            reasons = validate_bar(bar)
            if bar.ts < inp.window_start or bar.ts > inp.window_end:
                reasons.append("outside_requested_window")
            elif bar.ts not in expected_set:
                reasons.append("timestamp_not_on_trading_calendar")
            if reasons:
                rejected.append(RejectedBar(ts=bar.ts, reasons=reasons))
                continue
            end = bar_end_time(inp.asset_class, inp.timeframe, bar.ts, snapshot.fx_daily_alignment)
            if not bar.complete or end > inp.as_of:
                incomplete += 1
                continue
            accepted.append(bar)

        if duplicates:
            warnings.append(f"{duplicates} duplicate timestamp(s) in provider batch; kept first")
        if conflicting:
            warnings.append(f"{conflicting} duplicate(s) had conflicting values")
        if rejected:
            warnings.append(f"{len(rejected)} bar(s) rejected by validation")
        if incomplete:
            warnings.append(f"{incomplete} incomplete bar(s) dropped (bar not closed at as_of)")

        present = {b.ts for b in accepted} | {
            ts for ts in snapshot.existing_ts if inp.window_start <= ts <= inp.window_end
        }
        gaps = detect_gaps(expected, present)
        if gaps:
            missing = sum(g.missing_bars for g in gaps)
            warnings.append(f"{len(gaps)} gap(s) covering {missing} missing bar(s)")

        output = MarketDataOutput(
            schema_version=SCHEMA_VERSION,
            symbol=inp.symbol,
            as_of=inp.as_of,
            data_sources=[snapshot.source],
            warnings=warnings,
            asset_class=inp.asset_class,
            timeframe=inp.timeframe,
            window_start=inp.window_start,
            window_end=inp.window_end,
            volume_type=snapshot.volume_type,
            bars_received=len(snapshot.raw_bars),
            bars_accepted=len(accepted),
            bars_rejected=len(rejected),
            bars_incomplete_dropped=incomplete,
            duplicates_in_batch=duplicates,
            first_ts=accepted[0].ts if accepted else None,
            last_ts=accepted[-1].ts if accepted else None,
            bars_sha256=bars_fingerprint(accepted),
            rejected=rejected,
            gaps=gaps,
        )
        return MarketDataResult(output=output, accepted_bars=accepted)
