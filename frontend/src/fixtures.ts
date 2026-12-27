// Typed API fixtures for unit tests.
import type {
  ArticleOut, Bar, BacktestDetail, ForecastOutput, FundamentalOutput, Metrics, NewsSentimentOutput, Portfolio,
  Recommendation, RiskOutput, RunOut, StrategyOut, SweepSetup, TechnicalOutput,
} from "./api/types";

export const run = <T,>(output: T): RunOut<T> => ({ agent_run_id: "run-1", output });

export const bars: Bar[] = ["2024-06-03", "2024-06-04", "2024-06-05"].map((d, i) => ({
  symbol: "EUR_USD", timeframe: "1d", ts: `${d}T00:00:00Z`, open: "1.08", high: "1.09", low: "1.07",
  close: String(1.08 + i / 1000), volume: 100, volume_type: "TICK", adjusted: false, source: "fixture",
}));

export const technical: TechnicalOutput = {
  symbol: "EUR_USD", as_of: "2024-06-05T00:00:00Z", timeframe: "1d", last_bar_ts: "2024-06-05T00:00:00Z",
  last_close: "1.082", trend: "UPTREND", trend_strength: 0.6, momentum_score: 0.3, volatility_score: 0.4,
  volatility_regime: "NORMAL",
  support_levels: [{ price: "1.0700", touches: 3, last_touch: "2024-06-01T00:00:00Z", strength: 0.8 }],
  resistance_levels: [{ price: "1.1000", touches: 2, last_touch: "2024-05-20T00:00:00Z", strength: 0.5 }],
  market_structure: { label: "HH_HL", high_pattern: "HH", low_pattern: "HL" },
  technical_bias: "BULLISH", confidence: 0.7, indicators: {}, reasoning: ["Price above SMA 200."], warnings: [],
};

export const fundamental: FundamentalOutput = {
  symbol: "EUR_USD", as_of: "2024-06-05T00:00:00Z", fundamental_bias: "BEARISH", confidence_score: 0.4,
  bullish_factors: [{ metric: "cpi", value: 1, as_of: "", source: "FRED CPIAUCSL", detail: "EU inflation easing" }],
  bearish_factors: [{ metric: "rate_diff", value: -1, as_of: "", source: "FRED DFF", detail: "Rate differential favours USD" }],
  neutral_factors: [], reasoning: [], warnings: ["Macro data is monthly."],
};

export const sentiment: NewsSentimentOutput = {
  symbol: "EUR_USD", as_of: "2024-06-05T00:00:00Z", sentiment_score: 0.21, sentiment_bias: "NEUTRAL", confidence: 0.5,
  article_count: 1, warnings: [],
  items: [{ article_id: 7, title: "ECB holds rates", sentiment_score: 0.2, summary: "s",
    sources: [{ url: "https://news.example/ecb", publisher: "Example Wire", published_at: "2024-06-05T00:00:00Z" }] }],
};

export const forecast: ForecastOutput = {
  symbol: "EUR_USD", as_of: "2024-06-05T00:00:00Z", horizon: 5, last_close: "1.082",
  bullish_probability: 0.45, bearish_probability: 0.3, neutral_probability: 0.25,
  expected_range: { p10: "1.07", p50: "1.082", p90: "1.095" }, confidence: 0.3, calibrated: true,
  brier_score: 0.21, brier_reference: 0.24, reliability_curve: [],
  models: [{ name: "garch", kept: true, brier_score: 0.21, note: "" }, { name: "bootstrap", kept: false, brier_score: 0.3, note: "" }],
  statements: ["45% probability of closing above 1.082 in 5 bars."], warnings: [],
};

export const article: ArticleOut = {
  id: 7, title: "ECB holds rates", text: "...", category: "macro", related_tickers: ["EUR_USD"], duplicate_of: null,
  sources: [{ url: "https://news.example/ecb", publisher: "Example Wire", published_at: "2024-06-05T10:00:00Z" }],
  sentiment: { model_version: "finbert", sentiment_score: -0.4, label: "negative", impact_level: "HIGH",
    affected_assets: ["EUR_USD"], confidence: 0.8, summary: "ECB kept rates unchanged.", summary_method: "extractive",
    summary_sources: [7] },
};

