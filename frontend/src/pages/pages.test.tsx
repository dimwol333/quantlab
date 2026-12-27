import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import * as fx from "../fixtures";
import { mockFetch, page, renderApp } from "../test-utils";

const V1 = "/api/v1";

describe("login", () => {
  it("shows the login form, reports errors and signs in", async () => {
    let attempts = 0;
    mockFetch({
      [`POST ${V1}/auth/token`]: () => (++attempts === 1
        ? { status: 401, body: { detail: "Incorrect username or password" } }
        : { body: { access_token: "jwt", token_type: "bearer" } }),
      [`GET ${V1}/market-data/series`]: [],
      [`GET ${V1}/market-data/providers`]: [],
      [`GET ${V1}/market-data/economic-events`]: page([]),
      [`GET ${V1}/recommendations`]: page([]),
    });
    renderApp("/", { authed: false });
    expect(screen.getByRole("note")).toHaveTextContent("never places orders");
    await userEvent.type(screen.getByLabelText("Password"), "wrong");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Incorrect username or password");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Market Overview" })).toBeInTheDocument();
    expect(sessionStorage.getItem("quantlab.token")).toBe("jwt");
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(screen.getByRole("form", { name: "login" })).toBeInTheDocument();
  });

  it("drops the token when the API answers 401", async () => {
    mockFetch({ [`GET ${V1}/market-data/series`]: () => ({ status: 401, body: { detail: "expired" } }) });
    renderApp("/");
    expect(await screen.findByRole("form", { name: "login" })).toBeInTheDocument();
  });
});

describe("market overview", () => {
  it("lists recommendations, events, series and providers", async () => {
    mockFetch({
      [`GET ${V1}/market-data/series`]: [{ symbol: "EUR_USD", asset_class: "FX", timeframe: "1d", source: "oanda",
        bar_count: 750, first_ts: "2021-01-01T00:00:00Z", last_ts: "2024-06-05T00:00:00Z", open_gaps: 1 }],
      [`GET ${V1}/market-data/providers`]: [{ name: "oanda", capability: "ohlcv", enabled: false, reason: "no API key" }],
      [`GET ${V1}/market-data/economic-events`]: page([{ source: "fixture", event_name: "Nonfarm Payrolls", country: "US",
        currency: "USD", impact: "HIGH", scheduled_at: "2024-06-07T12:30:00Z", actual: null, forecast: null, previous: null }]),
      [`GET ${V1}/recommendations`]: page([fx.recommendation]),
    });
    renderApp("/");
    expect(await screen.findByText(/Nonfarm Payrolls/)).toBeInTheDocument();
    expect(await screen.findByText("750")).toBeInTheDocument();
    expect(screen.getByText("no API key")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "LONG" })).toHaveAttribute("href", "/recommendations/rec-1");
  });

  it("shows empty states and errors", async () => {
    mockFetch({
      [`GET ${V1}/market-data/series`]: [],
      [`GET ${V1}/market-data/providers`]: () => ({ status: 500, body: { detail: "boom" } }),
      [`GET ${V1}/market-data/economic-events`]: page([]),
      [`GET ${V1}/recommendations`]: page([]),
    });
    renderApp("/");
    expect(await screen.findByText(/No bars stored yet/)).toBeInTheDocument();
    expect(await screen.findByText("500: boom")).toBeInTheDocument();
    expect(screen.getByText(/No high-impact events/)).toBeInTheDocument();
    expect(screen.getByText(/No recommendations yet/)).toBeInTheDocument();
  });
});

