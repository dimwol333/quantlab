# Scores and confidence formulas

All scores are floats in [0.0, 1.0] unless stated otherwise. Bias fields are
`BULLISH | BEARISH | NEUTRAL`. Each formula is repeated in its agent's module
docstring. Weights and thresholds live in `config/*.yaml`.

## Agent 1 — Market data

Agent 1 produces no score or confidence. Its output is factual: counts of
received, accepted, rejected and incomplete bars, detected gaps, and a sha256
fingerprint of the accepted bars.

## Agent 2 — Technical (`app/agents/technical/agent.py`, `config/technical.yaml`)

Inputs: completed bars at `as_of` (stocks use split/dividend-adjusted prices).

| Output | Formula |
|---|---|
| `trend` | UPTREND if ADX ≥ 20 and close > SMA20 > SMA50 > SMA200; DOWNTREND if ADX ≥ 20 and the order is reversed; RANGE if ADX < 20; otherwise MIXED |
| `trend_strength` | min(1, ADX / 50) |
| `momentum_score` | 0.5 × RSI/100 + 0.5 × logistic(4 × MACD histogram / ATR) |
| `volatility_score` | percentile rank of ATR/close within the last 252 bars |
| `volatility_regime` | LOW if score < 0.33, HIGH if > 0.67, else NORMAL |
| `market_structure` | last two confirmed swing highs/lows (3-bar fractals): HH+HL = BULLISH, LH+LL = BEARISH, else MIXED |
| S/R levels | swing prices clustered within 0.5 × ATR; score = touches × 0.5^(age/100 bars); strength = score / max score |

Directional components, each in [-1, 1]:

- **trend:** +1 UPTREND, −1 DOWNTREND, 0 otherwise
- **structure:** +1 BULLISH, −1 BEARISH, 0 otherwise
- **momentum:** 2 × momentum_score − 1
- **volume (stocks only):** sign(close − VWAP) when relative volume ≥ 1, else 0

The weights are trend 0.4, structure 0.3, momentum 0.3 and volume 0.1. They are
renormalised over the components that are present; volume is absent for FX.
Then:

```
d          = Σ wᵢ·cᵢ / Σ wᵢ                                   ∈ [-1, 1]
bias       = BULLISH if d ≥ 0.2, BEARISH if d ≤ -0.2, else NEUTRAL
agreement  = share of non-zero components with the same sign as d
quality    = 1 - min(1, 10 × missing_bars_in_window / bars_used)
confidence = |d| × agreement × quality
```

Indicators match TA-Lib to within 1e-8 on every value, including the
warm-up period (`tests/unit/test_indicators.py`).

## Agent 3 — Fundamental (`app/agents/fundamental/agent.py`, `config/fundamental.yaml`)

Point-in-time: only facts or vintages published at or before `as_of` are used.

**Stocks.** Eight metrics are taken from the latest 10-K: revenue growth YoY,
EPS growth YoY, FCF margin, ROE, debt/equity, net margin, P/E and EV/EBITDA.
Each is compared with the median of the company's previous five fiscal years;
at least two prior values are required.

- Bullish if the metric is better than the median by more than 10% of |median|.
- Bearish if it is worse by more than that margin.
- Lower is better for debt/equity, P/E and EV/EBITDA; higher is better for the rest.
- Negative revenue growth, negative EPS growth or negative FCF is always bearish.

**FX pairs** are scored from the base currency's perspective on six factors:

| Factor | Bullish if greater than | Bearish if less than |
|---|---|---|
| Policy-rate differential | +0.25 pp | −0.25 pp |
| 2-year yield spread | +0.25 pp | −0.25 pp |
| 3-month change in that spread | +0.10 pp | −0.10 pp |
| Relative central-bank stance (TIGHTENING +1, HOLD 0, EASING −1) | 0 | 0 |
| GDP growth differential | +0.5 pp | −0.5 pp |
| 3-month unemployment-change differential (inverted: rising is bearish) | 0.2 pp | −0.2 pp |

