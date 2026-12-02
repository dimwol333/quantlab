// JWT session: token kept in sessionStorage (cleared when the browser tab closes).
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

import { configureClient, login as apiLogin } from "../api/client";

const KEY = "quantlab.token";

interface AuthState {
  token: string | null;
  login: (username: string, password: string) => Promise<void>;
  logout: () => void;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(() => sessionStorage.getItem(KEY));

  const logout = useCallback(() => {
    sessionStorage.removeItem(KEY);
    setToken(null);
  }, []);

  const login = useCallback(async (username: string, password: string) => {
    const t = await apiLogin(username, password);
    sessionStorage.setItem(KEY, t);
    setToken(t);
  }, []);

  useEffect(() => {
    configureClient(() => sessionStorage.getItem(KEY), logout);
  }, [logout]);

  const value = useMemo(() => ({ token, login, logout }), [token, login, logout]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