describe("symbol analysis", () => {
  const routes = {
    [`GET ${V1}/market-data/symbols`]: page([{ ticker: "EUR_USD", asset_class: "FX", name: null, exchange: null,
      currency: "USD", base_currency: "EUR", quote_currency: "USD", sector: null, is_active: true }]),
    [`GET ${V1}/market-data/ohlcv`]: (url: URL) => (url.searchParams.get("limit") === "1"
      ? { body: { ...page(fx.bars.slice(0, 1)), total: 3 } } : { body: page(fx.bars) }),
    [`GET ${V1}/analysis/indicators`]: page([{ ts: fx.bars[2]!.ts, adjusted: false, values: { sma_20: 1.081 } }]),
    [`GET ${V1}/analysis/technical/latest`]: fx.run(fx.technical),
    [`GET ${V1}/analysis/fundamental/latest`]: fx.run(fx.fundamental),
    [`GET ${V1}/news/sentiment/latest`]: fx.run(fx.sentiment),
    [`POST ${V1}/forecasts`]: fx.run(fx.forecast),
    [`POST ${V1}/analysis/technical`]: () => ({ status: 422, body: { detail: "not enough bars" } }),
    [`POST ${V1}/analysis/fundamental`]: fx.run(fx.fundamental),
    [`POST ${V1}/news/sentiment`]: fx.run(fx.sentiment),
  };

  it("renders candles with indicators and S/R plus every agent panel", async () => {
    const fetchMock = mockFetch(routes);
    renderApp("/forex");
    const chart = await screen.findByTestId("candles");
    await waitFor(() => expect(chart).toHaveAttribute("data-traces", "candlestick,scatter"));
    expect(screen.getByText(/Support: 1.07 · Resistance: 1.1/)).toBeInTheDocument();
    expect(screen.getByText(/Rate differential favours USD/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "ECB holds rates" })).toHaveAttribute("target", "_blank");

    await userEvent.click(screen.getByRole("button", { name: "Run forecast" }));
    expect(await screen.findByLabelText("probabilities")).toHaveTextContent("45%");
    expect(screen.getByText(/garch kept, bootstrap dropped/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Run technical" }));
    expect(await screen.findByText("422: not enough bars")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Run fundamental" }));
    await userEvent.click(screen.getByRole("button", { name: "Run sentiment" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u, i]) =>
      String(u).includes("/news/sentiment") && (i as RequestInit | undefined)?.method === "POST")).toBe(true));

    await userEvent.selectOptions(screen.getByLabelText("timeframe"), "4h");
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).includes("timeframe=4h"))).toBe(true));
  });

  it("shows empty states when nothing is stored", async () => {
    mockFetch({
      ...routes,
      [`GET ${V1}/market-data/ohlcv`]: page([]),
      [`GET ${V1}/analysis/technical/latest`]: () => ({ status: 404, body: { detail: "none" } }),
      [`GET ${V1}/analysis/fundamental/latest`]: () => ({ status: 404, body: { detail: "none" } }),
      [`GET ${V1}/news/sentiment/latest`]: () => ({ status: 404, body: { detail: "none" } }),
    });
    renderApp("/forex");
    expect(await screen.findByText(/No bars stored for EUR_USD 1d/)).toBeInTheDocument();
    expect(await screen.findByText(/No technical analysis stored yet/)).toBeInTheDocument();
    expect(await screen.findByText(/No fundamental analysis stored yet/)).toBeInTheDocument();
    expect(await screen.findByText(/No sentiment run stored yet/)).toBeInTheDocument();
  });

  it("explains an empty universe", async () => {
    mockFetch({ [`GET ${V1}/market-data/symbols`]: page([]) });
    renderApp("/forex");
    expect(await screen.findByText("No FX symbols in the universe.")).toBeInTheDocument();
  });
});

describe("news center", () => {
  it("links every article to its source in a new tab and filters", async () => {
    const fetchMock = mockFetch({
      [`GET ${V1}/news`]: (url: URL) => ({ body: { ...page([fx.article, { ...fx.article, id: 8, sentiment: null,
        sources: [{ ...fx.article.sources[0]!, url: "https://news.example/other" }] }]), total: 60,
        offset: Number(url.searchParams.get("offset") ?? 0) } }),
    });
    renderApp("/news");
    const items = await screen.findAllByTestId("article");
    expect(items).toHaveLength(2);
    for (const item of items) {
      for (const link of within(item).getAllByRole("link")) {
        expect(link).toHaveAttribute("target", "_blank");
        expect(link.getAttribute("href")).toMatch(/^https:\/\/news\.example\//);
      }
    }
    expect(screen.getByText(/Not scored yet/)).toBeInTheDocument();
    expect(screen.getByText(/cites article 7/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).includes("offset=25"))).toBe(true));
    await userEvent.click(screen.getByRole("button", { name: "Previous" }));
    await userEvent.selectOptions(screen.getByLabelText("impact"), "HIGH");
    await userEvent.type(screen.getByPlaceholderText("e.g. XAU_USD"), "eur");
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).includes("impact=HIGH"))).toBe(true));
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("symbol=EUR"))).toBe(true);
  });

  it("shows an empty state", async () => {
    mockFetch({ [`GET ${V1}/news`]: page([]) });
    renderApp("/news");
    expect(await screen.findByText("No articles match.")).toBeInTheDocument();
  });
});

