import { describe, expect, it, vi } from "vitest";

import { ApiError, buildUrl, configureClient, downloadFile, login, request } from "../api/client";
import type { Bar, PriceLevel } from "../api/types";
import { sweep } from "../fixtures";
import { candleFigure, equityFigure, heatmapFigure, journalCurveFigure, levelShapes, scoreFigure, sweepFigure } from "./charts";
import { biasClass, dateTime, day, money, num, pct, price, signed } from "./format";
import { mockFetch } from "../test-utils";

describe("format", () => {
  it("formats numbers, dates and prices", () => {
    expect(pct(0.1234)).toBe("12.3%");
    expect(pct(null)).toBe("—");
    expect(pct(Number.NaN)).toBe("—");
    expect(num(1.23456, 3)).toBe("1.235");
    expect(num(undefined)).toBe("—");
    expect(signed(0.5)).toBe("+0.500");
    expect(signed(-0.25, 2)).toBe("-0.25");
    expect(dateTime("2024-06-03T14:30:00+00:00")).toBe("2024-06-03 14:30Z");
    expect(dateTime(null)).toBe("—");
    expect(day("2024-06-03T14:30:00Z")).toBe("2024-06-03");
    expect(day(undefined)).toBe("—");
    expect(money("1234.5", "USD")).toBe("1,234.5 USD");
    expect(money(null)).toBe("—");
    expect(money("abc")).toBe("—");
    expect(price("1.0850000000")).toBe("1.085");
    expect(price("100.0000")).toBe("100");
    expect(price("42")).toBe("42");
    expect(price(null)).toBe("—");
    expect(biasClass("BULLISH")).toBe("pos");
    expect(biasClass("SHORT")).toBe("neg");
    expect(biasClass("HOLD")).toBe("neutral");
    expect(biasClass("VALIDATED")).toBe("pos");
    expect(biasClass("REJECTED")).toBe("neg");
  });
});

const bar = (ts: string, c: number): Bar => ({
  symbol: "EUR_USD", timeframe: "1d", ts, open: String(c - 1), high: String(c + 1), low: String(c - 2),
  close: String(c), volume: 10, volume_type: "TICK", adjusted: false, source: "x",
});
const level = (p: string, strength = 1): PriceLevel => ({ price: p, touches: 3, last_touch: "", strength });

describe("charts", () => {
  it("builds candles with indicator lines and S/R shapes", () => {
    const bars = [bar("2024-01-01", 10), bar("2024-01-02", 11)];
    const fig = candleFigure(bars, [{ ts: "2024-01-02", adjusted: false, values: { sma_20: 10.5, bb_upper: null } }],
      [level("9", 0.5)], [level("12")]);
    expect(fig.data.map((d) => d.type)).toEqual(["candlestick", "scatter"]);
    expect(fig.data[0]?.close).toEqual([10, 11]);
    expect(fig.data[1]?.name).toBe("SMA 20");
    expect(fig.data[1]?.y).toEqual([null, 10.5]);
    const shapes = fig.layout["shapes"] as { y0: number; line: { color: string; width: number } }[];
    expect(shapes.map((s) => [s.y0, s.line.color])).toEqual([[9, "#2ca02c"], [12, "#d62728"]]);
    expect(levelShapes([], [])).toEqual([]);
    expect(candleFigure([]).data[0]?.name).toBe("price");
  });

  it("marks the sweep, range, entry, stop and target", () => {
    const bars = [bar("2024-06-03T00:00:00Z", 1.09), bar("2024-06-04T00:00:00Z", 1.09)];
    const fig = sweepFigure(bars, sweep);
    expect(fig.data.map((d) => d.mode ?? d.type)).toEqual(
      ["candlestick", "lines", "lines", "lines", "lines", "lines", "markers"]);
    expect(fig.data.slice(1, 6).map((d) => d.name)).toEqual([
      "Range high (buyside liquidity) 1.0912", "Range low (sellside liquidity) 1.0701", "Target 1.0701",
      "Entry 1.0895", "Stop 1.0941"]);
    expect(fig.data[5]?.x).toEqual(["2024-06-03T00:00:00Z", "2024-06-04T00:00:00Z"]);
    const marker = fig.data[6];
    expect(marker?.y).toEqual([1.0935]);
    expect(marker?.marker?.["symbol"]).toBe("triangle-down");
    expect(fig.layout["shapes"]).toEqual([]);
    expect(fig.layout["annotations"]).toBeUndefined();
    const up = sweepFigure([], { ...sweep, direction: "LONG" });
    expect(up.data[6]?.marker?.["symbol"]).toBe("triangle-up");
    expect(up.data[1]?.x).toEqual([sweep.sweep_ts, sweep.sweep_ts]);
  });

  it("builds equity, heatmap and score figures", () => {
    const eq = equityFigure([{ ts: "2024-01-01", equity: "100000", drawdown: 0.1 }]);
    expect(eq.data[0]?.y).toEqual([100000]);
    expect(eq.data[1]?.y).toEqual([-0.1]);
    const hm = heatmapFigure({ x_param: "fast", y_param: "slow", x_values: [5, 10], y_values: [20], sharpe: [[1, null]] });
    expect(hm.data[0]?.x).toEqual(["5", "10"]);
    expect(hm.data[0]?.z).toEqual([[1, null]]);
    expect(scoreFigure([{ agent: "technical", contribution: 0.2 }]).data[0]?.y).toEqual([0.2]);
    const curve = journalCurveFigure([{ ts: "2024-01-01", cum_r: 2 }, { ts: "2024-01-02", cum_r: 1 }]);
    expect(curve.data[0]?.y).toEqual([2, 1]);
    expect(curve.data[0]?.x).toEqual(["2024-01-01", "2024-01-02"]);
  });
});