export const strategy: StrategyOut = {
  name: "sma_crossover", version: "1.0.0", code_hash: "abc123", description: "SMA crossover",
  params_schema: {}, default_grid: { fast: [10, 20], slow: [50] }, grid_combinations: 2,
};

const metrics: Metrics = {
  start: "2021-01-01", end: "2023-12-31", total_return: 0.2, cagr: 0.06, sharpe: 1.1, sortino: 1.5,
  max_drawdown: 0.1, profit_factor: null, expectancy: 12.5, win_rate: 0.55, avg_r_multiple: 0.4,
  trade_count: 40, exposure_pct: 0.6,
};

export const backtest: BacktestDetail = {
  id: "bt-1", strategy: "sma_crossover", symbol: "EUR_USD", timeframe: "1d", status: "REJECTED",
  params: { fast: 10, slow: 50 }, reasons: ["Holdout Sharpe below threshold"], data_start: "2021-01-01T00:00:00Z",
  data_end: "2023-12-31T00:00:00Z", holdout_start: "2023-06-01T00:00:00Z", git_commit: "deadbee", avoid_news: true,
  created_at: "2024-01-01T00:00:00Z", agent_run_id: null, job_id: null,
  result: {
    status: "REJECTED", reasons: ["Holdout Sharpe below threshold"],
    checks: [{ name: "holdout_sharpe", passed: false, value: 0.2, threshold: 0.5, detail: "OOS Sharpe 0.2" }],
    best_params: { fast: 10, slow: 50 }, n_trials: 2, metrics_in_sample: metrics,
    metrics_out_of_sample: { ...metrics, profit_factor: 1.3 }, metrics_full: metrics,
    walk_forward: [{ train_start: "2021-01-01", test_start: "2022-01-01", test_end: "2022-06-30", train_cagr: 0.08,
      test_cagr: 0.02, test_trades: 6, best_params: {} }],
    walk_forward_efficiency: 0.25, profitable_window_fraction: 0.5,
    monte_carlo: { runs: 1000, trades: 40, reshuffle_max_dd: { p5: 0.05, p50: 0.1, p95: 0.2 },
      bootstrap_total_return: { p5: -0.05, p50: 0.2, p95: 0.4 } },
    sensitivity: { base_sharpe: 1.1, collapsed: true, points: [] },
    heatmap: { x_param: "fast", y_param: "slow", x_values: [10, 20], y_values: [50], sharpe: [[1.1, 0.9]] },
    regimes: { trend: [{ regime: "UPTREND", trades: 20, win_rate: 0.6, avg_r_multiple: 0.5, net_pnl: 300 }],
      news: [{ regime: "NEAR_NEWS", trades: 5, win_rate: 0.4, avg_r_multiple: -0.1, net_pnl: -20 }] },
    deflated_sharpe: 0.42, warnings: ["the full red-folder news list ends 2025-04-07"],
  },
};

export const recommendation: Recommendation = {
  id: "rec-1", symbol: "EUR_USD", timeframe: "1d", as_of: "2024-06-05T00:00:00Z", action: "LONG",
  entry_price: "1.0820", entry_type: "MARKET", stop_loss: "1.0700",
  take_profit: [{ label: "TP1", price: "1.1000", r_multiple: 1.5 }], position_size: 10000, confidence_score: 0.62,
  score: 0.41,
  score_breakdown: [{ agent: "technical", value: 0.7, weight: 0.3, contribution: 0.21, output_id: "t-1", fact: "BULLISH 0.7" }],
  gates: [
    { name: "validated_strategy", passed: true, effect: null, detail: "sma_crossover VALIDATED" },
    { name: "event_risk", passed: false, effect: "WATCHLIST", detail: "NFP in 12h" },
  ],
  reasoning: ["Technical bias bullish."], agent_output_ids: { technical: "t-1" },
  disclaimer: "Research only. Not investment advice.", created_at: "2024-06-05T00:00:00Z",
  setup: { direction: "LONG", entry_price: "1.0820", stop_loss: "1.0700",
    take_profit: [{ label: "TP1", price: "1.1000", r_multiple: 1.5 }], position_size: 10000,
    risk_amount: "120", risk_reward_ratio: 1.5, approved: true, validated: true,
    basis: "validated sma_crossover signal" },
};

