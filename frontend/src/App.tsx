import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BrowserRouter, Route, Routes } from "react-router-dom";

import { AuthProvider, useAuth } from "./auth/AuthContext";
import Layout from "./components/Layout";
import { BacktestDetailPage, BacktestList } from "./pages/Backtests";
import LoginPage from "./pages/LoginPage";
import MarketOverview from "./pages/MarketOverview";
import NewsCenter from "./pages/NewsCenter";
import { RecommendationDetail, RecommendationList } from "./pages/Recommendations";
import LiquiditySetups from "./pages/LiquiditySetups";
import TradeJournal from "./pages/TradeJournal";
import RiskMonitor from "./pages/RiskMonitor";
import MarketScan from "./pages/MarketScan";
import StrategyLab from "./pages/StrategyLab";
import SymbolAnalysis from "./pages/SymbolAnalysis";

export function AppRoutes() {
  const { token } = useAuth();
  if (!token) return <LoginPage />;
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<MarketOverview />} />
        <Route path="forex" element={<SymbolAnalysis assetClass="FX" title="Forex & Metals Analysis" />} />
        <Route path="news" element={<NewsCenter />} />
        <Route path="strategy-lab" element={<StrategyLab />} />
        <Route path="backtests" element={<BacktestList />} />
        <Route path="backtests/:id" element={<BacktestDetailPage />} />
        <Route path="scan" element={<MarketScan />} />
        <Route path="setups" element={<LiquiditySetups />} />
        <Route path="journal" element={<TradeJournal />} />
        <Route path="risk" element={<RiskMonitor />} />
        <Route path="recommendations" element={<RecommendationList />} />
        <Route path="recommendations/:id" element={<RecommendationDetail />} />
        <Route path="*" element={<p>Page not found.</p>} />
      </Route>
    </Routes>
  );
}

export function makeQueryClient(): QueryClient {
  return new QueryClient({ defaultOptions: { queries: { retry: 1, staleTime: 30_000, refetchOnWindowFocus: false } } });
}

export default function App() {
  return (
    <QueryClientProvider client={makeQueryClient()}>
      <AuthProvider>
        <BrowserRouter>
          <AppRoutes />
        </BrowserRouter>
      </AuthProvider>
    </QueryClientProvider>
  );
}
