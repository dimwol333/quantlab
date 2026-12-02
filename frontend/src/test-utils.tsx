// Test helpers: a routed fetch mock and a renderer with all providers.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";

import { AppRoutes } from "./App";
import { AuthProvider } from "./auth/AuthContext";

export type Handler = (url: URL, init: RequestInit | undefined) => { status?: number; body: unknown } | undefined;

/** Routes fetch by "METHOD /path" (exact path) or a function; unmatched requests return 404. */
export function mockFetch(routes: Record<string, unknown | Handler>): ReturnType<typeof vi.fn> {
  const fn = vi.fn(async (input: string | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://test");
    const key = `${(init?.method ?? "GET").toUpperCase()} ${url.pathname}`;
    const route = routes[key];
    let result: { status?: number; body: unknown } | undefined;
    if (typeof route === "function") result = (route as Handler)(url, init);
    else if (route !== undefined) result = { body: route };
    const status = result?.status ?? (result ? 200 : 404);
    const body = result ? result.body : { detail: `no mock for ${key}` };
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}

export function renderApp(path: string, { authed = true }: { authed?: boolean } = {}) {
  if (authed) sessionStorage.setItem("quantlab.token", "test-token");
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <AuthProvider>
        <MemoryRouter initialEntries={[path]}>
          <AppRoutes />
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

export const page = <T,>(items: T[]) => ({ items, total: items.length, limit: 100, offset: 0 });
