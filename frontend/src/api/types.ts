// Response types of the QuantLab API (/api/v1). Decimals are serialised as strings.

export type Decimal = string;
export type Bias = "BULLISH" | "BEARISH" | "NEUTRAL";
export type AssetClass = "STOCK" | "FX";
export type Timeframe = "5m" | "15m" | "1h" | "4h" | "1d";
export type JobStatus = "PENDING" | "RUNNING" | "SUCCEEDED" | "FAILED";
export type Action = "LONG" | "SHORT" | "WATCHLIST" | "HOLD";

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface SymbolOut {
  ticker: string;
  asset_class: AssetClass;
  name: string | null;
  exchange: string | null;
  currency: string | null;
  base_currency: string | null;
  quote_currency: string | null;
  sector: string | null;
  is_active: boolean;
}

export interface Bar {
  symbol: string;
  timeframe: Timeframe;
  ts: string;
  open: Decimal;
  high: Decimal;
  low: Decimal;
  close: Decimal;
  volume: number | null;
  volume_type: "REAL" | "TICK";
  adjusted: boolean;
  source: string;
}

export interface SeriesInfo {
  symbol: string;
  asset_class: AssetClass;
  timeframe: Timeframe;
  source: string;
  bar_count: number;
  first_ts: string;
  last_ts: string;
  open_gaps: number;
}

export interface ProviderStatus {
  name: string;
  capability: string;
  enabled: boolean;
  reason: string | null;
}

export interface EconomicEvent {
  source: string;
  event_name: string;
  country: string;
  currency: string | null;
  impact: "LOW" | "MEDIUM" | "HIGH";
  scheduled_at: string;
  actual: Decimal | null;
  forecast: Decimal | null;
  previous: Decimal | null;
}

export interface PriceLevel {
  price: Decimal;
  touches: number;
  last_touch: string;
  strength: number;
}

export interface TechnicalOutput {
  symbol: string;
  as_of: string;
  timeframe: Timeframe;
  last_bar_ts: string;
  last_close: Decimal;
  trend: string;
  trend_strength: number;
  momentum_score: number;
  volatility_score: number;
  volatility_regime: string;
  support_levels: PriceLevel[];
  resistance_levels: PriceLevel[];
  market_structure: { label: string; high_pattern: string | null; low_pattern: string | null };
  technical_bias: Bias;
  confidence: number;
  indicators: Record<string, number | null>;
  reasoning: string[];
  warnings: string[];
}

export interface IndicatorRow {
  ts: string;
  adjusted: boolean;
  values: Record<string, number | null>;
}

export interface Factor {
  metric: string;
  value: number;
  as_of: string;
  source: string;
  detail: string;
}

export interface FundamentalOutput {
  symbol: string;
  as_of: string;
  fundamental_bias: Bias;
  confidence_score: number;
  bullish_factors: Factor[];
  bearish_factors: Factor[];
  neutral_factors: Factor[];
  reasoning: string[];
  warnings: string[];
}

export interface Source {
  url: string;
  publisher: string;
  published_at: string;
}

export interface ArticleOut {
  id: number;
  title: string;
  text: string;
  category: string | null;
  related_tickers: string[];
  duplicate_of: number | null;
  sources: Source[];
  sentiment: {
    model_version: string;
    sentiment_score: number;
    label: string;
    impact_level: "LOW" | "MEDIUM" | "HIGH";
    affected_assets: string[];
    confidence: number;
    summary: string;
    summary_method: string;
    summary_sources: number[];
  } | null;
}

export interface NewsSentimentOutput {
  symbol: string;
  as_of: string;
  sentiment_score: number;
  sentiment_bias: Bias;
  confidence: number;
  article_count: number;
  items: { article_id: number; title: string; sentiment_score: number; summary: string; sources: Source[] }[];
  warnings: string[];
}

export interface ForecastOutput {
  symbol: string;
  as_of: string;
  horizon: number;
  last_close: Decimal;
  bullish_probability: number;
  bearish_probability: number;
  neutral_probability: number;
  expected_range: Record<"p10" | "p50" | "p90", Decimal>;
  confidence: number;
  calibrated: boolean;
  brier_score: number | null;
  brier_reference: number | null;
  reliability_curve: { bin_low: number; bin_high: number; mean_predicted: number | null; observed_frequency: number | null; count: number }[];
  models: { name: string; kept: boolean; brier_score: number | null; note: string }[];
  statements: string[];
  warnings: string[];
}

