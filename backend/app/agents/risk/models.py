"""Pydantic models for Agent 7 (risk management)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from pydantic import Field, model_validator

from app.agents.base import AgentInput, AgentModel, AgentOutput
from app.core.enums import AssetClass, Direction

SCHEMA_VERSION = "1.0"


class OpenPosition(AgentModel):
    symbol: str
    asset_class: AssetClass
    direction: Direction
    units: int = Field(ge=0)
    entry_price: Decimal
    stop_price: Decimal
    current_price: Decimal
    sector: str | None = None
    base_currency: str | None = None
    quote_currency: str


class DailyClose(AgentModel):
    day: date
    close: float


class RiskInput(AgentInput):
    schema_version: str = SCHEMA_VERSION
    asset_class: AssetClass
    direction: Direction
    entry_price: Decimal = Field(gt=0)
    stop_price: Decimal | None = None
    atr: Decimal | None = Field(default=None, gt=0)
    atr_multiple: float | None = Field(default=None, gt=0)
    structure_target: Decimal | None = None

    @model_validator(mode="after")
    def _stop(self) -> RiskInput:
        if self.stop_price is None and self.atr is None:
            raise ValueError("either stop_price or atr is required")
        if self.stop_price is not None:
            wrong = (self.direction is Direction.LONG and self.stop_price >= self.entry_price) or (
                self.direction is Direction.SHORT and self.stop_price <= self.entry_price
            )
            if wrong:
                raise ValueError("stop_price must be below entry for LONG, above for SHORT")
        return self


class RiskSnapshot(AgentModel):
    account_equity: Decimal = Field(gt=0)
    peak_equity: Decimal = Field(gt=0)
    account_currency: str
    base_currency: str | None
    quote_currency: str
    sector: str | None
    open_positions: list[OpenPosition]
    fx_rates: dict[str, Decimal] = Field(description="Latest close per FX pair, e.g. EUR_USD")
    daily_closes: dict[str, list[DailyClose]] = Field(description="Per symbol, for correlation")


class LimitCheck(AgentModel):
    name: str
    passed: bool
    value: float
    limit: float
    detail: str


class TakeProfit(AgentModel):
    label: str
    price: Decimal
    r_multiple: float


class RiskOutput(AgentOutput):
    asset_class: AssetClass
    direction: Direction
    account_currency: str
    entry_price: Decimal
    stop_loss: Decimal
    stop_loss_distance: Decimal
    stop_method: str
    recommended_position_size: int = Field(
        description="Units (shares, or base-currency units for FX)"
    )
    units: int
    lots: float | None = Field(description="FX standard lots (100,000 units)")
    pip_value_per_lot: Decimal | None = Field(
        description="Account currency per pip per standard lot"
    )
    max_risk_amount: Decimal
    actual_risk_amount: Decimal
    actual_risk_fraction: float
    notional_account: Decimal
    take_profit_targets: list[TakeProfit]
    risk_reward_ratio: float
    rr_basis: str = Field(description="structure | r_multiple")
    limit_checks: list[LimitCheck]
    drawdown_breached: bool
    approved: bool
    reasoning: list[str]
