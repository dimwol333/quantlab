import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

// Plotly needs a real browser (canvas/WebGL); unit tests render a stub that exposes the figure.
vi.mock("./components/Plot", () => ({
  Chart: ({ figure, testId }: { figure: { data: { type: string }[] }; testId?: string }) => (
    <div data-testid={testId ?? "chart"} data-traces={figure.data.map((d) => d.type).join(",")} />
  ),
}));

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  vi.restoreAllMocks();
});