describe("strategy lab", () => {
  it("validates the grid, starts a backtest job and links to the result", async () => {
    let polls = 0;
    const fetchMock = mockFetch({
      [`GET ${V1}/strategies`]: [fx.strategy],
      [`GET ${V1}/market-data/symbols`]: page([{ ticker: "EUR_USD" }]),
      [`POST ${V1}/backtests`]: () => ({ status: 202, body: { job_id: "job-123456789", status: "PENDING", poll_url: "" } }),
      [`GET ${V1}/jobs/job-123456789`]: () => ({ body: { id: "job-123456789", job_type: "backtest", params: {},
        created_at: "", finished_at: null, error: null,
        ...(++polls < 2 ? { status: "RUNNING", result: null }
          : { status: "SUCCEEDED", result: { backtest_id: "bt-1", status: "REJECTED" } }) } }),
    });
    renderApp("/strategy-lab");
    const grid = await screen.findByLabelText("grid");
    await waitFor(() => expect(grid).toHaveValue(JSON.stringify(fx.strategy.default_grid, null, 2)));
    expect(screen.getByText(/version 1.0.0 \(abc123\)/)).toBeInTheDocument();

    fireEvent.change(grid, { target: { value: "{not json" } });
    await userEvent.click(screen.getByRole("button", { name: "Run backtest" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Grid must be valid JSON");

    fireEvent.change(grid, { target: { value: '{"fast": [10], "slow": [50]}' } });
    await userEvent.click(screen.getByLabelText("avoid news"));
    await userEvent.click(screen.getByRole("button", { name: "Run backtest" }));
    const link = await screen.findByRole("link", { name: "open backtest" }, { timeout: 4000 });
    expect(link).toHaveAttribute("href", "/backtests/bt-1");
    expect(screen.getByTestId("job-status")).toHaveTextContent("SUCCEEDED");
    const post = fetchMock.mock.calls.find(([, i]) => (i as RequestInit | undefined)?.method === "POST");
    expect(JSON.parse(String((post?.[1] as RequestInit).body))).toEqual({
      strategy: "sma_crossover", symbol: "EUR_USD", timeframe: "1d", grid: { fast: [10], slow: [50] }, avoid_news: true });
  });
});

describe("backtesting dashboard", () => {
  it("lists backtests and filters by status", async () => {
    const fetchMock = mockFetch({ [`GET ${V1}/backtests`]: page([fx.backtest]) });
    renderApp("/backtests");
    expect(await screen.findByRole("link", { name: "sma_crossover" })).toHaveAttribute("href", "/backtests/bt-1");
    await userEvent.selectOptions(screen.getByLabelText("status"), "VALIDATED");
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).includes("status=VALIDATED"))).toBe(true));
  });

  it("shows the empty state", async () => {
    mockFetch({ [`GET ${V1}/backtests`]: page([]) });
    renderApp("/backtests");
    expect(await screen.findByText(/No backtests yet/)).toBeInTheDocument();
  });

  it("renders checks, metrics, charts, robustness and trades", async () => {
    mockFetch({
      [`GET ${V1}/backtests/bt-1`]: fx.backtest,
      [`GET ${V1}/backtests/bt-1/equity`]: page([{ ts: "2021-01-01T00:00:00Z", equity: "100000", drawdown: 0 }]),
      [`GET ${V1}/backtests/bt-1/trades`]: page([{ seq: 1, segment: "IS", direction: "LONG", entry_ts: "2021-02-01T00:00:00Z",
        exit_ts: "2021-02-10T00:00:00Z", units: 1000, entry_price: "1.2", exit_price: "1.21", net_pnl: "-5", r_multiple: -0.1,
        exit_reason: "STOP" }]),
    });
    renderApp("/backtests/bt-1");
    expect(await screen.findByText("Holdout Sharpe below threshold")).toBeInTheDocument();
    expect(screen.getByText("FAIL")).toBeInTheDocument();
    expect(screen.getAllByText("∞ (no losses)")).toHaveLength(2);
    expect(await screen.findByTestId("equity")).toBeInTheDocument();
    expect(screen.getByTestId("heatmap")).toHaveAttribute("data-traces", "heatmap");
    expect(screen.getByText(/collapses under ±20% shifts/)).toBeInTheDocument();
    expect(screen.getByText("UPTREND")).toBeInTheDocument();
    expect(screen.getByText("NEAR_NEWS")).toBeInTheDocument();
    expect(screen.getByText(/entries around high-impact news skipped/)).toBeInTheDocument();
    expect(screen.getByTestId("warnings")).toHaveTextContent("red-folder news list ends 2025-04-07");
    expect(await screen.findByText("STOP")).toBeInTheDocument();
  });

  it("reports a missing backtest", async () => {
    mockFetch({});
    renderApp("/backtests/nope");
    expect(await screen.findByText(/404: no mock/)).toBeInTheDocument();
  });
});

