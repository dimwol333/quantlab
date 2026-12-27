// End-to-end tests against the `e2e` compose profile: built frontend (nginx) →
// API → Celery worker → quantlab_e2e database seeded with SYNTHETIC data.
import { expect, test, type Page } from "@playwright/test";

const USER = process.env.E2E_USERNAME ?? "admin";
const PASSWORD = process.env.E2E_PASSWORD ?? "e2e-admin-password";

async function login(page: Page) {
  await page.goto("/");
  await page.getByLabel("Username").fill(USER);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Market Overview" })).toBeVisible();
}

test.beforeEach(async ({ page }) => {
  await login(page);
});

test("rejects a wrong password", async ({ page }) => {
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.getByLabel("Password").fill("wrong");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toContainText("401");
});

test("market overview shows stored series and events", async ({ page }) => {
  const data = page.getByRole("region", { name: "Stored market data" });
  await expect(data.getByRole("cell", { name: "EUR_USD" })).toBeVisible();
  await expect(data.getByRole("cell", { name: "synthetic-e2e" }).first()).toBeVisible();
  await expect(page.getByText("Synthetic Nonfarm Payrolls (test)")).toBeVisible();
  await expect(page.getByRole("note")).toContainText("never places orders");
});

test("forex analysis draws candles with indicators and support/resistance", async ({ page }) => {
  await page.getByRole("link", { name: "Forex & Metals" }).click();
  await page.getByLabel("symbol").selectOption("EUR_USD");
  const chart = page.getByTestId("candles");
  await expect(chart.locator(".main-svg").first()).toBeVisible({ timeout: 30_000 });
  await page.getByRole("button", { name: "Run technical" }).click();
  const tech = page.getByRole("region", { name: "Technical (Agent 2)" });
  await expect(tech.getByText(/Support: .* · Resistance:/)).toBeVisible({ timeout: 30_000 });
  // Indicator overlays and S/R lines are drawn once Agent 2 has stored them.
  await expect(chart.getByText("SMA 20", { exact: true })).toBeVisible({ timeout: 30_000 });
  await expect(chart.locator("path[style*='dash']").first()).toBeAttached();

  await page.getByRole("button", { name: "Run forecast" }).click();
  await expect(page.getByLabel("probabilities")).toBeVisible({ timeout: 60_000 });
});

test("gold is analysed on the forex page", async ({ page }) => {
  await page.getByRole("link", { name: "Forex & Metals" }).click();
  await page.getByLabel("symbol").selectOption("XAU_USD");
  await expect(page.getByTestId("candles").locator(".main-svg").first()).toBeVisible({ timeout: 30_000 });
});

