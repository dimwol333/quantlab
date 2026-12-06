// Pure builders for Plotly figures (unit-tested without a browser).
import type { Bar, EquityPoint, IndicatorRow, PriceLevel, SweepSetup } from "../api/types";

export interface Trace {
  type: string;
  name?: string;
  x?: unknown[];
  y?: unknown[];
  z?: unknown[][];
  open?: number[];
  high?: number[];
  low?: number[];
  close?: number[];
  mode?: string;
  line?: Record<string, unknown>;
  marker?: Record<string, unknown>;
  text?: string[];
  yaxis?: string;
  fill?: string;
  colorscale?: string;
  hovertemplate?: string;
  showlegend?: boolean;
}

export interface Shape {
  type: "line";
  xref: "paper";
  x0: number;
  x1: number;
  yref: "y";
  y0: number;
  y1: number;
  line: { color: string; width: number; dash: string };
}

export interface Figure {
  data: Trace[];
  layout: Record<string, unknown>;
}

export const INDICATOR_LINES: { key: string; label: string; color: string; dash?: string }[] = [
  { key: "sma_20", label: "SMA 20", color: "#1f77b4" },
  { key: "sma_50", label: "SMA 50", color: "#ff7f0e" },
  { key: "sma_200", label: "SMA 200", color: "#7f3fbf" },
  { key: "bb_upper", label: "BB upper", color: "#999999", dash: "dot" },
  { key: "bb_lower", label: "BB lower", color: "#999999", dash: "dot" },
];

/** Horizontal support (green) and resistance (red) lines across the plot. */
export function levelShapes(support: PriceLevel[], resistance: PriceLevel[]): Shape[] {
  const make = (lv: PriceLevel, color: string): Shape => ({
    type: "line", xref: "paper", x0: 0, x1: 1, yref: "y", y0: Number(lv.price), y1: Number(lv.price),
    line: { color, width: 1 + Math.round(lv.strength * 2), dash: "dash" },
  });
  return [...support.map((l) => make(l, "#2ca02c")), ...resistance.map((l) => make(l, "#d62728"))];
}

export function candleFigure(
  bars: Bar[],
  indicators: IndicatorRow[] = [],
  support: PriceLevel[] = [],
  resistance: PriceLevel[] = [],
): Figure {
  const x = bars.map((b) => b.ts);
  const data: Trace[] = [
    {
      type: "candlestick", name: bars[0]?.symbol ?? "price", x,
      open: bars.map((b) => Number(b.open)), high: bars.map((b) => Number(b.high)),
      low: bars.map((b) => Number(b.low)), close: bars.map((b) => Number(b.close)),
    },
  ];
  const byTs = new Map(indicators.map((r) => [r.ts, r.values]));
  for (const line of INDICATOR_LINES) {
    const y = x.map((ts) => byTs.get(ts)?.[line.key] ?? null);
    if (y.some((v) => v !== null)) {
      data.push({ type: "scatter", mode: "lines", name: line.label, x, y,
                  line: { color: line.color, width: 1, dash: line.dash ?? "solid" } });
    }
  }
  return {
    data,
    layout: {
      margin: { l: 50, r: 20, t: 10, b: 30 },
      xaxis: { rangeslider: { visible: false }, type: "date" },
      yaxis: { title: { text: "Price" } },
      shapes: levelShapes(support, resistance),
      legend: { orientation: "h" },
      height: 460,
    },
  };
}

export function equityFigure(points: EquityPoint[]): Figure {
  const x = points.map((p) => p.ts);
  return {
    data: [
      { type: "scatter", mode: "lines", name: "Equity", x, y: points.map((p) => Number(p.equity)) },
      { type: "scatter", mode: "lines", name: "Drawdown", x, y: points.map((p) => -p.drawdown),
        yaxis: "y2", fill: "tozeroy", line: { color: "#d62728", width: 1 } },
    ],
    layout: {
      margin: { l: 60, r: 60, t: 10, b: 30 },
      yaxis: { title: { text: "Equity" } },
      yaxis2: { title: { text: "Drawdown" }, overlaying: "y", side: "right", tickformat: ".0%" },
      legend: { orientation: "h" },
      height: 360,
    },
  };
}

export function heatmapFigure(h: { x_param: string; y_param: string; x_values: unknown[]; y_values: unknown[]; sharpe: (number | null)[][] }): Figure {
  return {
    data: [{ type: "heatmap", x: h.x_values.map(String), y: h.y_values.map(String), z: h.sharpe,
             colorscale: "RdYlGn", hovertemplate: `${h.x_param}=%{x}<br>${h.y_param}=%{y}<br>Sharpe=%{z:.2f}<extra></extra>` }],
    layout: { margin: { l: 60, r: 20, t: 10, b: 50 }, xaxis: { title: { text: h.x_param } },
              yaxis: { title: { text: h.y_param } }, height: 300 },
  };
}

export function scoreFigure(components: { agent: string; contribution: number }[]): Figure {
  return {
    data: [{ type: "bar", x: components.map((c) => c.agent), y: components.map((c) => c.contribution), name: "contribution" }],
    layout: { margin: { l: 50, r: 20, t: 10, b: 40 }, yaxis: { title: { text: "Score contribution" } }, height: 240 },
  };
}

/** Candles with the sweep: range (external liquidity), swept wick, entry, stop and target.
 *  Levels are legend-labelled line traces (no annotations), so labels never cover candles. */
export function sweepFigure(bars: Bar[], s: SweepSetup): Figure {
  const fig = candleFigure(bars);
  const first = bars[0]?.ts ?? s.sweep_ts;
  const last = bars[bars.length - 1]?.ts ?? s.sweep_ts;
  const levels: [string, number, string, string][] = [
    ["Range high (buyside liquidity)", s.range_high, "#d62728", "dash"],
    ["Range low (sellside liquidity)", s.range_low, "#2ca02c", "dash"],
    ["Target", s.target, "#2ca02c", "solid"],
    ["Entry", s.entry, "#1f77b4", "solid"],
    ["Stop", s.stop, "#d62728", "solid"],
  ];
  for (const [label, y, color, dash] of levels) {
    fig.data.push({
      type: "scatter", mode: "lines", name: `${label} ${Number(y.toPrecision(6))}`,
      x: [first, last], y: [y, y], line: { color, width: dash === "dash" ? 1 : 2, dash },
      hovertemplate: `${label} %{y}<extra></extra>`,
    });
  }
  fig.data.push({
    type: "scatter", mode: "markers", name: `Sweep (${s.swept_side.toLowerCase()}) ${Number(s.sweep_extreme.toPrecision(6))}`,
    x: [s.sweep_ts], y: [s.sweep_extreme],
    marker: { size: 14, symbol: s.direction === "LONG" ? "triangle-up" : "triangle-down", color: "#ff7f0e",
      line: { color: "#000", width: 1 } },
  });
  fig.layout = { ...fig.layout, shapes: [], height: 500 };
  return fig;
}

/** Cumulative R of journal trades, in exit order. */
export function journalCurveFigure(points: { ts: string; cum_r: number }[]): Figure {
  return {
    data: [{ type: "scatter", mode: "lines+markers", name: "Cumulative R", x: points.map((p) => p.ts),
             y: points.map((p) => p.cum_r), line: { color: "#1f77b4", width: 2 } }],
    layout: { margin: { l: 50, r: 20, t: 10, b: 30 }, yaxis: { title: { text: "R" }, zeroline: true },
              xaxis: { type: "date" }, height: 280, showlegend: false },
  };
}
