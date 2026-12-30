import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AlertCircle, CheckCircle2, Info, X } from "lucide-react";
import { get } from "./api";
import type { Stats, SystemInfo } from "./types";

interface AppContextValue {
  stats: Stats | null;
  system: SystemInfo | null;
  refreshStats: () => Promise<void>;
  refreshSystem: () => Promise<void>;
}

const AppContext = createContext<AppContextValue>({
  stats: null,
  system: null,
  refreshStats: async () => {},
  refreshSystem: async () => {},
});

export function useApp() {
  return useContext(AppContext);
}

export function AppProvider({ children }: { children: ReactNode }) {
  const [stats, setStats] = useState<Stats | null>(null);
  const [system, setSystem] = useState<SystemInfo | null>(null);

  const refreshStats = useCallback(async () => {
    try {
      setStats(await get<Stats>("/api/stats"));
    } catch {
      /* keep previous */
    }
  }, []);

  const refreshSystem = useCallback(async () => {
    try {
      setSystem(await get<SystemInfo>("/api/system"));
    } catch {
      /* keep previous */
    }
  }, []);

  useEffect(() => {
    refreshStats();
    refreshSystem();
    const t1 = window.setInterval(refreshStats, 4000);
    const t2 = window.setInterval(refreshSystem, 20000);
    return () => {
      window.clearInterval(t1);
      window.clearInterval(t2);
    };
  }, [refreshStats, refreshSystem]);

  const value = useMemo(() => ({ stats, system, refreshStats, refreshSystem }), [stats, system, refreshStats, refreshSystem]);
  return (
    <AppContext.Provider value={value}>
      {children}
    </AppContext.Provider>
  );
}

// ---------------------------------------------------------------------------
// Toast
// ---------------------------------------------------------------------------

export type ToastTone = "success" | "error" | "info";

interface ToastItem {
  id: number;
  tone: ToastTone;
  title?: string;
  message: string;
}

interface ToastContextValue {
  push: (message: string, tone?: ToastTone, title?: string) => void;
}

const ToastContext = createContext<ToastContextValue>({ push: () => {} });

export function useToast() {
  return useContext(ToastContext);
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const counter = useRef(0);

  const remove = useCallback((id: number) => {
    setItems((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const push = useCallback((message: string, tone: ToastTone = "info", title?: string) => {
    counter.current += 1;
    const id = counter.current;
    setItems((prev) => [...prev.slice(-3), { id, tone, title, message }]);
    window.setTimeout(() => remove(id), tone === "error" ? 8000 : 5200);
  }, [remove]);

  const value = useMemo(() => ({ push }), [push]);
  return (
    <ToastContext.Provider value={value}>
      {children}
      <div className="toast-stack" aria-live="polite">
        {items.map((t) => {
          const Icon = t.tone === "success" ? CheckCircle2 : t.tone === "error" ? AlertCircle : Info;
          return (
            <div key={t.id} className={`toast toast-${t.tone}`} role="status">
              <Icon size={18} className="toast-icon" />
              <div className="toast-body">
                {t.title && <div className="toast-title">{t.title}</div>}
                <div className="toast-message">{t.message}</div>
              </div>
              <button className="toast-close" onClick={() => remove(t.id)} aria-label="关闭提示">
                <X size={15} />
              </button>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}