test("news center links every article to its source", async ({ page }) => {
  await page.getByRole("link", { name: "News Center" }).click();
  const articles = page.getByTestId("article");
  await expect(articles).toHaveCount(3);
  for (const link of await articles.getByRole("link").all()) {
    await expect(link).toHaveAttribute("href", /^https:\/\/example\.com\/quantlab-e2e\//);
    await expect(link).toHaveAttribute("target", "_blank");
  }
});

test("strategy lab runs a backtest through the worker", async ({ page }) => {
  test.setTimeout(300_000);
  await page.getByRole("link", { name: "Strategy Lab" }).click();
  await page.getByLabel("symbol").selectOption("EUR_USD");
  await expect(page.getByLabel("grid")).not.toHaveValue("");
  await page.getByLabel("avoid news").check();
  await page.getByRole("button", { name: "Run backtest" }).click();
  await expect(page.getByTestId("job-status")).toContainText("SUCCEEDED", { timeout: 240_000 });
  await page.getByRole("link", { name: "open backtest" }).click();
  await expect(page.getByRole("region", { name: "Validation checks" })).toBeVisible();
  await expect(page.getByText(/entries around high-impact news skipped/)).toBeVisible();
  await expect(page.getByTestId("equity").locator(".main-svg").first()).toBeVisible({ timeout: 30_000 });

  await page.getByRole("link", { name: "Backtesting" }).click();
  await expect(page.getByRole("region", { name: "Backtests" }).getByRole("row")).not.toHaveCount(1);
});

test("risk monitor assesses a trade against the paper portfolio", async ({ page }) => {
  await page.getByRole("link", { name: "Portfolio Risk" }).click();
  await expect(page.getByRole("combobox", { name: "portfolio" })).toContainText("e2e-research");
  const form = page.getByRole("form", { name: "assess" });
  await form.getByLabel("Symbol").fill("EUR_USD");
  await form.getByRole("button", { name: "Assess" }).click();
  const result = page.getByTestId("risk-result");
  await expect(result).toBeVisible({ timeout: 30_000 });
  await expect(result).toContainText("max_risk_per_trade");
});

test("recommendation pipeline shows reasoning, gates and a reproducible replay", async ({ page }) => {
  test.setTimeout(240_000);
  await page.getByRole("link", { name: "Recommendations" }).click();
  await page.getByPlaceholder(/symbol, e.g./).fill("EUR_USD");
  await page.getByRole("button", { name: "Run pipeline" }).click();
  await expect(page.getByTestId("pipeline-status")).toContainText("SUCCEEDED", { timeout: 200_000 });
  await page.getByRole("link", { name: "open recommendation" }).click();
  await expect(page.getByRole("region", { name: "Gates" }).getByRole("listitem").first()).toBeVisible();
  await expect(page.getByRole("region", { name: "Reasoning" })).not.toBeEmpty();
  await expect(page.getByTestId("score").locator(".main-svg").first()).toBeVisible({ timeout: 30_000 });
  // Every recommendation carries a sized setup, labelled validated or not.
  await expect(page.getByTestId("setup")).toContainText("Stop loss");
  await page.getByRole("button", { name: "Replay from stored outputs" }).click();
  await expect(page.getByTestId("replay")).toContainText("Reproducible");
});

test("market scan backtests every strategy and ranks the results", async ({ page }) => {
  test.setTimeout(300_000);
  await page.getByRole("link", { name: "Market Scan" }).click();
  await page.getByRole("button", { name: "Run scan" }).click();
  // Only EUR_USD and XAU_USD have (synthetic) bars; the other pairs are reported as data errors.
  await expect(page.getByTestId("scan-status")).toContainText("SUCCEEDED", { timeout: 240_000 });
  const board = page.getByTestId("leaderboard");
  // header + 2 symbols x 18 strategies (the SMT strategy needs silver/GBP_USD bars: error)
  // + the Strategy Lab test's "avoid news" run, ranked separately from the plain one
  await expect(board.getByRole("row")).toHaveCount(38);
  await expect(board.getByText("· no news")).toHaveCount(1);
  await expect(board.getByRole("cell", { name: "EUR_USD" }).first()).toBeVisible();
});

test("liquidity setups list recent sweeps and chart them", async ({ page }) => {
  await page.getByRole("link", { name: "Liquidity Setups" }).click();
  await page.getByLabel("within").selectOption("50");
  const table = page.getByTestId("sweeps");
  const empty = page.getByText(/No sweeps in the last 50 bars/);
  await expect(table.or(empty)).toBeVisible({ timeout: 30_000 });
  if (await table.isVisible()) {
    await expect(table.getByRole("row").nth(1)).toContainText(/LONG|SHORT/);
    await expect(page.getByTestId("sweep-chart").locator(".main-svg").first()).toBeVisible({ timeout: 30_000 });
  }
});

test("trade journal records a closed trade and scores it", async ({ page }) => {
  await page.getByRole("link", { name: "Trade Journal" }).click();
  const form = page.getByRole("form", { name: "add trade" });
  await form.getByLabel("symbol").selectOption("EUR_USD");
  await form.getByLabel("direction").selectOption("LONG");
  await form.getByLabel("setup").fill(`e2e setup ${Date.now()}`);
  await form.getByLabel("entry price").fill("1.0800");
  await form.getByLabel("stop price").fill("1.0780");
  await form.getByLabel("new exit time").fill("2024-06-03T16:00");
  await form.getByLabel("entry time").fill("2024-06-03T12:00");
  await form.getByLabel("new exit price").fill("1.0840");
  await form.getByRole("button", { name: "Add trade" }).click();
  await expect(page.getByTestId("journal-trades")).toContainText("+2.00");
  await expect(page.getByTestId("journal-stats")).toContainText("Too few closed trades");
});