Stance comes only from the direction of the latest rate decision in the last
365 days. The inflation differential is reported but not scored, because its
sign is ambiguous.

```
score      = (n_bullish - n_bearish) / n_evaluated              ∈ [-1, 1]
bias       = BULLISH if score ≥ 0.25, BEARISH if score ≤ -0.25, else NEUTRAL
coverage   = n_evaluated / n_possible        (8 for stocks, 6 for FX)
freshness  = stocks: 1 while the latest 10-K is ≤ 400 days old, then linear to 0 over 365 days
             FX: 1 (stale series are already excluded)
confidence = |score| × coverage × freshness
```

## Agent 4 — News and sentiment (`app/agents/news/agent.py`, `config/news.yaml`)

**Per article (stored in `news_sentiment`):**

- `sentiment_score` = P(positive) − P(negative), from FinBERT run locally
  (ONNX).
- `confidence` = the largest class probability.
- `impact_level`:
  - HIGH: the title has a high-impact keyword and the article affects an asset
    in the universe.
  - MEDIUM: an affected asset is named in the title, or the title has a
    medium-impact keyword.
  - LOW: otherwise.
- Affected assets: a provider-tagged ticker, the ticker as a word, or the
  company's core name. For FX, a currency keyword or code affects every pair
  that contains that currency.

**Per asset** (Agent 4 output). Only canonical articles count, published in
(`as_of` − 72h, `as_of`]:

```
direction d   = +1 (stocks); FX: +1 base currency only, -1 quote currency only,
                both mentioned -> excluded as ambiguous
w             = 0.5^(age_h / 24) × impact_weight{LOW 0.5, MEDIUM 1, HIGH 2} × item_confidence
score         = Σ w·d·s / Σ w                                       ∈ [-1, 1]
consistency   = |Σ w·d·s| / Σ w·|s|
coverage      = 1 − exp(−Σ w / 3)
confidence    = coverage × consistency
bias          = BULLISH if score ≥ 0.15, BEARISH if score ≤ −0.15, else NEUTRAL
```

An item whose summary does not cite a stored article is rejected and counted
in `rejected_items`.

## Agent 7 — Risk (`app/agents/risk/agent.py`, `config/risk.yaml`)

Agent 7 produces no score. It sizes the trade and returns explicit pass/fail
limit checks; `approved` is true only if every check passes.

```
budget   = equity × 1%
distance = |entry − stop|          stop = explicit (structure) or entry ∓ 2 × ATR(14)
units    = floor(budget / (distance × quote→account rate) / step) × step
           step: 1 share (stocks), 1,000 units (FX micro lot)
pip      = 0.01 (JPY quote) or 0.0001;  pip value per lot = pip × 100,000 × quote→account
```

Checks:

- **position_size:** units must be at least the minimum unit.
- **max_risk_per_trade:** actual risk ≤ 2% of equity.
- **max_total_open_risk:** open risk on existing positions plus the new risk ≤ 6%.
- **max_drawdown:** drawdown from peak ≤ 10%. A breach sets `drawdown_breached`, which forces HOLD.
- **max_sector_exposure (stocks):** sector notional ≤ 30% of equity.
- **max_currency_exposure (FX):** net notional in any one currency ≤ 3× equity.
- **correlated_risk:** the combined risk of positions with direction-adjusted
  60-day return correlation ≥ 0.7, plus the new trade, must not exceed 3%.

`risk_reward_ratio` = (structure target − entry) / distance when a structure
target is supplied. Otherwise it is the largest R target (`rr_basis` says
which).

## Agent 5 — Strategy research (`app/agents/strategy/agent.py`, `config/backtest.yaml`)

Status is VALIDATED only if every check passes; otherwise REJECTED, with the
failing checks listed in `reasons`.