describe("api client", () => {
  it("builds query strings without empty values", () => {
    expect(buildUrl("/x", { a: 1, b: "", c: null, d: undefined, e: true })).toBe("/x?a=1&e=true");
    expect(buildUrl("/x")).toBe("/x");
  });

  it("sends the bearer token and parses errors", async () => {
    const unauthorized = vi.fn();
    configureClient(() => "tok", unauthorized);
    const fetchMock = mockFetch({
      "GET /ok": { a: 1 },
      "GET /bad": () => ({ status: 422, body: { detail: [{ msg: "field required" }, "other"] } }),
      "GET /denied": () => ({ status: 401, body: { detail: "expired" } }),
      "GET /empty": () => ({ status: 500, body: null }),
    });
    await expect(request("GET", "/ok")).resolves.toEqual({ a: 1 });
    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer tok");
    await expect(request("GET", "/bad")).rejects.toThrow("422: field required; other");
    await expect(request("GET", "/denied")).rejects.toBeInstanceOf(ApiError);
    expect(unauthorized).toHaveBeenCalledOnce();
    await expect(request("GET", "/empty")).rejects.toThrow(/500/);
    await request("POST", "/ok", { json: { x: 1 } }).catch(() => undefined);
    configureClient(() => null, () => undefined);
  });

  it("explains an HTML error page instead of failing to parse it", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html><h1>502 Bad Gateway</h1></html>", { status: 502 })));
    await expect(request("GET", "/x")).rejects.toThrow(/API is not reachable \(HTTP 502\)/);
  });

  it("downloads a file with the token and reports failures", async () => {
    configureClient(() => "tok", () => undefined);
    const fetchMock = mockFetch({ "GET /f.csv": "a,b", "GET /missing.csv": () => ({ status: 404, body: null }) });
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    await downloadFile("/f.csv", "f.csv", { account: "DEMO" });
    expect(String(fetchMock.mock.calls[0]?.[0])).toBe("/f.csv?account=DEMO");
    expect(((fetchMock.mock.calls[0]?.[1] as RequestInit).headers as Record<string, string>).Authorization).toBe("Bearer tok");
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:x");
    await expect(downloadFile("/missing.csv", "m.csv")).rejects.toThrow(/HTTP 404/);
    configureClient(() => null, () => undefined);
    await downloadFile("/f.csv", "f.csv");
  });

  it("logs in with a form-encoded body", async () => {
    const fetchMock = mockFetch({ "POST /api/v1/auth/token": { access_token: "abc", token_type: "bearer" } });
    await expect(login("admin", "pw")).resolves.toBe("abc");
    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(init.body).toBe("username=admin&password=pw");
    expect((init.headers as Record<string, string>)["Content-Type"]).toBe("application/x-www-form-urlencoded");
  });
});
