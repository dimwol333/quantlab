"""/api/v1/setups: live liquidity-sweep setups across the universe."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.api.deps import ConfigDep, CurrentUser, RegistryDep, SessionDep
from app.core.enums import AssetClass, Timeframe
from app.core.timeutil import utcnow
from app.services.setups import SetupError, SweepSetupService

router = APIRouter(prefix="/setups", tags=["setups"])


class SweepSetupOut(BaseModel):
    symbol: str
    asset_class: AssetClass
    strategy: str
    timeframe: Timeframe
    params: dict[str, Any]
    backtest_status: str = Field(description="VALIDATED | REJECTED | NOT_TESTED")
    backtest_id: uuid.UUID | None
    direction: str = Field(examples=["SHORT"])
    sweep_ts: datetime = Field(description="Open time of the sweep bar")
    swept_side: str = Field(description="BUYSIDE (above highs) or SELLSIDE (below lows)")
    swept_level: float
    range_high: float
    range_low: float
    sweep_extreme: float = Field(description="Wick high (short) or low (long) of the sweep bar")
    entry: float
    entry_basis: str
    filled_at: datetime | None
    stop: float
    target: float
    risk_reward: float | None
    rr_below_min: bool = Field(
        description="R:R at the actual entry is below the strategy's min_rr (e.g. after a gap)"
    )
    status: str = Field(description="PENDING | ACTIVE | TARGET_HIT | STOPPED")
    bars_ago: int
    last_close: float


@router.get(
    "/sweeps",
    response_model=list[SweepSetupOut],
    summary="Recent liquidity sweeps with entry, stop and target (research only)",
)
async def sweep_setups(
    session: SessionDep,
    registry: RegistryDep,
    config: ConfigDep,
    _: CurrentUser,
    strategy: Annotated[str, Query(examples=["liquidity_sweep"])] = "liquidity_sweep",
    timeframe: Annotated[Timeframe, Query()] = Timeframe.D1,
    asset_class: Annotated[AssetClass | None, Query()] = None,
    within: Annotated[int, Query(ge=1, le=100, description="sweeps in the last N bars")] = 10,
) -> list[SweepSetupOut]:
    try:
        rows = await SweepSetupService(session, registry, config).setups(
            strategy=strategy,
            timeframe=timeframe,
            as_of=utcnow(),
            asset_class=asset_class,
            within=within,
        )
    except SetupError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return [SweepSetupOut(**r) for r in rows]
