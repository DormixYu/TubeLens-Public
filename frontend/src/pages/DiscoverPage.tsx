import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, usePageState } from "../navigation";
import {
  ArrowUpRight,
  Check,
  CheckCheck,
  Download,
  Eye,
  Film,
  LayoutGrid,
  List,
  RefreshCw,
  Search,
  Sparkles,
  Subtitles,
  X,
} from "lucide-react";
import { get, post } from "../api";
import { useApp, useToast } from "../state";
import { Chip, EmptyState, PageHeader, ProgressBar, Spinner, Thumb } from "../components/ui";
import type { Candidate, ScanAllResult, Topic, YouTubeSearchItem } from "../types";
import { formatDate, formatDuration, formatInterval, formatViews, isShorts, relativeTime } from "../utils";

type SortKey = "score" | "newest" | "views";
type ViewMode = "grid" | "list";

const PART_LABELS: Record<string, string> = {
  keyword: "关键词",
  popularity: "播放量",
  freshness: "新鲜度",
  duration: "时长",
  verified: "认证频道",
  rank: "搜索排序",
  taste: "个人偏好",
};

function scoreTitle(c: Candidate): string {
  const parts = c.score_parts || {};
  const items = Object.keys(PART_LABELS)
    .map((k) => [k, Number(parts[k] || 0)] as const)
    .filter(([, v]) => v > 0)
    .map(([k, v]) => `${PART_LABELS[k]} ${v}`);
  return items.length ? `匹配分 ${Math.round(c.score)} = ${items.join(" + ")}` : `匹配分 ${Math.round(c.score)}`;
}

