"""ORM models. Importing this package registers every table on ``Base.metadata``."""

from app.models.analysis import Fundamental, IndicatorValues, MacroObservation
from app.models.audit import AgentRun, Job, User
from app.models.base import Base
from app.models.calendar import EarningsEvent, EconomicEvent
from app.models.decisions import Forecast, Recommendation, Signal
from app.models.journal import JournalTrade
from app.models.market import OHLCV, CorporateAction, DataGap, Symbol
from app.models.news import NewsArticle, NewsSentiment
from app.models.research import (
    Backtest,
    BacktestMetric,
    EquityCurvePoint,
    Portfolio,
    Position,
    RiskSnapshot,
    Strategy,
    StrategyVersion,
    TradeLog,
)

__all__ = [
    "OHLCV",
    "AgentRun",
    "Backtest",
    "BacktestMetric",
    "Base",
    "CorporateAction",
    "DataGap",
    "EarningsEvent",
    "EconomicEvent",
    "EquityCurvePoint",
    "Forecast",
    "Fundamental",
    "IndicatorValues",
    "Job",
    "JournalTrade",
    "MacroObservation",
    "NewsArticle",
    "NewsSentiment",
    "Portfolio",
    "Position",
    "Recommendation",
    "RiskSnapshot",
    "Signal",
    "Strategy",
    "StrategyVersion",
    "Symbol",
    "TradeLog",
    "User",
]
