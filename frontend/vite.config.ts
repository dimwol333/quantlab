/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev server proxies the API so the browser talks to one origin (no CORS).
const apiTarget = process.env.VITE_API_PROXY ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: { "/api": apiTarget, "/health": apiTarget } },
  build: { chunkSizeWarningLimit: 5000 },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.tsx"],
    include: ["src/**/*.test.{ts,tsx}"],
    coverage: {
      provider: "v8",
      include: ["src/**/*.{ts,tsx}"],
      exclude: ["src/fixtures.ts", "src/test-utils.tsx", "src/main.tsx", "src/**/*.test.{ts,tsx}", "src/test-setup.tsx", "src/components/Plot.tsx"],
      thresholds: { lines: 80, functions: 75, branches: 70, statements: 80 },
    },
  },
});