export interface StrategyOut {
  name: string;
  version: string;
  code_hash: string;
  description: string;
  params_schema: Record<string, unknown>;
  default_grid: Record<string, unknown[]>;
  grid_combinations: number;
}

export interface Metrics {
  start: string;
  end: string;
  total_return: number;
  cagr: number;
  sharpe: number;
  sortino: number;
  max_drawdown: number;
  profit_factor: number | null;
  expectancy: number;
  win_rate: number;
  avg_r_multiple: number;
  trade_count: number;
  exposure_pct: number;
}

export interface Check {
  name: string;
  passed: boolean;
  value: number;
  threshold: number;
  detail: string;
}

export interface BacktestResult {
  warnings?: string[];
  status: "VALIDATED" | "REJECTED";
  reasons: string[];
  checks: Check[];
  best_params: Record<string, unknown>;
  n_trials: number;
  metrics_in_sample: Metrics;
  metrics_out_of_sample: Metrics;
  metrics_full: Metrics;
  walk_forward: { train_start: string; test_start: string; test_end: string; train_cagr: number; test_cagr: number; test_trades: number; best_params: Record<string, unknown> }[];
  walk_forward_efficiency: number;
  profitable_window_fraction: number;
  monte_carlo: { runs: number; trades: number; reshuffle_max_dd: Record<string, number>; bootstrap_total_return: Record<string, number> };
  sensitivity: { base_sharpe: number; collapsed: boolean; points: { param: string; value: number; sharpe: number }[] };
  heatmap: { x_param: string; y_param: string; x_values: unknown[]; y_values: unknown[]; sharpe: (number | null)[][] } | null;
  regimes: Record<string, { regime: string; trades: number; win_rate: number; avg_r_multiple: number; net_pnl: number }[]>;
  deflated_sharpe: number;
}

export interface BacktestSummary {
  id: string;
  strategy: string;
  symbol: string;
  timeframe: Timeframe;
  status: "VALIDATED" | "REJECTED";
  params: Record<string, unknown>;
  reasons: string[];
  data_start: string;
  data_end: string;
  holdout_start: string;
  git_commit: string;
  avoid_news: boolean;
  created_at: string;
}

export interface BacktestDetail extends BacktestSummary {
  agent_run_id: string | null;
  job_id: string | null;
  result: BacktestResult;
}

export interface LeaderboardEntry {
  backtest_id: string;
  symbol: string;
  asset_class: AssetClass;
  strategy: string;
  timeframe: Timeframe;
  status: "VALIDATED" | "REJECTED";
  checks_passed: number;
  checks_total: number;
  failed_checks: string[];
  oos_sharpe: number | null;
  oos_total_return: number | null;
  oos_trades: number | null;
  is_trades: number | null;
  deflated_sharpe: number | null;
  avoid_news: boolean;
  params: Record<string, unknown>;
  data_end: string;
  created_at: string;
}

export interface SweepSetup {
  symbol: string;
  asset_class: AssetClass;
  strategy: string;
  timeframe: Timeframe;
  params: Record<string, unknown>;
  backtest_status: "VALIDATED" | "REJECTED" | "NOT_TESTED";
  backtest_id: string | null;
  direction: "LONG" | "SHORT";
  sweep_ts: string;
  swept_side: "BUYSIDE" | "SELLSIDE";
  swept_level: number;
  range_high: number;
  range_low: number;
  sweep_extreme: number;
  entry: number;
  entry_basis: string;
  filled_at: string | null;
  stop: number;
  target: number;
  risk_reward: number | null;
  rr_below_min: boolean;
  status: "PENDING" | "ACTIVE" | "TARGET_HIT" | "STOPPED";
  bars_ago: number;
  last_close: number;
}

export interface TradeOut {
  seq: number;
  segment: string;
  direction: "LONG" | "SHORT";
  entry_ts: string;
  exit_ts: string;
  units: number;
  entry_price: Decimal;
  exit_price: Decimal;
  net_pnl: Decimal;
  r_multiple: number;
  exit_reason: string;
}

export interface EquityPoint {
  ts: string;
  equity: Decimal;
  drawdown: number;
}

export interface JobAccepted {
  job_id: string;
  status: JobStatus;
  poll_url: string;
}

