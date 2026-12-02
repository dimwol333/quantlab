"""Risk assessments (Agent 7) and research portfolios.

Portfolios and positions are paper records for research and risk limits. They
are never sent to a broker.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.risk.agent import RiskAgent
from app.agents.risk.models import DailyClose, OpenPosition, RiskInput, RiskOutput, RiskSnapshot
from app.agents.risk.sizing import ConversionError, conversion_rate
from app.agents.technical import indicators as ind
from app.core.config import YamlConfig
from app.core.enums import AgentRunStatus, AssetClass, Direction, Timeframe
from app.core.hashing import sha256_of
from app.core.market_calendar import bar_end_time
from app.core.timeutil import ensure_utc, utcnow
from app.models import OHLCV, AgentRun, Portfolio, Position, Symbol
from app.models import RiskSnapshot as RiskSnapshotRow
from app.services.agent_runs import record_agent_run
from app.services.symbols import get_symbol


class RiskDataError(LookupError):
    """Required market data (prices, ATR, FX rates) is missing."""


class PortfolioNotFoundError(LookupError):
    pass


def quote_currency(symbol: Symbol) -> str:
    if symbol.asset_class is AssetClass.FX:
        return symbol.quote_currency or ""
    return symbol.currency or "USD"


class RiskService:
    def __init__(self, session: AsyncSession, config: YamlConfig) -> None:
        self.session = session
        self.config = config

    # ------------------------------------------------------------------ data

    async def _daily(self, symbol: Symbol, as_of: datetime, limit: int) -> list[OHLCV]:
        rows = list(
            await self.session.scalars(
                select(OHLCV)
                .where(
                    OHLCV.symbol_id == symbol.id, OHLCV.timeframe == Timeframe.D1, OHLCV.ts <= as_of
                )
                .order_by(OHLCV.ts.desc())
                .limit(limit + 2)
            )
        )
        done = [r for r in rows if bar_end_time(symbol.asset_class, Timeframe.D1, r.ts) <= as_of]
        return list(reversed(done[:limit]))

    async def _fx_rates(self, as_of: datetime) -> dict[str, Decimal]:
        rates: dict[str, Decimal] = {}
        fx = await self.session.scalars(select(Symbol).where(Symbol.asset_class == AssetClass.FX))
        for s in fx:
            bars = await self._daily(s, as_of, 1)
            if bars:
                rates[s.ticker] = bars[-1].close
        return rates

    async def _closes(self, symbol: Symbol, as_of: datetime) -> list[DailyClose]:
        n = self.config.risk.correlation.lookback_days + 10
        return [
            DailyClose(day=b.ts.date(), close=float(b.close))
            for b in await self._daily(symbol, as_of, n)
        ]

    # ------------------------------------------------------------------ portfolios

    async def create_portfolio(
        self, name: str, account_currency: str, equity: Decimal
    ) -> Portfolio:
        p = Portfolio(
            name=name,
            account_currency=account_currency.upper(),
            initial_equity=equity,
            equity=equity,
            peak_equity=equity,
        )
        self.session.add(p)
        await self.session.commit()
        return p

    async def get_portfolio(self, portfolio_id: int) -> Portfolio:
        p = await self.session.get(Portfolio, portfolio_id)
        if p is None:
            raise PortfolioNotFoundError(f"portfolio {portfolio_id} not found")
        return p

    async def positions(
        self, portfolio_id: int, open_only: bool = True
    ) -> list[tuple[Position, Symbol]]:
        stmt = (
            select(Position, Symbol)
            .join(Symbol, Symbol.id == Position.symbol_id)
            .where(Position.portfolio_id == portfolio_id)
        )
        if open_only:
            stmt = stmt.where(Position.is_open.is_(True))
        return [(p, s) for p, s in (await self.session.execute(stmt.order_by(Position.id))).all()]

    async def add_position(
        self,
        portfolio_id: int,
        ticker: str,
        direction: Direction,
        units: int,
        entry_price: Decimal,
        stop_price: Decimal,
        opened_at: datetime,
    ) -> Position:
        await self.get_portfolio(portfolio_id)
        sym = await get_symbol(self.session, ticker)
        pos = Position(
            portfolio_id=portfolio_id,
            symbol_id=sym.id,
            direction=direction,
            units=units,
            entry_price=entry_price,
            stop_price=stop_price,
            opened_at=ensure_utc(opened_at),
            is_open=True,
        )
        self.session.add(pos)
        await self.session.commit()
        return pos

    async def close_position(
        self, position_id: int, exit_price: Decimal, closed_at: datetime
    ) -> Position:
        pos = await self.session.get(Position, position_id)
        if pos is None or not pos.is_open:
            raise PortfolioNotFoundError(f"open position {position_id} not found")
        portfolio = await self.get_portfolio(pos.portfolio_id)
        sym = await self.session.get(Symbol, pos.symbol_id)
        assert sym is not None
        try:
            rate = conversion_rate(
                quote_currency(sym),
                portfolio.account_currency,
                await self._fx_rates(ensure_utc(closed_at)),
            )
        except ConversionError as exc:
            raise RiskDataError(str(exc)) from exc
        pnl = ((exit_price - pos.entry_price) * pos.units * pos.direction.sign * rate).quantize(
            Decimal("0.01")
        )
        pos.is_open, pos.exit_price, pos.closed_at, pos.realized_pnl = (
            False,
            exit_price,
            ensure_utc(closed_at),
            pnl,
        )
        portfolio.equity += pnl
        portfolio.peak_equity = max(portfolio.peak_equity, portfolio.equity)
        await self.session.commit()
        return pos

    # ------------------------------------------------------------------ assessment

    async def assess(
        self,
        *,
        ticker: str,
        direction: Direction,
        as_of: datetime,
        portfolio_id: int | None,
        equity: Decimal | None = None,
        account_currency: str | None = None,
        entry_price: Decimal | None = None,
        stop_price: Decimal | None = None,
        atr_multiple: float | None = None,
        structure_target: Decimal | None = None,
        job_id: uuid.UUID | None = None,
    ) -> tuple[AgentRun, RiskOutput]:
        as_of = ensure_utc(as_of)
        sym = await get_symbol(self.session, ticker)
        cfg = self.config.risk
        if portfolio_id is not None:
            pf = await self.get_portfolio(portfolio_id)
            eq, peak, acct = pf.equity, pf.peak_equity, pf.account_currency
            held = await self.positions(portfolio_id)
        else:
            if equity is None or account_currency is None:
                raise ValueError("equity and account_currency are required without a portfolio")
            eq, peak, acct, held = equity, equity, account_currency.upper(), []

        bars = await self._daily(sym, as_of, max(cfg.correlation.lookback_days, 60))
        if entry_price is None:
            if not bars:
                raise RiskDataError(
                    f"{sym.ticker}: no completed daily bar at {as_of}; pass entry_price"
                )
            entry_price = bars[-1].close
        atr: Decimal | None = None
        if stop_price is None:
            if len(bars) < 20:
                raise RiskDataError(f"{sym.ticker}: not enough daily bars for ATR; pass stop_price")
            h, lo, c = (
                np.array([float(getattr(b, k)) for b in bars]) for k in ("high", "low", "close")
            )
            atr_v = float(ind.atr(h, lo, c, self.config.technical.indicators.atr)[-1])
            atr = Decimal(repr(round(atr_v, 10)))

        open_positions: list[OpenPosition] = []
        closes = {sym.ticker: await self._closes(sym, as_of)}
        for p, s in held:
            last = await self._daily(s, as_of, 1)
            current = last[-1].close if last else p.entry_price
            open_positions.append(
                OpenPosition(
                    symbol=s.ticker,
                    asset_class=s.asset_class,
                    direction=p.direction,
                    units=p.units,
                    entry_price=p.entry_price,
                    stop_price=p.stop_price,
                    current_price=current,
                    sector=s.sector,
                    base_currency=s.base_currency,
                    quote_currency=quote_currency(s),
                )
            )
            closes[s.ticker] = await self._closes(s, as_of)

        inp = RiskInput(
            symbol=sym.ticker,
            as_of=as_of,
            asset_class=sym.asset_class,
            direction=direction,
            entry_price=entry_price,
            stop_price=stop_price,
            atr=atr,
            atr_multiple=atr_multiple,
            structure_target=structure_target,
        )
        snap = RiskSnapshot(
            account_equity=eq,
            peak_equity=peak,
            account_currency=acct,
            base_currency=sym.base_currency,
            quote_currency=quote_currency(sym),
            sector=sym.sector,
            open_positions=open_positions,
            fx_rates=await self._fx_rates(as_of),
            daily_closes=closes,
        )
        agent = RiskAgent(cfg)
        started = utcnow()
        output = agent.run(inp, snap)
        run = await record_agent_run(
            self.session,
            agent_name=agent.name,
            agent_version=agent.version,
            schema_version=agent.schema_version,
            symbol=sym.ticker,
            timeframe=None,
            as_of=as_of,
            input_payload={
                "input": inp.model_dump(mode="json"),
                "snapshot": snap.model_dump(mode="json", exclude={"daily_closes"}),
                "daily_closes_sha256": sha256_of(
                    {k: [c.model_dump(mode="json") for c in v] for k, v in closes.items()}
                ),
                "config_sha256": sha256_of(cfg.model_dump(mode="json")),
            },
            output=output,
            status=AgentRunStatus.SUCCESS,
            started_at=started,
            finished_at=utcnow(),
            job_id=job_id,
        )
        self.session.add(
            RiskSnapshotRow(
                portfolio_id=portfolio_id,
                symbol_id=sym.id,
                as_of=as_of,
                direction=direction,
                approved=output.approved,
                output=output.model_dump(mode="json"),
                agent_run_id=run.id,
            )
        )
        await self.session.commit()
        return run, output

    async def snapshots(
        self, portfolio_id: int | None, limit: int, offset: int
    ) -> list[RiskSnapshotRow]:
        stmt = select(RiskSnapshotRow)
        if portfolio_id is not None:
            stmt = stmt.where(RiskSnapshotRow.portfolio_id == portfolio_id)
        rows = await self.session.scalars(
            stmt.order_by(RiskSnapshotRow.created_at.desc(), RiskSnapshotRow.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(rows)
