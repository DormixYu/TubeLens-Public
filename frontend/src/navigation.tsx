import { useLayoutEffect, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { Link as RouterLink, useLocation, useNavigate, useNavigationType, type LinkProps } from "react-router-dom";

const labels: Record<string, string> = {
  "/": "今日片单", "/library": "视频库", "/jobs": "任务中心", "/topics": "兴趣主题",
  "/knowledge": "知识库", "/settings": "设置",
};

export function useOrigin() {
  const { pathname } = useLocation();
  return { from: labels[pathname] || "视频详情" };
}

export function Link(props: LinkProps) {
  return <RouterLink state={useOrigin()} {...props} />;
}

export function useReturn() {
  const { state } = useLocation();
  const navigate = useNavigate();
  return () => state?.from && window.history.state?.idx > 0
    ? navigate(-1) : navigate("/library", { replace: true });
}

export function ReturnButton({ fallback = false }: { fallback?: boolean }) {
  const { state } = useLocation();
  const back = useReturn();
  if (!state?.from && !fallback) return null;
  return <button className="back-link" onClick={back}><ArrowLeft size={16} /> 返回{state?.from || "视频库"}</button>;
}

// Keep transient filters per history entry without putting searches into URLs or logs.
const entries = new Map<string, Map<string, unknown>>();
function entry(key: string) {
  if (!entries.has(key)) {
    if (entries.size >= 40) entries.delete(entries.keys().next().value!);
    entries.set(key, new Map());
  }
  return entries.get(key)!;
}

export function usePageState<T>(field: string, initial: T) {
  const { key } = useLocation();
  const [value, setValue] = useState<T>(() => (entry(key).get(field) as T | undefined) ?? initial);
  useLayoutEffect(() => { entry(key).set(field, value); }, [key, field, value]);
  return [value, setValue] as const;
}

export function PageNavigation() {
  const { pathname, key } = useLocation();
  const action = useNavigationType();
  useLayoutEffect(() => {
    const old = history.scrollRestoration;
    history.scrollRestoration = "manual";
    return () => { history.scrollRestoration = old; };
  }, []);
  useLayoutEffect(() => {
    const cache = entry(key);
    if (action === "REPLACE" && pathname.startsWith("/videos/")) {
      document.querySelector(".detail-tabs")?.scrollIntoView({ block: "nearest" });
      return () => { cache.set("scroll", window.scrollY); };
    }
    const y = Number(cache.get("scroll") ?? 0);
    const observer = new ResizeObserver(() => {
      if (document.documentElement.scrollHeight >= innerHeight + y) {
        window.scrollTo({ top: y, behavior: "instant" });
        observer.disconnect();
      }
    });
    window.scrollTo({ top: y, behavior: "instant" });
    if (y) observer.observe(document.body);
    const stop = () => observer.disconnect();
    const timer = setTimeout(stop, 2500);
    window.addEventListener("wheel", stop);
    return () => {
      cache.set("scroll", window.scrollY);
      stop();
      clearTimeout(timer);
      window.removeEventListener("wheel", stop);
    };
  }, [pathname, key, action]);
  return pathname.startsWith("/videos/") ? null : <ReturnButton />;
}
