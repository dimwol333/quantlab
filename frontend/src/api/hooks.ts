// TanStack Query hooks, one per API resource used by the pages.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "./client";
import type {
  ArticleOut,
  BacktestDetail,
  BacktestSummary,
  Bar,
  EconomicEvent,
  EquityPoint,
  ForecastOutput,
  FundamentalOutput,
  IndicatorRow,
  JobAccepted,
  JobOut,
  JournalStats,
  JournalTrade,
  LeaderboardEntry,
  NewsSentimentOutput,
  Page,
  Portfolio,
  ProviderStatus,
  Recommendation,
  Replay,
  RiskOutput,
  RunOut,
  SeriesInfo,
  StrategyOut,
  SweepSetup,
  SymbolOut,
  TechnicalOutput,
  Timeframe,
  TradeOut,
} from "./types";

const V1 = "/api/v1";

export const useSymbols = (assetClass?: string) =>
  useQuery({
    queryKey: ["symbols", assetClass],
    queryFn: () => api.get<Page<SymbolOut>>(`${V1}/market-data/symbols`, { asset_class: assetClass, limit: 500 }),
  });

export const useSeries = () =>
  useQuery({ queryKey: ["series"], queryFn: () => api.get<SeriesInfo[]>(`${V1}/market-data/series`) });

export const useProviders = () =>
  useQuery({ queryKey: ["providers"], queryFn: () => api.get<ProviderStatus[]>(`${V1}/market-data/providers`) });

export const useEconomicEvents = (start: string, end: string) =>
  useQuery({
    queryKey: ["econ", start, end],
    queryFn: () => api.get<Page<EconomicEvent>>(`${V1}/market-data/economic-events`, { start, end, impact: "HIGH", limit: 50 }),
  });

export const useBars = (symbol: string | undefined, timeframe: Timeframe, limit = 300, adjusted = true) =>
  useQuery({
    queryKey: ["bars", symbol, timeframe, limit, adjusted],
    enabled: Boolean(symbol),
    queryFn: async () => {
      const first = await api.get<Page<Bar>>(`${V1}/market-data/ohlcv`, { symbol, timeframe, limit: 1, adjusted });
      const offset = Math.max(0, first.total - limit);
      return api.get<Page<Bar>>(`${V1}/market-data/ohlcv`, { symbol, timeframe, limit, offset, adjusted });
    },
  });

export const useIndicators = (symbol: string | undefined, timeframe: Timeframe, start?: string) =>
  useQuery({
    queryKey: ["indicators", symbol, timeframe, start],
    enabled: Boolean(symbol && start),
    queryFn: () => api.get<Page<IndicatorRow>>(`${V1}/analysis/indicators`, { symbol, timeframe, start, limit: 5000 }),
  });

function latest<T>(path: string, query: Record<string, string | undefined>) {
  return async (): Promise<RunOut<T> | null> => {
    try {
      return await api.get<RunOut<T>>(path, query);
    } catch (e) {
      if (e instanceof Error && "status" in e && (e as { status: number }).status === 404) return null;
      throw e;
    }
  };
}

export const useLatestTechnical = (symbol: string | undefined, timeframe: Timeframe) =>
  useQuery({
    queryKey: ["technical", symbol, timeframe],
    enabled: Boolean(symbol),
    queryFn: latest<TechnicalOutput>(`${V1}/analysis/technical/latest`, { symbol, timeframe }),
  });

export const useLatestFundamental = (symbol: string | undefined) =>
  useQuery({
    queryKey: ["fundamental", symbol],
    enabled: Boolean(symbol),
    queryFn: latest<FundamentalOutput>(`${V1}/analysis/fundamental/latest`, { symbol }),
  });

export const useLatestSentiment = (symbol: string | undefined) =>
  useQuery({
    queryKey: ["sentiment", symbol],
    enabled: Boolean(symbol),
    queryFn: latest<NewsSentimentOutput>(`${V1}/news/sentiment/latest`, { symbol }),
  });

export function useRunAnalysis<T>(kind: "technical" | "fundamental" | "forecast" | "sentiment") {
  const qc = useQueryClient();
  const path = {
    technical: `${V1}/analysis/technical`,
    fundamental: `${V1}/analysis/fundamental`,
    forecast: `${V1}/forecasts`,
    sentiment: `${V1}/news/sentiment`,
  }[kind];
  return useMutation({
    mutationFn: (body: Record<string, unknown>) => api.post<RunOut<T>>(path, body),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: [kind] });
      // Agent 2 also stores the indicator series drawn on the candlestick chart.
      if (kind === "technical") await qc.invalidateQueries({ queryKey: ["indicators"] });
    },
  });
}

export type ForecastRun = RunOut<ForecastOutput>;

export const useNews = (filters: { symbol?: string; impact?: string; offset: number }) =>
  useQuery({
    queryKey: ["news", filters],
    queryFn: () => api.get<Page<ArticleOut>>(`${V1}/news`, { ...filters, limit: 25 }),
  });

export const useStrategies = () =>
  useQuery({ queryKey: ["strategies"], queryFn: () => api.get<StrategyOut[]>(`${V1}/strategies`) });