export interface JobOut {
  id: string;
  job_type: string;
  status: JobStatus;
  params: Record<string, unknown>;
  result: Record<string, unknown> | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface Portfolio {
  id: number;
  name: string;
  account_currency: string;
  initial_equity: Decimal;
  equity: Decimal;
  peak_equity: Decimal;
  open_positions: { id: number; symbol: string; direction: "LONG" | "SHORT"; units: number; entry_price: Decimal; stop_price: Decimal }[];
}

export interface LimitCheck {
  name: string;
  passed: boolean;
  value: number;
  limit: number;
  detail: string;
}

export interface TakeProfit {
  label: string;
  price: Decimal;
  r_multiple: number;
}

export interface RiskOutput {
  symbol: string;
  direction: "LONG" | "SHORT";
  entry_price: Decimal;
  stop_loss: Decimal;
  units: number;
  lots: number | null;
  actual_risk_amount: Decimal;
  account_currency: string;
  take_profit_targets: TakeProfit[];
  risk_reward_ratio: number;
  limit_checks: LimitCheck[];
  drawdown_breached: boolean;
  approved: boolean;
  reasoning: string[];
}

export interface ScoreComponent {
  agent: string;
  value: number;
  weight: number;
  contribution: number;
  output_id: string | null;
  fact: string;
}

export interface Gate {
  name: string;
  passed: boolean;
  effect: string | null;
  detail: string;
}

export interface TradeSetup {
  direction: "LONG" | "SHORT";
  entry_price: Decimal;
  stop_loss: Decimal;
  take_profit: TakeProfit[];
  position_size: number;
  risk_amount: Decimal;
  risk_reward_ratio: number;
  approved: boolean;
  validated: boolean;
  basis: string;
}

export interface Recommendation {
  id: string;
  symbol: string;
  timeframe: Timeframe;
  as_of: string;
  action: Action;
  entry_price: Decimal | null;
  entry_type: "MARKET" | "LIMIT" | null;
  stop_loss: Decimal | null;
  take_profit: TakeProfit[];
  position_size: number | null;
  confidence_score: number;
  score: number;
  score_breakdown: ScoreComponent[];
  gates: Gate[];
  reasoning: string[];
  agent_output_ids: Record<string, string>;
  disclaimer: string;
  created_at: string;
  setup: TradeSetup | null;
}

export interface Replay {
  reproducible: boolean;
  differences: string[];
  stored_outputs_unchanged: boolean;
  action: Action;
}

export interface RunOut<T> {
  agent_run_id: string;
  output: T;
}

export type JournalAccount = "DEMO" | "LIVE";

export interface JournalTrade {
  id: number;
  symbol: string;
  account: JournalAccount;
  direction: "LONG" | "SHORT";
  setup: string;
  entry_time: string;
  entry_price: Decimal;
  stop_price: Decimal;
  target_price: Decimal | null;
  exit_time: string | null;
  exit_price: Decimal | null;
  size: Decimal | null;
  risk_amount: Decimal | null;
  account_balance: Decimal | null;
  pnl: Decimal | null;
  followed_plan: boolean;
  notes: string;
  status: "OPEN" | "CLOSED";
  r_multiple: number | null;
  planned_r: number | null;
  risk_pct: number | null;
  session: string;
  created_at: string;
}

export interface JournalBreakdown {
  key: string;
  trades: number;
  win_rate: number | null;
  avg_r: number | null;
  total_r: number;
}

export interface JournalStats {
  trades: number;
  wins: number;
  losses: number;
  win_rate: number | null;
  avg_r: number | null;
  total_r: number;
  avg_win_r: number | null;
  avg_loss_r: number | null;
  breakeven_win_rate: number | null;
  profit_factor: number | null;
  t_stat: number | null;
  max_drawdown_r: number;
  longest_losing_streak: number;
  total_pnl: number | null;
  verdict: string;
  equity_curve: { ts: string; cum_r: number }[];
  by_setup: JournalBreakdown[];
  by_session: JournalBreakdown[];
  by_direction: JournalBreakdown[];
  by_weekday: JournalBreakdown[];
  by_plan: JournalBreakdown[];
  rules: {
    max_risk_pct: number;
    oversized_trades: number[];
    daily_loss_limit: number;
    trades_after_daily_limit: number[];
    trades_without_risk_info: number;
  };
}