export const portfolio: Portfolio = {
  id: 1, name: "research", account_currency: "USD", initial_equity: "100000", equity: "95000", peak_equity: "100000",
  open_positions: [{ id: 3, symbol: "AAPL", direction: "LONG", units: 10, entry_price: "190.00", stop_price: "180.00" }],
};

export const risk: RiskOutput = {
  symbol: "EUR_USD", direction: "LONG", entry_price: "1.0820", stop_loss: "1.0700", units: 83333, lots: 0.83,
  actual_risk_amount: "1000", account_currency: "USD",
  take_profit_targets: [{ label: "TP1", price: "1.1000", r_multiple: 1.5 }], risk_reward_ratio: 1.5,
  limit_checks: [{ name: "max_risk_per_trade", passed: true, value: 0.01, limit: 0.01, detail: "1% of equity" }],
  drawdown_breached: false, approved: true, reasoning: ["Stop at 2 × ATR."],
};

export const sweep: SweepSetup = {
  symbol: "EUR_USD", asset_class: "FX", strategy: "liquidity_sweep", timeframe: "1d", params: {},
  backtest_status: "NOT_TESTED", backtest_id: null, direction: "SHORT", sweep_ts: "2024-06-04T00:00:00Z",
  swept_side: "BUYSIDE", swept_level: 1.0912, range_high: 1.0912, range_low: 1.0701, sweep_extreme: 1.0935,
  entry: 1.0895, entry_basis: "next open", filled_at: "2024-06-05T00:00:00Z", stop: 1.0941, target: 1.0701,
  risk_reward: 4.2, rr_below_min: false, status: "ACTIVE", bars_ago: 1, last_close: 1.082,
};

export const journalTrade = {
  id: 1, symbol: "XAU_USD", account: "DEMO", direction: "LONG", setup: "4h range sweep",
  entry_time: "2024-06-03T12:00:00Z", entry_price: "2300", stop_price: "2290", target_price: "2320",
  exit_time: "2024-06-03T16:00:00Z", exit_price: "2320", size: null, risk_amount: "5", account_balance: "500",
  pnl: "10", followed_plan: true, notes: "", status: "CLOSED", r_multiple: 2, planned_r: 2, risk_pct: 1,
  session: "New York", created_at: "2024-06-03T12:00:00Z",
} as const;

const row = (key: string, avg: number | null) => ({ key, trades: 3, win_rate: 0.33, avg_r: avg, total_r: (avg ?? 0) * 3 });

export const journalStats = {
  trades: 3, wins: 1, losses: 2, win_rate: 1 / 3, avg_r: 0, total_r: 0, avg_win_r: 2, avg_loss_r: -1,
  breakeven_win_rate: 1 / 3, profit_factor: 1, t_stat: 0, max_drawdown_r: 2, longest_losing_streak: 2, total_pnl: 0,
  verdict: "Too few closed trades to judge (3 of at least 30).",
  equity_curve: [{ ts: "2024-06-03T16:00:00Z", cum_r: 2 }, { ts: "2024-06-04T16:00:00Z", cum_r: 1 }],
  by_setup: [row("4h range sweep", 0)], by_session: [row("New York", null)], by_direction: [row("LONG", -0.5)],
  by_weekday: [], by_plan: [row("followed plan", 0)],
  rules: { max_risk_pct: 1, oversized_trades: [2], daily_loss_limit: 2, trades_after_daily_limit: [], trades_without_risk_info: 1 },
};
