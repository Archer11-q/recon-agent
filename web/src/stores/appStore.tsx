import React, { createContext, useContext, useState, useCallback } from 'react';
import { apiLogin } from '../services/api';

export type DatasetMode = 'injected' | 'baseline';

export interface AuthUser {
  username: string;
  role: 'finance_ops' | 'finance_lead';
  display_name: string;
  permissions: string[];
  can_approve: boolean;
  can_fault_drill: boolean;
}

interface AppContextValue {
  token: string | null;
  user: AuthUser | null;
  dataset: DatasetMode;
  setDataset: (ds: DatasetMode) => void;
  login: (username: string, password: string) => Promise<void>;
  switchRole: (username: 'finance_ops' | 'finance_lead') => Promise<void>;
  logout: () => void;
}

const TOKEN_KEY = 'recon_wb_token';
const USER_KEY = 'recon_wb_user';
const DATASET_KEY = 'recon_wb_dataset';

const AppContext = createContext<AppContextValue | null>(null);

export const AppProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [token, setToken] = useState<string | null>(() => localStorage.getItem(TOKEN_KEY));
  const [user, setUser] = useState<AuthUser | null>(() => {
    const raw = localStorage.getItem(USER_KEY);
    if (!raw) return null;
    try {
      return JSON.parse(raw) as AuthUser;
    } catch {
      return null;
    }
  });
  const [dataset, setDatasetState] = useState<DatasetMode>(() => {
    const saved = localStorage.getItem(DATASET_KEY);
    return saved === 'baseline' ? 'baseline' : 'injected';
  });

  const setDataset = useCallback((ds: DatasetMode) => {
    setDatasetState(ds);
    localStorage.setItem(DATASET_KEY, ds);
  }, []);

  const login = useCallback(async (username: string, password: string) => {
    const res = await apiLogin(username, password);
    setToken(res.token);
    setUser(res.user);
    localStorage.setItem(TOKEN_KEY, res.token);
    localStorage.setItem(USER_KEY, JSON.stringify(res.user));
  }, []);

  const switchRole = useCallback(
    async (username: 'finance_ops' | 'finance_lead') => {
      await login(username, 'demo1234');
    },
    [login],
  );

  const logout = useCallback(() => {
    setToken(null);
    setUser(null);
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
  }, []);

  return (
    <AppContext.Provider value={{ token, user, dataset, setDataset, login, switchRole, logout }}>
      {children}
    </AppContext.Provider>
  );
};

export function useAppStore(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error('useAppStore 必须在 AppProvider 内使用');
  return ctx;
}