export const useBacktests = (filters: { symbol?: string; status?: string }) =>
  useQuery({
    queryKey: ["backtests", filters],
    queryFn: () => api.get<Page<BacktestSummary>>(`${V1}/backtests`, { ...filters, limit: 100 }),
  });

export const useLeaderboard = (
  filters: { timeframe: string; asset_class?: string; status?: string },
  refetchMs: number | false = false,
) =>
  useQuery({
    queryKey: ["leaderboard", filters],
    queryFn: () => api.get<LeaderboardEntry[]>(`${V1}/backtests/leaderboard`, filters),
    refetchInterval: refetchMs,
  });

export const useSweepSetups = (filters: { strategy: string; timeframe: string; asset_class?: string; within: number }) =>
  useQuery({
    queryKey: ["sweeps", filters],
    queryFn: () => api.get<SweepSetup[]>(`${V1}/setups/sweeps`, filters),
  });

export const useBacktest = (id: string | undefined) =>
  useQuery({
    queryKey: ["backtest", id],
    enabled: Boolean(id),
    queryFn: () => api.get<BacktestDetail>(`${V1}/backtests/${id}`),
  });

export const useBacktestTrades = (id: string | undefined) =>
  useQuery({
    queryKey: ["trades", id],
    enabled: Boolean(id),
    queryFn: () => api.get<Page<TradeOut>>(`${V1}/backtests/${id}/trades`, { limit: 200 }),
  });

export const useBacktestEquity = (id: string | undefined) =>
  useQuery({
    queryKey: ["equity", id],
    enabled: Boolean(id),
    // the whole curve, thinned server-side (long hourly backtests have 100k+ points)
    queryFn: () => api.get<Page<EquityPoint>>(`${V1}/backtests/${id}/equity`, { max_points: 3000 }),
  });

export const useStartJob = (path: string) =>
  useMutation({ mutationFn: (body: Record<string, unknown>) => api.post<JobAccepted>(`${V1}${path}`, body) });

export const useJob = (id: string | undefined) =>
  useQuery({
    queryKey: ["job", id],
    enabled: Boolean(id),
    queryFn: () => api.get<JobOut>(`${V1}/jobs/${id}`),
    refetchInterval: (q) => {
      const s = q.state.data?.status;
      return s === "SUCCEEDED" || s === "FAILED" ? false : 1000;
    },
  });

export const usePortfolios = () =>
  useQuery({ queryKey: ["portfolios"], queryFn: () => api.get<Portfolio[]>(`${V1}/risk/portfolios`) });

export function useCreatePortfolio() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { name: string; account_currency: string; equity: string }) => api.post<Portfolio>(`${V1}/risk/portfolios`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["portfolios"] }),
  });
}

export function useAddPosition(portfolioId: number | undefined) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Record<string, unknown>) => api.post(`${V1}/risk/portfolios/${portfolioId}/positions`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["portfolios"] }),
  });
}

export const useAssessRisk = () =>
  useMutation({ mutationFn: (body: Record<string, unknown>) => api.post<RunOut<RiskOutput>>(`${V1}/risk/assess`, body) });

export const useRecommendations = (filters: { symbol?: string; action?: string }) =>
  useQuery({
    queryKey: ["recommendations", filters],
    queryFn: () => api.get<Page<Recommendation>>(`${V1}/recommendations`, { ...filters, limit: 100 }),
  });

export const useRecommendation = (id: string | undefined) =>
  useQuery({
    queryKey: ["recommendation", id],
    enabled: Boolean(id),
    queryFn: () => api.get<Recommendation>(`${V1}/recommendations/${id}`),
  });

export const useReplay = (id: string | undefined) =>
  useMutation({ mutationFn: () => api.get<Replay>(`${V1}/recommendations/${id}/replay`) });

// ----------------------------------------------------------------- trade journal

export type JournalFilters = { account?: string; setup?: string };

export const useJournalTrades = (filters: JournalFilters) =>
  useQuery({
    queryKey: ["journal", "trades", filters],
    queryFn: () => api.get<Page<JournalTrade>>(`${V1}/journal/trades`, { ...filters, limit: 500 }),
  });

export const useJournalStats = (filters: JournalFilters) =>
  useQuery({
    queryKey: ["journal", "stats", filters],
    queryFn: () => api.get<JournalStats>(`${V1}/journal/stats`, filters),
  });

export const useJournalSetups = () =>
  useQuery({ queryKey: ["journal", "setups"], queryFn: () => api.get<string[]>(`${V1}/journal/setups`) });

export function useJournalMutations() {
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey: ["journal"] });
  return {
    create: useMutation({
      mutationFn: (body: Record<string, unknown>) => api.post<JournalTrade>(`${V1}/journal/trades`, body),
      onSuccess: refresh,
    }),
    update: useMutation({
      mutationFn: ({ id, ...body }: { id: number } & Record<string, unknown>) =>
        api.patch<JournalTrade>(`${V1}/journal/trades/${id}`, body),
      onSuccess: refresh,
    }),
    remove: useMutation({
      mutationFn: (id: number) => api.del(`${V1}/journal/trades/${id}`),
      onSuccess: refresh,
    }),
  };
}
