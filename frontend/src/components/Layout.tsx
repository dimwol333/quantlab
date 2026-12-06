import { NavLink, Outlet } from "react-router-dom";

import { useAuth } from "../auth/AuthContext";
import { Disclaimer } from "./ui";

export const NAV = [
  { to: "/", label: "Market Overview" },
  { to: "/forex", label: "Forex & Metals" },
  { to: "/news", label: "News Center" },
  { to: "/strategy-lab", label: "Strategy Lab" },
  { to: "/backtests", label: "Backtesting" },
  { to: "/scan", label: "Market Scan" },
  { to: "/setups", label: "Liquidity Setups" },
  { to: "/journal", label: "Trade Journal" },
  { to: "/risk", label: "Portfolio Risk" },
  { to: "/recommendations", label: "Recommendations" },
];

export default function Layout() {
  const { logout } = useAuth();
  return (
    <div className="app">
      <nav className="sidebar" aria-label="main">
        <div className="brand">QuantLab</div>
        {NAV.map((n) => (
          <NavLink key={n.to} to={n.to} end={n.to === "/"}>{n.label}</NavLink>
        ))}
        <button className="link" onClick={logout}>Sign out</button>
      </nav>
      <main className="content">
        <Disclaimer />
        <Outlet />
      </main>
    </div>
  );
}