describe("market scan", () => {
  const entry = (over: Record<string, unknown>) => ({
    backtest_id: "bt-1", symbol: "XAU_USD", asset_class: "FX", strategy: "trend_pullback", timeframe: "1d",
    status: "VALIDATED", checks_passed: 8, checks_total: 8, failed_checks: [], oos_sharpe: 1.234,
    oos_total_return: 0.18, oos_trades: 42, is_trades: 160, deflated_sharpe: 0.97, params: {},
    avoid_news: false, data_end: "2026-12-01T00:00:00Z", created_at: "2026-12-02T00:00:00Z", ...over,
  });

  it("runs a scan, shows progress and ranks results", async () => {
    let polls = 0;
    const fetchMock = mockFetch({
      [`GET ${V1}/backtests/leaderboard`]: (url: URL) => ({
        body: url.searchParams.get("status") === "VALIDATED" ? [entry({})] : polls >= 2 ? [entry({}),
          entry({ backtest_id: "bt-3", symbol: "GBP_USD", status: "REJECTED", checks_passed: 2 }),
          entry({ backtest_id: "bt-2", symbol: "EUR_USD", strategy: "macd_trend", status: "REJECTED",
            checks_passed: 5, failed_checks: ["deflated_sharpe", "walk_forward_efficiency"], oos_sharpe: null })] : [entry({}),
          entry({ backtest_id: "bt-2", symbol: "EUR_USD", strategy: "macd_trend", status: "REJECTED",
            checks_passed: 5, failed_checks: ["deflated_sharpe", "walk_forward_efficiency"], oos_sharpe: null })],
      }),
      [`POST ${V1}/backtests/scan`]: () => ({ status: 202, body: { job_id: "scan-1", status: "PENDING", poll_url: "" } }),
      [`GET ${V1}/jobs/scan-1`]: () => ({ body: { id: "scan-1", job_type: "scan", params: {}, error: null,
        created_at: "", finished_at: null,
        ...(++polls < 2 ? { status: "RUNNING", result: { done: 3, total: 10, VALIDATED: 1, REJECTED: 2, ERROR: 0 } }
          : { status: "SUCCEEDED", result: { done: 10, total: 10, VALIDATED: 1, REJECTED: 8, ERROR: 1 } }) } }),
    });
    renderApp("/scan");
    const table = await screen.findByTestId("leaderboard");
    expect(within(table).getAllByRole("row")).toHaveLength(3);
    expect(screen.getByText(/1 of 2 validated/)).toBeInTheDocument();
    expect(within(table).getByRole("link", { name: "trend_pullback" })).toHaveAttribute("href", "/backtests/bt-1");
    expect(within(table).getByText("deflated_sharpe, walk_forward_efficiency")).toBeInTheDocument();
    expect(within(table).getByText("5/8")).toBeInTheDocument();

    await userEvent.selectOptions(screen.getByLabelText("timeframe"), "4h");
    await userEvent.click(screen.getByLabelText("avoid news"));
    await userEvent.click(screen.getByRole("button", { name: "Run scan" }));
    expect(await screen.findByText(/3 \/ 10 backtests/)).toBeInTheDocument();
    expect(await screen.findByText(/10 \/ 10 backtests/, undefined, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.getByTestId("scan-status")).toHaveTextContent("Scan SUCCEEDED");
    // the table reloads when the scan ends
    await waitFor(() => expect(within(screen.getByTestId("leaderboard")).getAllByRole("row")).toHaveLength(4));
    const post = fetchMock.mock.calls.find(([u]) => String(u).endsWith("/backtests/scan"));
    expect(JSON.parse(String((post?.[1] as RequestInit).body))).toEqual({ timeframe: "4h", avoid_news: true });

    await userEvent.click(screen.getByLabelText("only validated"));
    await waitFor(() => expect(within(screen.getByTestId("leaderboard")).getAllByRole("row")).toHaveLength(2));
  });

  it("shows an empty state", async () => {
    mockFetch({ [`GET ${V1}/backtests/leaderboard`]: [] });
    renderApp("/scan");
    expect(await screen.findByText(/No backtests on this timeframe yet/)).toBeInTheDocument();
  });
});

describe("liquidity setups", () => {
  it("lists sweeps with levels and charts the selected one", async () => {
    const fetchMock = mockFetch({
      [`GET ${V1}/setups/sweeps`]: (url: URL) => ({
        body: url.searchParams.get("strategy") === "session_sweep" ? [] : [
          fx.sweep,
          { ...fx.sweep, symbol: "XAU_USD", direction: "LONG", swept_side: "SELLSIDE", rr_below_min: true, risk_reward: 0.8,
            status: "PENDING", filled_at: null, backtest_status: "REJECTED", backtest_id: "bt-9" },
        ],
      }),
      [`GET ${V1}/market-data/ohlcv`]: (url: URL) => ({
        body: url.searchParams.get("limit") === "1" ? { ...page(fx.bars.slice(0, 1)), total: 3 } : page(fx.bars),
      }),
    });
    renderApp("/setups");
    const table = await screen.findByTestId("sweeps");
    expect(within(table).getAllByRole("row")).toHaveLength(3);
    expect(within(table).getByText("buyside 1.0912")).toBeInTheDocument();
    expect(within(table).getByText("1.0895")).toBeInTheDocument();
    expect(within(table).getByText("1.0895").closest("tr")).toHaveTextContent("active");
    expect(within(table).getByText("pending (fills at next open)")).toBeInTheDocument();
    expect(within(table).getByRole("link", { name: "REJECTED" })).toHaveAttribute("href", "/backtests/bt-9");
    expect(screen.getByText(/pending: the entry is the next bar's open/)).toBeInTheDocument();
    expect(within(table).getByText("0.80 ⚠")).toHaveClass("neg");
    expect(screen.getByText(/R:R below the strategy's minimum at the actual entry/)).toBeInTheDocument();

    // first row is charted by default, with a warning that it is not backtested
    expect(await screen.findByTestId("sweep-chart")).toHaveAttribute(
      "data-traces", "candlestick,scatter,scatter,scatter,scatter,scatter,scatter");
    expect(screen.getByText(/has not been backtested on EUR_USD 1d/)).toBeInTheDocument();
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain("strategy=asia_sweep_trend");
    const barCall = fetchMock.mock.calls.find(([u]) => String(u).includes("/market-data/ohlcv"));
    expect(String(barCall?.[0])).toContain("adjusted=false");

    await userEvent.click(screen.getByRole("button", { name: "chart XAU_USD" }));
    expect(await screen.findByText(/was REJECTED in backtesting on XAU_USD 1d/)).toBeInTheDocument();

    await userEvent.selectOptions(screen.getByLabelText("within"), "50");
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).includes("within=50"))).toBe(true));
    await userEvent.selectOptions(screen.getByLabelText("strategy"), "session_sweep");
    expect(await screen.findByText(/No sweeps in the last 50 bars on 1h/)).toBeInTheDocument();
  });
});

describe("risk monitor", () => {
  it("shows portfolios, records positions and assesses a trade", async () => {
    const fetchMock = mockFetch({
      [`GET ${V1}/risk/portfolios`]: [fx.portfolio, { ...fx.portfolio, id: 2, name: "second", open_positions: [] }],
      [`POST ${V1}/risk/portfolios`]: { ...fx.portfolio, id: 3 },
      [`POST ${V1}/risk/portfolios/1/positions`]: { id: 9 },
      [`POST ${V1}/risk/assess`]: fx.run(fx.risk),
    });
    renderApp("/risk");
    expect(await screen.findByText(/drawdown 5.0%/)).toBeInTheDocument();
    expect(screen.getByText("AAPL")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Create portfolio" }));
    const form = screen.getByRole("form", { name: "add position" });
    await userEvent.type(within(form).getByPlaceholderText("symbol"), "msft");
    await userEvent.type(within(form).getByPlaceholderText("units"), "5");
    await userEvent.type(within(form).getByPlaceholderText("entry"), "400");
    await userEvent.type(within(form).getByPlaceholderText("stop"), "380");
    await userEvent.click(screen.getByRole("button", { name: "Record paper position" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).endsWith("/portfolios/1/positions"))).toBe(true));

    const assess = screen.getByRole("form", { name: "assess" });
    await userEvent.type(within(assess).getByLabelText("Symbol"), "eur_usd");
    await userEvent.type(within(assess).getByLabelText("Entry (optional)"), "1.082");
    await userEvent.click(screen.getByRole("button", { name: "Assess" }));
    const result = await screen.findByTestId("risk-result");
    expect(result).toHaveTextContent("APPROVED");
    expect(result).toHaveTextContent("(0.83 lots)");
    expect(result).toHaveTextContent("max_risk_per_trade");
    const body = JSON.parse(String((fetchMock.mock.calls.find(([u]) => String(u).endsWith("/risk/assess"))?.[1] as RequestInit).body));
    expect(body).toEqual({ symbol: "EUR_USD", direction: "LONG", portfolio_id: 1, entry_price: "1.082" });

    await userEvent.selectOptions(screen.getByLabelText("portfolio"), "2");
    expect(await screen.findByText("No open positions.")).toBeInTheDocument();
  });

  it("assesses without a portfolio", async () => {
    const fetchMock = mockFetch({
      [`GET ${V1}/risk/portfolios`]: [],
      [`POST ${V1}/risk/assess`]: () => ({ status: 422, body: { detail: "no bars for XYZ" } }),
    });
    renderApp("/risk");
    expect(await screen.findByText("No portfolios yet.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Symbol"), "xyz");
    await userEvent.click(screen.getByRole("button", { name: "Assess" }));
    expect(await screen.findByText("422: no bars for XYZ")).toBeInTheDocument();
    const body = JSON.parse(String((fetchMock.mock.calls.find(([u]) => String(u).endsWith("/risk/assess"))?.[1] as RequestInit).body));
    expect(body).toEqual({ symbol: "XYZ", direction: "LONG", equity: "100000", account_currency: "USD" });
  });
});

describe("trade journal", () => {
  it("shows the verdict, adds, closes, deletes and exports trades", async () => {
    const open = { ...fx.journalTrade, id: 2, status: "OPEN", exit_time: null, exit_price: null, r_multiple: null,
      risk_pct: null, followed_plan: false, account: "LIVE", direction: "SHORT" };
    const fetchMock = mockFetch({
      [`GET ${V1}/journal/trades`]: page([fx.journalTrade, open]),
      [`GET ${V1}/journal/stats`]: fx.journalStats,
      [`GET ${V1}/journal/setups`]: ["4h range sweep"],
      [`GET ${V1}/market-data/symbols`]: page([{ ticker: "XAU_USD" }, { ticker: "EUR_USD" }]),
      [`POST ${V1}/journal/trades`]: () => ({ status: 201, body: fx.journalTrade }),
      [`PATCH ${V1}/journal/trades/2`]: { ...open, status: "CLOSED" },
      [`DELETE ${V1}/journal/trades/1`]: () => ({ status: 204, body: null }),
      [`GET ${V1}/journal/export.csv`]: "id,symbol",
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    renderApp("/journal");
    const stats = await screen.findByTestId("journal-stats");
    expect(within(stats).getByRole("status")).toHaveTextContent("Too few closed trades");
    expect(screen.getByTestId("journal-rules")).toHaveTextContent("1 trade(s) risked more than 1%");
    expect(screen.getByTestId("journal-rules")).toHaveTextContent("1 trade(s) without risk amount");
    const table = await screen.findByTestId("journal-trades");
    expect(table).toHaveTextContent("+2.00");
    expect(table).toHaveTextContent("1.00%");

    const form = screen.getByRole("form", { name: "add trade" });
    await userEvent.type(within(form).getByLabelText("setup"), "4h range sweep");
    await userEvent.type(within(form).getByLabelText("entry price"), "2300");
    await userEvent.type(within(form).getByLabelText("stop price"), "2290");
    await userEvent.type(within(form).getByLabelText("target price"), "2320");
    await userEvent.type(within(form).getByLabelText("risk amount"), "5");
    fireEvent.change(within(form).getByLabelText("new exit time"), { target: { value: "2024-06-03T16:00" } });
    await userEvent.type(within(form).getByLabelText("new exit price"), "2320");
    await userEvent.click(within(form).getByLabelText("followed plan"));
    await userEvent.click(screen.getByRole("button", { name: "Add trade" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u, i]) => String(u).endsWith("/journal/trades")
      && (i as RequestInit | undefined)?.method === "POST")).toBe(true));
    const sent = JSON.parse(String((fetchMock.mock.calls.find(([, i]) => (i as RequestInit | undefined)?.method === "POST")?.[1] as RequestInit).body));
    expect(sent).toMatchObject({ symbol: "XAU_USD", account: "DEMO", setup: "4h range sweep", entry_price: "2300",
      target_price: "2320", risk_amount: "5", exit_price: "2320", followed_plan: false });
    expect(sent).not.toHaveProperty("pnl");

    await userEvent.click(screen.getByRole("button", { name: "Close…" }));
    const close = screen.getByRole("form", { name: "close trade 2" });
    await userEvent.type(within(close).getByLabelText("exit price"), "2310");
    await userEvent.type(within(close).getByLabelText("P/L"), "-5");
    await userEvent.click(within(close).getByRole("button", { name: "Save exit" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).endsWith("/journal/trades/2"))).toBe(true));

    await userEvent.click(screen.getByRole("button", { name: "delete trade 1" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([, i]) => (i as RequestInit | undefined)?.method === "DELETE")).toBe(true));

    await userEvent.selectOptions(screen.getByLabelText("account filter"), "LIVE");
    await userEvent.selectOptions(screen.getByLabelText("setup filter"), "4h range sweep");
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).includes("stats?account=LIVE&setup="))).toBe(true));
    await userEvent.click(screen.getByRole("button", { name: "Export CSV" }));
    await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalled());
  });

  it("shows the empty state and API errors", async () => {
    mockFetch({
      [`GET ${V1}/journal/trades`]: page([]),
      [`GET ${V1}/journal/stats`]: () => ({ status: 500, body: { detail: "boom" } }),
      [`GET ${V1}/journal/setups`]: [],
      [`GET ${V1}/market-data/symbols`]: page([]),
      [`POST ${V1}/journal/trades`]: () => ({ status: 422, body: { detail: "stop must be below entry for a LONG" } }),
    });
    renderApp("/journal");
    expect(await screen.findByText(/No trades yet/)).toBeInTheDocument();
    expect(await screen.findByText(/boom/)).toBeInTheDocument();
    const form = screen.getByRole("form", { name: "add trade" });
    await userEvent.type(within(form).getByLabelText("setup"), "x");
    await userEvent.type(within(form).getByLabelText("entry price"), "1");
    await userEvent.type(within(form).getByLabelText("stop price"), "2");
    await userEvent.click(screen.getByRole("button", { name: "Add trade" }));
    expect(await screen.findByText(/stop must be below entry/)).toBeInTheDocument();
  });
});