| Check | Rule |
|---|---|
| min_trades_in_sample | IS trades ≥ 100 |
| min_trades_out_of_sample | holdout trades ≥ 30 |
| oos_to_is_sharpe | IS Sharpe > 0 and OOS Sharpe ≥ 0.5 × IS Sharpe |
| walk_forward_efficiency | mean test CAGR / mean train CAGR ≥ 0.5 (5 rolling windows inside IS) |
| profitable_windows | ≥ 60% of walk-forward test windows have a positive return |
| parameter_stability | shifting each numeric parameter ±20% keeps IS Sharpe ≥ 0.5 × base (base > 0) |
| monte_carlo_drawdown_p95 | 95th percentile max drawdown over 1,000 trade-order reshuffles ≤ 25% |
| deflated_sharpe | DSR ≥ 0.95 given N = number of grid combinations tried |

Deflated Sharpe Ratio (Bailey & López de Prado), using per-period Sharpe
ratios, N trials and T in-sample returns:

```
SR0 = sqrt(Var[SR_trials]) × ((1 − γ) Φ⁻¹(1 − 1/N) + γ Φ⁻¹(1 − 1/(N·e)))
DSR = Φ( (SR − SR0) √(T − 1) / √(1 − skew·SR + (kurtosis − 1)/4 · SR²) )
```

Metrics are computed on the close-marked equity curve and annualised with the
observed bars per year: CAGR, Sharpe, Sortino, max drawdown, profit factor,
expectancy, win rate, average R multiple, trade count and exposure %.

## Agent 6 — Forecasting (`app/agents/forecast/agent.py`, `config/forecast.yaml`)

Probabilities only. The classes over horizon h = 5 bars use band
b = 1.0 × ATR(14) / close at the origin: bullish if the return > +b, bearish
if < −b, otherwise neutral.

| Model | How it estimates |
|---|---|
| baseline | historical h-bar forward returns at bars in the same trend × volatility regime as now (Agent 2); all history if fewer than 50 samples |
| garch | GARCH(1,1) on log returns (`arch`); h-step variance = sum of the variance forecasts; normal model of the h-bar return |
| bootstrap | 4,000 paths resampled from the last 500 one-bar log returns (fixed seed) |

**Evaluation.** 60 rolling origins, one horizon apart; each model is re-fitted
on data up to the origin.

```
Brier      = mean over origins of Σ_classes (p − outcome)²
drop rule  = a model with Brier > baseline Brier is excluded from the ensemble
ensemble   = average probabilities and quantiles of the kept models
reference  = climatology: historical class frequencies at each origin
ECE        = Σ_bins (n_b / N) |mean predicted − observed|   (bullish and bearish pooled, 5 bins)
calibrated = origins ≥ 30 and ECE ≤ 0.10
confidence = max(0, 1 − Brier_ensemble / Brier_reference) × (1 if calibrated else 0.5)
```

## Agent 8 — Master decision (`app/agents/decision/agent.py`, `config/decision.yaml`)

**Component values,** each in [−1, 1]:

- technical: sign(bias) × confidence
- strategy: signal direction × min(1, DSR), when the signal is actionable
- forecast: (P(bullish) − P(bearish)) × confidence
- fundamental: sign(bias) × confidence
- sentiment: sign(bias) × confidence

```
score            = 0.25·technical + 0.25·strategy + 0.20·forecast + 0.15·fundamental + 0.15·sentiment
confidence_score = min(1, |score|) × share of non-zero components agreeing with sign(score)
```

**Action,** first match wins:

1. stale data → HOLD
2. drawdown breached → HOLD
3. no actionable validated signal → WATCHLIST if a validated strategy exists
   and |score| ≥ 0.15, else HOLD
4. score against the signal → HOLD
5. risk not approved, or R:R < 1.5 → HOLD
6. |score| < 0.25 → WATCHLIST if ≥ 0.15, else HOLD
7. high-impact event or earnings within −2h / +24h → WATCHLIST
8. LONG / SHORT
