// Plotly chart component. Plotly (~4.5 MB) is loaded lazily in its own chunk.
// Replaced by a stub in unit tests (see src/test-setup.tsx).
import { lazy, Suspense } from "react";

import type { Figure } from "../lib/charts";

const PlotlyChart = lazy(async () => {
  const [plotly, factory] = await Promise.all([import("plotly.js-dist-min"), import("react-plotly.js/factory")]);
  return { default: factory.default(plotly.default) };
});

export function Chart({ figure, testId }: { figure: Figure; testId?: string }) {
  return (
    <div data-testid={testId ?? "chart"} className="chart">
      <Suspense fallback={<p className="muted">Loading chart…</p>}>
        <PlotlyChart
          data={figure.data}
          layout={{ autosize: true, ...figure.layout }}
          config={{ displaylogo: false, responsive: true }}
          style={{ width: "100%" }}
          useResizeHandler
        />
      </Suspense>
    </div>
  );
}