describe("recommendations", () => {
  it("runs the pipeline and lists recommendations with failed gates", async () => {
    const fetchMock = mockFetch({
      [`GET ${V1}/recommendations`]: page([fx.recommendation]),
      [`POST ${V1}/recommendations/run`]: () => ({ status: 202, body: { job_id: "job-abcdefgh", status: "PENDING", poll_url: "" } }),
      [`GET ${V1}/jobs/job-abcdefgh`]: { id: "job-abcdefgh", job_type: "pipeline", status: "SUCCEEDED", params: {},
        result: { recommendation_id: "rec-1" }, error: null, created_at: "", finished_at: "" },
    });
    renderApp("/recommendations");
    expect(await screen.findByText("event_risk")).toBeInTheDocument();
    expect(screen.getByText("validated")).toBeInTheDocument();
    await userEvent.type(screen.getByPlaceholderText(/symbol, e.g./), "eur_usd");
    await userEvent.selectOptions(screen.getByLabelText("pipeline timeframe"), "4h");
    await userEvent.click(screen.getByRole("button", { name: "Run pipeline" }));
    const runCall = fetchMock.mock.calls.find(([u]) => String(u).endsWith("/recommendations/run"));
    expect(JSON.parse(String((runCall?.[1] as RequestInit).body))).toEqual({ symbol: "EUR_USD", timeframe: "4h" });
    expect(await screen.findByRole("link", { name: "open recommendation" })).toHaveAttribute("href", "/recommendations/rec-1");
    expect(screen.getByTestId("pipeline-status")).toHaveTextContent("SUCCEEDED");
    await userEvent.selectOptions(screen.getByLabelText("action"), "SHORT");
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).includes("action=SHORT"))).toBe(true));
  });

  it("shows the empty list", async () => {
    mockFetch({ [`GET ${V1}/recommendations`]: page([]) });
    renderApp("/recommendations");
    expect(await screen.findByText("No recommendations.")).toBeInTheDocument();
  });

  it("shows the full reasoning, score breakdown, gates and replays", async () => {
    mockFetch({
      [`GET ${V1}/recommendations/rec-1`]: fx.recommendation,
      [`GET ${V1}/recommendations/rec-1/replay`]: { reproducible: true, differences: [], stored_outputs_unchanged: true, action: "LONG" },
    });
    renderApp("/recommendations/rec-1");
    expect(await screen.findByText(/MARKET entry 1.082 · stop 1.07 · size 10000 units/)).toBeInTheDocument();
    expect(screen.getByText("TP1 1.1", { exact: false })).toBeInTheDocument();
    expect(screen.getByTestId("score")).toHaveAttribute("data-traces", "bar");
    expect(screen.getByText(/→ WATCHLIST/)).toBeInTheDocument();
    expect(screen.getByText("Technical bias bullish.")).toBeInTheDocument();
    expect(screen.getByText("Research only. Not investment advice.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Trade setup (validated)" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Replay from stored outputs" }));
    expect(await screen.findByTestId("replay")).toHaveTextContent("Reproducible");
  });

  it("shows an unvalidated setup for study on a HOLD", async () => {
    mockFetch({
      [`GET ${V1}/recommendations/rec-3`]: { ...fx.recommendation, id: "rec-3", action: "HOLD",
        setup: { ...fx.recommendation.setup!, direction: "SHORT", validated: false, approved: false,
          basis: "technical bias only; no validated strategy confirms this setup" } },
    });
    renderApp("/recommendations/rec-3");
    const setup = await screen.findByTestId("setup");
    expect(screen.getByRole("heading", { name: "Trade setup (unvalidated, for study)" })).toBeInTheDocument();
    expect(setup).toHaveTextContent("No validated strategy confirms this setup");
    expect(setup).toHaveTextContent("Entry1.082");
    expect(setup).toHaveTextContent("Stop loss1.07");
    expect(setup).toHaveTextContent("Take profit TP11.1 (1.5R)");
    expect(setup).toHaveTextContent("Risk limitsfail");
    expect(screen.queryByText(/Trade plan/)).not.toBeInTheDocument();
  });

  it("explains a missing setup and a validated setup held back by gates", async () => {
    mockFetch({
      [`GET ${V1}/recommendations/rec-4`]: { ...fx.recommendation, id: "rec-4", action: "HOLD", setup: null },
      [`GET ${V1}/recommendations/rec-5`]: { ...fx.recommendation, id: "rec-5", action: "WATCHLIST" },
    });
    const first = renderApp("/recommendations/rec-4");
    expect(await screen.findByText(/technical bias is neutral/)).toBeInTheDocument();
    first.unmount();
    renderApp("/recommendations/rec-5");
    expect(await screen.findByText(/Backed by a validated strategy, but the action is WATCHLIST/)).toBeInTheDocument();
  });

  it("reports a non-reproducible replay for a HOLD", async () => {
    mockFetch({
      [`GET ${V1}/recommendations/rec-2`]: { ...fx.recommendation, id: "rec-2", action: "HOLD" },
      [`GET ${V1}/recommendations/rec-2/replay`]: { reproducible: false, differences: ["score"], stored_outputs_unchanged: true, action: "HOLD" },
    });
    renderApp("/recommendations/rec-2");
    await screen.findByRole("heading", { name: /EUR_USD 1d/ });
    expect(screen.queryByText(/Trade plan/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Replay from stored outputs" }));
    expect(await screen.findByTestId("replay")).toHaveTextContent("Not reproducible: score");
  });

  it("renders the not-found route", async () => {
    mockFetch({});
    renderApp("/nowhere");
    expect(await screen.findByText("Page not found.")).toBeInTheDocument();
  });
});