export function DiscoverPage() {
  const { refreshStats } = useApp();
  const toast = useToast();
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [topics, setTopics] = useState<Topic[]>([]);
  const [loading, setLoading] = useState(true);
  const [scanning, setScanning] = useState(false);
  const [scanNote, setScanNote] = useState<string>("");
  const [confirming, setConfirming] = useState(false);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [topicFilter, setTopicFilter] = usePageState<number | "all">("topicFilter", "all");
  const [sort, setSort] = usePageState<SortKey>("sort", "score");
  const [query, setQuery] = usePageState("query", "");
  const [rejectingId, setRejectingId] = useState<number | null>(null);
  const [view, setView] = useState<ViewMode>(() => (localStorage.getItem("tubelens.view") === "list" ? "list" : "grid"));
  const [hideShorts, setHideShorts] = useState(() => localStorage.getItem("tubelens.hideShorts") === "1");
  // 「每轮新增上限」：为空时沿用各主题自己的设置
  const [scanLimit, setScanLimit] = useState<string>(() => localStorage.getItem("tubelens.scanLimit") || "");

  const changeScanLimit = (v: string) => {
    setScanLimit(v);
    localStorage.setItem("tubelens.scanLimit", v);
  };
  const limitPayload = () => {
    const n = Number(scanLimit);
    return Number.isFinite(n) && n >= 1 ? { limit: Math.min(60, Math.round(n)) } : {};
  };

  // Global YouTube search (search beyond the local inbox)
  const [ytQuery, setYtQuery] = usePageState("ytQuery", "");
  const [ytResults, setYtResults] = usePageState<YouTubeSearchItem[]>("ytResults", []);
  const [ytLoading, setYtLoading] = useState(false);
  const [ytError, setYtError] = useState<string | null>(null);
  const [importingId, setImportingId] = useState<string | null>(null);

  const changeHideShorts = (v: boolean) => {
    setHideShorts(v);
    localStorage.setItem("tubelens.hideShorts", v ? "1" : "0");
    if (v) {
      // Hidden clips must not stay selected for download.
      setSelected((prev) => {
        const next = new Set<number>();
        prev.forEach((id) => {
          const c = candidates.find((x) => x.id === id);
          if (c && !isShorts(c)) next.add(id);
        });
        return next.size === prev.size ? prev : next;
      });
    }
  };

  const changeView = (v: ViewMode) => {
    setView(v);
    localStorage.setItem("tubelens.view", v);
  };

  const load = useCallback(async () => {
    try {
      const [c, t] = await Promise.all([
        get<{ items: Candidate[]; total: number }>("/api/candidates?status=inbox&limit=200"),
        get<{ topics: Topic[] }>("/api/topics"),
      ]);
      setCandidates(c.items);
      setTopics(t.topics);
      setSelected((prev) => {
        const valid = new Set(c.items.map((x) => x.id));
        const next = new Set<number>();
        prev.forEach((id) => valid.has(id) && next.add(id));
        return next.size === prev.size ? prev : next;
      });
    } catch (err: any) {
      toast.push(err.message || "加载片单失败", "error");
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    load();
    const timer = window.setInterval(() => {
      if (!scanning && !confirming) load();
    }, 7000);
    return () => window.clearInterval(timer);
  }, [load, scanning, confirming]);

  // Titles are shown in Chinese: ask the backend to translate any that are not cached yet.
  const translating = useRef(false);
  const lastTranslateAt = useRef(0);
  useEffect(() => {
    if (!candidates.length || translating.current) return;
    if (!candidates.some((c) => !c.title_zh)) return;
    if (Date.now() - lastTranslateAt.current < 60000) return;
    translating.current = true;
    lastTranslateAt.current = Date.now();
    post<{ ok: boolean; translated: number }>("/api/titles/translate", { kind: "candidates", limit: 40 })
      .then((res) => (res.ok && res.translated > 0 ? load() : undefined))
      .catch(() => undefined)
      .finally(() => {
        translating.current = false;
      });
  }, [candidates, load]);

  const refreshNote = useMemo(() => {
    const auto = topics.filter((t) => t.enabled && t.auto_scan);
    if (!auto.length) return "";
    const last = auto
      .map((t) => (t.last_scan_at ? new Date(t.last_scan_at).getTime() : 0))
      .filter((n) => n > 0);
    const interval = Math.min(...auto.map((t) => t.scan_interval_minutes || 0).filter((n) => n > 0));
    const lastText = last.length ? `上次刷新 ${relativeTime(new Date(Math.max(...last)).toISOString())}` : "尚未刷新";
    if (!interval) return lastText;
    if (!last.length) return `${lastText} · 每 ${formatInterval(interval)}自动刷新`;
    const next = Math.max(...last) + interval * 60000;
    const mins = Math.max(0, Math.round((next - Date.now()) / 60000));
    const nextText = mins <= 0 ? "下次刷新即将开始" : `下次刷新 ${mins >= 60 ? `约 ${Math.round(mins / 60)} 小时后` : `约 ${mins} 分钟后`}`;
    return `${lastText} · ${nextText}`;
  }, [topics]);

  const baseList = useMemo(
    () => (hideShorts ? candidates.filter((c) => !isShorts(c)) : candidates),
    [candidates, hideShorts],
  );

  const filtered = useMemo(() => {
    let list = baseList;
    if (topicFilter !== "all") list = list.filter((c) => c.topic_id === topicFilter);
    if (query.trim()) {
      const q = query.trim().toLowerCase();
      list = list.filter(
        (c) =>
          c.title.toLowerCase().includes(q) ||
          (c.title_zh || "").toLowerCase().includes(q) ||
          (c.channel || "").toLowerCase().includes(q),
      );
    }
    const sorted = [...list];
    if (sort === "score") sorted.sort((a, b) => b.score - a.score);
    if (sort === "views") sorted.sort((a, b) => (b.view_count || 0) - (a.view_count || 0));
    if (sort === "newest") sorted.sort((a, b) => (a.discovered_at < b.discovered_at ? 1 : -1));
    return sorted;
  }, [baseList, topicFilter, query, sort]);

  const toggleSelect = (id: number) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const selectAllVisible = () => {
    setSelected((prev) => {
      const next = new Set(prev);
      const allSelected = filtered.length > 0 && filtered.every((c) => next.has(c.id));
      if (allSelected) filtered.forEach((c) => next.delete(c.id));
      else filtered.forEach((c) => next.add(c.id));
      return next;
    });
  };

  const scanAll = async () => {
    if (scanning) return;
    if (!topics.some((t) => t.enabled)) {
      toast.push("请先在「兴趣主题」中启用至少一个主题。", "info");
      return;
    }
    setScanning(true);
    setScanNote("正在搜索 YouTube 并评估候选视频，通常需要 10–30 秒…");
    try {
      const res = await post<ScanAllResult>("/api/topics/scan-all", limitPayload());
      const warn = res.topics.map((t) => t.warning).filter(Boolean)[0];
      if (res.errors.length && res.added === 0) {
        toast.push(res.errors[0].error || "扫描失败，请检查网络或 Cookies 设置。", "error", "扫描未完成");
      } else if (res.added > 0) {
        toast.push(
          `新增 ${res.added} 条候选视频${res.errors.length ? `，${res.errors.length} 个主题失败` : ""}。只有你确认后才会下载。`,
          "success",
          "发现完成",
        );
      } else {
        toast.push(warn || "本轮没有发现新视频，已有片单已保留。", "info", "扫描完成");
      }
      if (warn && res.added > 0) toast.push(warn, "info", "提示");
      await Promise.all([load(), refreshStats()]);
    } catch (err: any) {
      toast.push(err.message || "扫描失败", "error");
    } finally {
      setScanning(false);
      setScanNote("");
    }
  };

  const rejectOne = async (id: number) => {
    setRejectingId(id);
    try {
      await post(`/api/candidates/${id}/reject`);
      setCandidates((prev) => prev.filter((c) => c.id !== id));
      setSelected((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
      refreshStats();
    } catch (err: any) {
      toast.push(err.message || "操作失败", "error");
    } finally {
      setRejectingId(null);
    }
  };

  const confirmIds = async (ids: number[]) => {
    if (!ids.length || confirming) return;
    setConfirming(true);
    try {
      const res = await post<{ confirmed: number; jobs: any[] }>("/api/candidates/confirm", { candidate_ids: ids });
      const skipped = res.jobs.filter((j) => j.skipped).length;
      toast.push(
        `已确认 ${res.confirmed} 条视频${skipped ? `（${skipped} 条已在视频库中）` : ""}，正在后台下载最高画质与素材。`,
        "success",
        "已加入下载队列",
      );
      setSelected(new Set());
      await Promise.all([load(), refreshStats()]);
    } catch (err: any) {
      toast.push(err.message || "确认失败", "error");
    } finally {
      setConfirming(false);
    }
  };

  const rejectSelected = async () => {
    const ids = Array.from(selected);
    if (!ids.length) return;
    setConfirming(true);
    try {
      await post("/api/candidates/reject", { candidate_ids: ids });
      toast.push(`已忽略 ${ids.length} 条候选视频。`, "info");
      setSelected(new Set());
      await Promise.all([load(), refreshStats()]);
    } catch (err: any) {
      toast.push(err.message || "操作失败", "error");
    } finally {
      setConfirming(false);
    }
  };

  // ---- Global YouTube search ------------------------------------------------
  const runYtSearch = async (raw?: string) => {
    const q = (raw ?? query).trim();
    if (!q || ytLoading) return;
    setYtQuery(q);
    setYtLoading(true);
    setYtError(null);
    setYtResults([]);
    try {
      const res = await post<{ items: YouTubeSearchItem[] }>("/api/youtube/search", { query: q, limit: 24 });
      setYtResults(res.items);
      if (!res.items.length) setYtError("YouTube 没有返回结果，换个关键词试试。");
    } catch (err: any) {
      setYtError(err.message || "搜索 YouTube 失败");
    } finally {
      setYtLoading(false);
    }
  };

  const exitYtSearch = () => {
    setYtQuery("");
    setYtResults([]);
    setYtError(null);
    setQuery("");
  };

  const importYtItem = async (item: YouTubeSearchItem) => {
    setImportingId(item.video_id);
    try {
      await post("/api/links/import", { url: item.url, download: true });
      toast.push(`已导入「${item.title.slice(0, 36)}」，正在下载并自动译制。`, "success", "已加入下载队列");
      setYtResults((prev) => prev.map((x) => (x.video_id === item.video_id ? { ...x, in_library: true, in_inbox: false } : x)));
      await Promise.all([load(), refreshStats()]);
    } catch (err: any) {
      toast.push(err.message || "导入失败", "error");
    } finally {
      setImportingId(null);
    }
  };

  const selectedVisibleCount = filtered.filter((c) => selected.has(c.id)).length;
  const allVisibleSelected = filtered.length > 0 && selectedVisibleCount === filtered.length;

  const renderGrid = () => (
    <div className="candidate-grid">
      {filtered.map((c) => {
        const checked = selected.has(c.id);
        return (
          <article key={c.id} className={`candidate-card ${checked ? "selected" : ""}`}>
            <div className="candidate-media">
              <Thumb src={c.thumbnail} alt={c.title} duration={formatDuration(c.duration)} />
              <button
                className={`pick-box ${checked ? "checked" : ""}`}
                onClick={() => toggleSelect(c.id)}
                aria-label={checked ? "取消选择" : "选择该视频"}
                aria-pressed={checked}
              >
                {checked && <Check size={15} strokeWidth={3} />}
              </button>
              <div className="score-stamp" title={scoreTitle(c)}>
                <span className="score-stamp-num">{Math.round(c.score)}</span>
                <span className="score-stamp-label">匹配</span>
              </div>
            </div>
            <div className="candidate-body">
              <div className="candidate-toprow">
                <span className="candidate-channel">{c.channel || "未知频道"}</span>
                <a href={c.url} target="_blank" rel="noreferrer" className="icon-btn icon-btn-sm" title="在 YouTube 打开" aria-label="在 YouTube 打开">
                  <ArrowUpRight size={15} />
                </a>
              </div>
              <h3 className="candidate-title" title={c.title}>
                <a href={c.url} target="_blank" rel="noreferrer">{c.title_zh || c.title}</a>
              </h3>
              <div className="candidate-meta">
                <span><Eye size={13} /> {formatViews(c.view_count)} 次播放</span>
                {c.upload_date && <span>{formatDate(c.upload_date)}</span>}
                <span>{relativeTime(c.discovered_at)}发现</span>
              </div>
              <div className="reason-row">
                <Sparkles size={13} />
                <span>{c.reasons.slice(0, 3).join(" · ") || "来自主题搜索"}</span>
              </div>
              {c.enriched && (
                <div className="sub-line">
                  {c.manual_sub_langs.length > 0 ? (
                    <Chip tone="jade">
                      <Subtitles size={12} /> 上传者字幕 {c.manual_sub_langs.slice(0, 3).join(" / ")}
                      {c.manual_sub_langs.length > 3 ? ` +${c.manual_sub_langs.length - 3}` : ""}
                    </Chip>
                  ) : (
                    <Chip tone="neutral">无上传者字幕{c.auto_sub_langs.length ? " · 有自动字幕" : ""}</Chip>
                  )}
                </div>
              )}
            </div>
            <div className="candidate-foot">
              <button className="btn btn-ghost btn-sm" onClick={() => rejectOne(c.id)} disabled={rejectingId === c.id || confirming}>
                <X size={15} /> 忽略
              </button>
              <button className="btn btn-primary btn-sm" onClick={() => confirmIds([c.id])} disabled={confirming}>
                {confirming && selected.size <= 1 ? <Spinner size={14} /> : <Check size={15} />}
                确认下载
              </button>
            </div>
          </article>
        );
      })}
    </div>
  );

  const renderList = () => (
    <div className="candidate-list">
      {filtered.map((c) => {
        const checked = selected.has(c.id);
        return (
          <article key={c.id} className={`candidate-row ${checked ? "selected" : ""}`}>
            <button
              className={`pick-box row-check ${checked ? "checked" : ""}`}
              onClick={() => toggleSelect(c.id)}
              aria-label={checked ? "取消选择" : "选择该视频"}
              aria-pressed={checked}
            >
              {checked && <Check size={14} strokeWidth={3} />}
            </button>
            <div className="row-thumb">
              <Thumb src={c.thumbnail} alt={c.title} duration={formatDuration(c.duration)} />
            </div>
            <div className="row-main">
              <div className="candidate-toprow">
                <span className="candidate-channel">{c.channel || "未知频道"}</span>
                <span className="row-topic">{c.topic_name}</span>
                <span className="score-chip" title={scoreTitle(c)}>{Math.round(c.score)} 匹配</span>
              </div>
              <h3 className="candidate-title" title={c.title}>
                <a href={c.url} target="_blank" rel="noreferrer">{c.title_zh || c.title}</a>
              </h3>
              <div className="candidate-meta">
                <span><Eye size={13} /> {formatViews(c.view_count)} 次播放</span>
                {c.upload_date && <span>{formatDate(c.upload_date)}</span>}
                <span>{relativeTime(c.discovered_at)}发现</span>
              </div>
              <div className="reason-row">
                <Sparkles size={13} />
                <span>{c.reasons.slice(0, 3).join(" · ") || "来自主题搜索"}</span>
              </div>
            </div>
            <div className="row-actions">
              <a href={c.url} target="_blank" rel="noreferrer" className="icon-btn icon-btn-sm" title="在 YouTube 打开" aria-label="在 YouTube 打开">
                <ArrowUpRight size={15} />
              </a>
              <button className="btn btn-ghost btn-sm" onClick={() => rejectOne(c.id)} disabled={rejectingId === c.id || confirming}>
                <X size={15} /> 忽略
              </button>
              <button className="btn btn-primary btn-sm" onClick={() => confirmIds([c.id])} disabled={confirming}>
                {confirming && selected.size <= 1 ? <Spinner size={14} /> : <Check size={15} />}
                确认下载
              </button>
            </div>
          </article>
        );
      })}
    </div>
  );

  return (
    <div className="page-enter">
      <PageHeader
        title="今日片单"
        actions={
          <button className="btn btn-primary btn-lg" onClick={scanAll} disabled={scanning || loading}>
            {scanning ? <Spinner size={17} /> : <RefreshCw size={17} />}
            {scanning ? "正在扫描主题…" : "扫描全部主题"}
          </button>
        }
      />

      {refreshNote && <div className="refresh-note">{refreshNote}</div>}

      {scanning && (
        <div className="scan-banner">
          <div className="scan-banner-top">
            <span className="scan-banner-title"><Spinner size={15} /> {scanNote}</span>
          </div>
          <ProgressBar value={0} tone="accent" indeterminate />
        </div>
      )}

      {!loading && topics.length === 0 ? (
        <EmptyState
          icon={<Sparkles size={28} />}
          title="先告诉 TubeLens 你对什么感兴趣"
          actions={<Link className="btn btn-primary" to="/topics">创建第一个主题</Link>}
        />
      ) : (
        <>
          <div className="toolbar">
            <div className="filter-chips">
              <button
                className={`filter-chip ${topicFilter === "all" && !ytQuery ? "active" : ""}`}
                onClick={() => { setTopicFilter("all"); if (ytQuery) exitYtSearch(); }}
              >
                全部主题 <span>{baseList.length}</span>
              </button>
              {topics
                .filter((t) => t.enabled || t.inbox_count > 0)
                .map((t) => (
                  <button
                    key={t.id}
                    className={`filter-chip ${topicFilter === t.id ? "active" : ""}`}
                    onClick={() => { setTopicFilter(t.id); if (ytQuery) exitYtSearch(); }}
                  >
                    <b title={t.name}>{t.name}</b> <span>{baseList.filter((c) => c.topic_id === t.id).length}</span>
                  </button>
                ))}
            </div>
            <div className="toolbar-right">
              <div className="search-box search-box-global">
                <Search size={15} />
                <input
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") runYtSearch();
                    if (e.key === "Escape" && ytQuery) exitYtSearch();
                  }}
                  placeholder="筛选片单，回车搜索整个 YouTube"
                  aria-label="筛选片单，回车搜索整个 YouTube"
                />
                {query && (
                  <button className="search-clear" onClick={() => { setQuery(""); if (ytQuery) exitYtSearch(); }} aria-label="清空搜索">
                    <X size={13} />
                  </button>
                )}
                <button className="search-go" onClick={() => runYtSearch()} disabled={!query.trim() || ytLoading} title="搜索整个 YouTube" aria-label="搜索整个 YouTube">
                  {ytLoading ? <Spinner size={13} /> : <Search size={13} />}
                </button>
              </div>
              <button
                type="button"
                className={`filter-chip filter-chip-toggle ${hideShorts ? "active" : ""}`}
                onClick={() => changeHideShorts(!hideShorts)}
                aria-pressed={hideShorts}
              >
                隐藏 Shorts
              </button>
              <div className="segmented" role="group" aria-label="排序方式">
                {([["score", "匹配度"], ["newest", "最新"], ["views", "播放量"]] as [SortKey, string][]).map(([key, label]) => (
                  <button key={key} type="button" className={sort === key ? "active" : ""} onClick={() => setSort(key)}>
                    {label}
                  </button>
                ))}
              </div>
              <label className="scan-limit" title="每次扫描每个主题最多新增多少条候选；留空则沿用各主题自己的设置">
                <span>每轮最多</span>
                <input
                  type="number"
                  min={1}
                  max={60}
                  inputMode="numeric"
                  value={scanLimit}
                  onChange={(e) => changeScanLimit(e.target.value)}
                  placeholder="按主题"
                  aria-label="每轮最多新增条数"
                />
                <span>条</span>
              </label>
              <div className="segmented view-toggle" role="group" aria-label="显示方式">
                <button type="button" className={view === "grid" ? "active" : ""} onClick={() => changeView("grid")} title="多宫格" aria-label="多宫格视图">
                  <LayoutGrid size={14} />
                </button>
                <button type="button" className={view === "list" ? "active" : ""} onClick={() => changeView("list")} title="列表" aria-label="列表视图">
                  <List size={15} />
                </button>
              </div>
            </div>
          </div>

          {ytQuery ? (
            <section className="yt-search">
              <div className="yt-search-head">
                <div className="yt-search-title">
                  <Search size={15} />
                  <span>YouTube 搜索结果「{ytQuery}」</span>
                  {ytLoading ? <Spinner size={14} /> : <span className="muted small">{(hideShorts ? ytResults.filter((item) => !isShorts(item)) : ytResults).length} 条</span>}
                </div>
                <button className="btn btn-secondary btn-sm" onClick={exitYtSearch}>
                  <X size={14} /> 退出搜索
                </button>
              </div>
              {ytError && !ytLoading && (
                <div className="notice notice-info">
                  <Film size={16} />
                  <div>{ytError}</div>
                </div>
              )}
              {ytLoading ? (
                <div className="candidate-grid">
                  {[1, 2, 3, 4].map((i) => (
                    <div className="candidate-card skeleton-card" key={i}>
                      <div className="skeleton skeleton-thumb" />
                      <div className="skeleton-body">
                        <div className="skeleton skeleton-line w-40" />
                        <div className="skeleton skeleton-line w-90" />
                        <div className="skeleton skeleton-line w-70" />
                      </div>
                    </div>
                  ))}
                </div>
              ) : ytResults.length > 0 ? (
                <div className="candidate-grid">
                  {(hideShorts ? ytResults.filter((item) => !isShorts(item)) : ytResults).map((item) => (
                    <article key={item.video_id} className="candidate-card yt-result-card">
                      <div className="candidate-media">
                        <Thumb src={item.thumbnail} alt={item.title} duration={formatDuration(item.duration)} />
                      </div>
                      <div className="candidate-body">
                        <div className="candidate-toprow">
                          <span className="candidate-channel">{item.channel || "未知频道"}</span>
                          <a href={item.url} target="_blank" rel="noreferrer" className="icon-btn icon-btn-sm" title="在 YouTube 打开" aria-label="在 YouTube 打开">
                            <ArrowUpRight size={15} />
                          </a>
                        </div>
                        <h3 className="candidate-title">
                          <a href={item.url} target="_blank" rel="noreferrer">{item.title}</a>
                        </h3>
                        <div className="candidate-meta">
                          <span><Eye size={13} /> {formatViews(item.view_count)} 次播放</span>
                          {item.duration ? <span>{formatDuration(item.duration)}</span> : null}
                        </div>
                      </div>
                      <div className="candidate-foot">
                        {item.in_library ? (
                          <Chip tone="jade"><Check size={12} /> 已在视频库</Chip>
                        ) : item.in_inbox ? (
                          <Chip tone="info">已在片单</Chip>
                        ) : (
                          <span className="muted small">来自 YouTube 搜索</span>
                        )}
                        <button className="btn btn-primary btn-sm" onClick={() => importYtItem(item)} disabled={importingId === item.video_id}>
                          {importingId === item.video_id ? <Spinner size={14} /> : <Download size={14} />}
                          {item.in_library ? "已在库" : "导入并下载"}
                        </button>
                      </div>
                    </article>
                  ))}
                </div>
              ) : null}
            </section>
          ) : loading ? (
            <div className="candidate-grid">
              {[1, 2, 3, 4].map((i) => (
                <div className="candidate-card skeleton-card" key={i}>
                  <div className="skeleton skeleton-thumb" />
                  <div className="skeleton-body">
                    <div className="skeleton skeleton-line w-40" />
                    <div className="skeleton skeleton-line w-90" />
                    <div className="skeleton skeleton-line w-70" />
                  </div>
                </div>
              ))}
            </div>
          ) : filtered.length === 0 ? (
            <EmptyState
              icon={<Film size={28} />}
              title={candidates.length === 0 ? "片单暂时空着" : "这个筛选下没有候选视频"}
              actions={
                candidates.length === 0 ? (
                  <>
                    <button className="btn btn-primary" onClick={scanAll} disabled={scanning}>
                      {scanning ? <Spinner size={16} /> : <RefreshCw size={16} />} 立即扫描全部主题
                    </button>
                    <Link className="btn btn-secondary" to="/topics">管理兴趣主题</Link>
                  </>
                ) : (
                  <button className="btn btn-secondary" onClick={() => { setTopicFilter("all"); setQuery(""); }}>
                    清除筛选
                  </button>
                )
              }
            />
          ) : (
            <>
              <div className="list-meta">
                <span>
                  共 <strong>{filtered.length}</strong> 条候选 · 已选 <strong>{selectedVisibleCount}</strong> 条
                </span>
                <button className="text-btn" onClick={selectAllVisible}>
                  <CheckCheck size={14} /> {allVisibleSelected ? "取消全选" : "全选当前列表"}
                </button>
              </div>
              {view === "list" ? renderList() : renderGrid()}
            </>
          )}
        </>
      )}

      {selected.size > 0 && (
        <div className="selection-bar">
          <div className="selection-info">
            <span className="selection-count">{selected.size}</span>
            <span>条已选</span>
          </div>
          <div className="selection-actions">
            <button className="btn btn-dark-ghost btn-sm" onClick={selectAllVisible}>
              {allVisibleSelected ? "取消全选" : "全选当前"}
            </button>
            <button className="btn btn-dark-ghost btn-sm" onClick={() => setSelected(new Set())}>
              清空
            </button>
            <button className="btn btn-dark-ghost btn-sm" onClick={rejectSelected} disabled={confirming}>
              忽略所选
            </button>
            <button className="btn btn-primary btn-sm" onClick={() => confirmIds(Array.from(selected))} disabled={confirming}>
              {confirming ? <Spinner size={14} /> : <Check size={15} />}
              确认并下载 {selected.size} 条
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
