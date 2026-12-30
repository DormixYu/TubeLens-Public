import { useCallback, useEffect, useState } from "react";
import { Link } from "../navigation";
import {
  BookOpen,
  Check,
  CalendarClock,
  ChevronDown,
  ChevronUp,
  Clock3,
  Edit3,
  Eye,
  Filter,
  Plus,
  Radar,
  RefreshCw,
  ScanSearch,
  Sparkles,
  Tag,
  Trash2,
  Tv,
  UserCheck,
  X,
} from "lucide-react";
import { del, get, patch, post, put } from "../api";
import { useApp, useToast } from "../state";
import { EmptyState, Modal, PageHeader, Spinner, TagInput, Toggle } from "../components/ui";
import type { ScanSummary, SubscriptionChannel, Topic } from "../types";
import { formatDuration, formatInterval, formatViews, relativeTime } from "../utils";

interface TopicFormState {
  name: string;
  brief: string;
  keywords: string[];
  exclude_keywords: string[];
  min_minutes: number;
  max_minutes: number;
  min_views: number;
  upload_within_days: number;
  max_results: number;
  sort_by: "relevance" | "date";
  enabled: boolean;
  auto_scan: boolean;
  interval_hours: number;
  auto_kb: boolean;
}

const EMPTY_FORM: TopicFormState = {
  name: "",
  brief: "",
  keywords: [],
  exclude_keywords: [],
  min_minutes: 3,
  max_minutes: 90,
  min_views: 5000,
  upload_within_days: 0,
  max_results: 12,
  sort_by: "relevance",
  enabled: true,
  auto_scan: true,
  interval_hours: 6,
  auto_kb: true,
};

function toForm(t: Topic): TopicFormState {
  return {
    name: t.name,
    brief: t.brief || "",
    keywords: t.keywords || [],
    exclude_keywords: t.exclude_keywords || [],
    min_minutes: Math.round((t.min_duration || 180) / 60),
    max_minutes: Math.round((t.max_duration || 5400) / 60),
    min_views: t.min_views || 0,
    upload_within_days: t.upload_within_days || 0,
    max_results: t.max_results || 12,
    sort_by: t.sort_by === "date" ? "date" : "relevance",
    enabled: t.enabled,
    auto_scan: t.auto_scan,
    auto_kb: true,
    interval_hours: Math.max(0.25, Math.round(((t.scan_interval_minutes || 360) / 60) * 100) / 100),
  };
}

function toPayload(f: TopicFormState) {
  return {
    name: f.name.trim(),
    brief: f.brief.trim(),
    keywords: f.keywords,
    exclude_keywords: f.exclude_keywords,
    min_duration: Math.max(15, Math.round(f.min_minutes * 60)),
    max_duration: Math.max(60, Math.round(f.max_minutes * 60)),
    min_views: Math.max(0, Math.round(f.min_views)),
    upload_within_days: f.upload_within_days,
    max_results: Math.max(3, Math.min(30, Math.round(f.max_results))),
    sort_by: f.sort_by,
    enabled: f.enabled,
    auto_scan: f.auto_scan,
    auto_kb: f.auto_kb,
    scan_interval_minutes: Math.max(15, Math.round(f.interval_hours * 60)),
  };
}

export function TopicsPage() {
  const { refreshStats } = useApp();
  const toast = useToast();
  const [topics, setTopics] = useState<Topic[]>([]);
  const [loading, setLoading] = useState(true);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<Topic | null>(null);
  const [form, setForm] = useState<TopicFormState>(EMPTY_FORM);
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [scanningId, setScanningId] = useState<number | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<Topic | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [togglingId, setTogglingId] = useState<number | null>(null);
  const [nlText, setNlText] = useState("");
  const [nlBusy, setNlBusy] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [createStep, setCreateStep] = useState<"describe" | "confirm" | "review">("describe");
  const [understanding, setUnderstanding] = useState<{
    text: string;
    name: string;
    summary: string;
    directions: string[];
    excludes: string[];
    questions: string[];
  } | null>(null);
  const [pickedDirections, setPickedDirections] = useState<string[]>([]);
  const [pickedExcludes, setPickedExcludes] = useState<string[]>([]);
  const [directionNote, setDirectionNote] = useState("");

  // ---- Subscribed channels -------------------------------------------------
  const [googleConnected, setGoogleConnected] = useState(false);
  const [subs, setSubs] = useState<SubscriptionChannel[]>([]);
  const [subsTopic, setSubsTopic] = useState<Topic | null>(null);
  const [subsBusy, setSubsBusy] = useState<"refresh" | "sync" | null>(null);
  const [subsError, setSubsError] = useState<string | null>(null);
  const [subsExpanded, setSubsExpanded] = useState(false);
  const [subsFilter, setSubsFilter] = useState("");
  const [selSubs, setSelSubs] = useState<Set<string>>(new Set());
  const [selTopics, setSelTopics] = useState<Set<number>>(new Set());
  const [topicsBulk, setTopicsBulk] = useState(false);
  const [subsBulk, setSubsBulk] = useState(false);

  const loadSubs = useCallback(async () => {
    try {
      const res = await get<{ items: SubscriptionChannel[]; topic: Topic | null; google_connected: boolean }>("/api/subscriptions");
      setSubs(res.items);
      setSubsTopic(res.topic);
      setGoogleConnected(res.google_connected);
    } catch {
      /* ignore */
    }
  }, []);

  const refreshSubs = async () => {
    setSubsBusy("refresh");
    setSubsError(null);
    try {
      const res = await post<{ channels: number; items: SubscriptionChannel[] }>("/api/subscriptions/refresh");
      setSubs(res.items);
      toast.push(`已读取 ${res.channels} 个关注的频道`, "success");
      await Promise.all([loadSubs(), load()]);
    } catch (err: any) {
      setSubsError(err.message || "读取关注频道失败");
      toast.push(err.message || "读取关注频道失败", "error");
    } finally {
      setSubsBusy(null);
    }
  };

  const syncSubs = async () => {
    setSubsBusy("sync");
    setSubsError(null);
    try {
      const s = await post<ScanSummary>("/api/subscriptions/sync");
      if (s.added > 0) {
        toast.push(`新增 ${s.added} 条频道更新，已放入「今日片单」等你确认。`, "success", "同步完成");
      } else {
        toast.push(s.warning || "关注的频道近期没有新视频。", "info", "同步完成");
      }
      await Promise.all([loadSubs(), load(), refreshStats()]);
    } catch (err: any) {
      setSubsError(err.message || "同步失败");
      toast.push(err.message || "同步失败", "error");
    } finally {
      setSubsBusy(null);
    }
  };

  const toggleSub = async (ch: SubscriptionChannel) => {
    try {
      const res = await patch<{ items: SubscriptionChannel[] }>(`/api/subscriptions/${ch.channel_id}`, { enabled: !ch.enabled });
      setSubs(res.items);
    } catch (err: any) {
      toast.push(err.message || "操作失败", "error");
    }
  };

  const removeSub = async (ch: SubscriptionChannel) => {
    try {
      const res = await del<{ items: SubscriptionChannel[] }>(`/api/subscriptions/${ch.channel_id}`);
      setSubs(res.items);
    } catch (err: any) {
      toast.push(err.message || "移除失败", "error");
    }
  };

  const load = useCallback(async () => {
    try {
      const res = await get<{ topics: Topic[] }>("/api/topics");
      setTopics(res.topics);
    } catch (err: any) {
      toast.push(err.message || "加载主题失败", "error");
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    load();
    loadSubs();
    const t = window.setInterval(() => {
      load();
      loadSubs();
    }, 6000);
    return () => window.clearInterval(t);
  }, [load, loadSubs]);

  const openCreate = () => {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormError(null);
    setNlText("");
    setUnderstanding(null);
    setPickedDirections([]);
    setPickedExcludes([]);
    setDirectionNote("");
    setCreateStep("describe");
    setAdvancedOpen(false);
    setModalOpen(true);
  };

  const openEdit = (t: Topic) => {
    setEditing(t);
    setForm(toForm(t));
    setFormError(null);
    setAdvancedOpen(true);
    setModalOpen(true);
  };

  const understandWithAi = async () => {
    if (!nlText.trim()) return;
    setNlBusy(true);
    setFormError(null);
    try {
      const res = await post<{ understanding: any }>("/api/topics/understand", { text: nlText.trim() });
      const u = res.understanding;
      setUnderstanding(u);
      setPickedDirections(u.directions || []);
      setPickedExcludes(u.excludes || []);
      setDirectionNote("");
      setCreateStep("confirm");
    } catch (err: any) {
      toast.push(err.message || "模型理解失败", "error");
    } finally {
      setNlBusy(false);
    }
  };

  const fillFromUnderstanding = async () => {
    if (!understanding) return;
    setNlBusy(true);
    setFormError(null);
    try {
      const res = await post<{ topic: any }>("/api/topics/parse", {
        text: understanding.text,
        confirmed: {
          summary: understanding.summary,
          directions: pickedDirections,
          excludes: pickedExcludes,
          note: directionNote.trim(),
        },
      });
      const t = res.topic;
      setForm((prev) => ({
        ...prev,
        name: t.name,
        brief: t.brief,
        keywords: t.keywords,
        exclude_keywords: t.exclude_keywords,
        min_minutes: t.min_minutes,
        max_minutes: t.max_minutes,
        min_views: t.min_views,
        upload_within_days: t.upload_within_days,
        max_results: t.max_results,
        sort_by: t.sort_by === "date" ? "date" : "relevance",
      }));
      setAdvancedOpen(false);
      setCreateStep("review");
    } catch (err: any) {
      toast.push(err.message || "补全筛选条件失败", "error");
    } finally {
      setNlBusy(false);
    }
  };

  const togglePick = (list: string[], setList: (v: string[]) => void, item: string) => {
    setList(list.includes(item) ? list.filter((x) => x !== item) : [...list, item]);
  };

  const submit = async () => {
    if (!form.name.trim()) {
      setFormError("请填写主题名称。");
      return;
    }
    if (!form.keywords.length) {
      setFormError("请至少添加一个搜索关键词。");
      return;
    }
    if (form.max_minutes <= form.min_minutes) {
      setFormError("最长时长必须大于最短时长。");
      return;
    }
    setSaving(true);
    setFormError(null);
    try {
      const payload = toPayload(form);
      if (editing) {
        await put(`/api/topics/${editing.id}`, payload);
        toast.push(`已保存主题「${payload.name}」`, "success");
        setModalOpen(false);
        await Promise.all([load(), refreshStats()]);
      } else {
        const res = await post<{ topic: Topic }>("/api/topics", payload);
        setModalOpen(false);
        await Promise.all([load(), refreshStats()]);
        toast.push(
          (res as any).kb ? `已创建主题「${payload.name}」，并开始搭建相关知识库` : `已创建主题「${payload.name}」`,
          "success",
        );
        if (res.topic.enabled) {
          setScanningId(res.topic.id);
          try {
            const s = await post<ScanSummary>(`/api/topics/${res.topic.id}/scan`);
            if (s.added > 0) {
              toast.push(`首轮扫描新增 ${s.added} 条候选视频，已放入「今日片单」等你确认。`, "success", "发现完成");
            } else if (s.warning) {
              toast.push(s.warning, "info", "首轮扫描完成");
            } else {
              toast.push("首轮扫描完成，本轮没有新增候选，可以稍后再扫。", "info");
            }
            await Promise.all([load(), refreshStats()]);
          } catch (err: any) {
            toast.push(err.message || "首轮扫描失败", "error");
          } finally {
            setScanningId(null);
          }
        }
      }
    } catch (err: any) {
      setFormError(err.message || "保存失败");
    } finally {
      setSaving(false);
    }
  };

  const clickSelectSub = (e: React.MouseEvent, id: string) => {
    const t = e.target as HTMLElement;
    if (t.closest("a, button, input, textarea, select, label")) return;
    toggleSelSub(id);
  };

  const toggleSelSub = (id: string) => {
    setSelSubs((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const bulkSubs = async (action: "enable" | "disable" | "remove") => {
    if (!selSubs.size) return;
    setSubsBulk(true);
    let ok = 0;
    for (const id of Array.from(selSubs)) {
      try {
        if (action === "remove") await del(`/api/subscriptions/${id}`);
        else await patch(`/api/subscriptions/${id}`, { enabled: action === "enable" });
        ok += 1;
      } catch {
        /* keep going */
      }
    }
    setSubsBulk(false);
    setSelSubs(new Set());
    const failed = selSubs.size - ok;
    toast.push(
      failed ? `已处理 ${ok} 个频道，${failed} 个失败` : `已处理 ${ok} 个频道`,
      failed ? "error" : "success",
    );
    await loadSubs();
  };

  const clickSelectTopic = (e: React.MouseEvent, id: number) => {
    const t = e.target as HTMLElement;
    if (t.closest("a, button, input, textarea, select, label")) return;
    toggleSelTopic(id);
  };

  const toggleSelTopic = (id: number) => {
    setSelTopics((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const bulkTopics = async (action: "scan" | "delete") => {
    if (!selTopics.size) return;
    setTopicsBulk(true);
    let ok = 0;
    for (const id of Array.from(selTopics)) {
      try {
        if (action === "scan") await post(`/api/topics/${id}/scan`);
        else await del(`/api/topics/${id}`);
        ok += 1;
      } catch {
        /* keep going */
      }
    }
    setTopicsBulk(false);
    setSelTopics(new Set());
    const failed = selTopics.size - ok;
    const message = action === "scan" ? `已触发 ${ok} 个主题扫描` : `已删除 ${ok} 个主题`;
    toast.push(failed ? `${message}，${failed} 个失败` : message, failed ? "error" : "success");
    await Promise.all([load(), refreshStats()]);
  };

  const scan = async (t: Topic) => {
    if (scanningId) return;
    setScanningId(t.id);
    try {
      const s = await post<ScanSummary>(`/api/topics/${t.id}/scan`);
      if (s.added > 0) {
        toast.push(`新增 ${s.added} 条候选视频${s.enriched ? `，已补全 ${s.enriched} 条字幕与发布信息` : ""}。`, "success", `「${t.name}」扫描完成`);
      } else if (s.warning) {
        toast.push(s.warning, "info", `「${t.name}」扫描完成`);
      } else {
        toast.push("本轮没有发现新视频，已有候选保持不变。", "info", `「${t.name}」扫描完成`);
      }
      if (s.added > 0 && s.warning) toast.push(s.warning, "info", "提示");
      await Promise.all([load(), refreshStats()]);
    } catch (err: any) {
      toast.push(err.message || "扫描失败", "error");
    } finally {
      setScanningId(null);
    }
  };

  const toggleEnabled = async (t: Topic) => {
    setTogglingId(t.id);
    try {
      const payload = { ...toPayload(toForm(t)), enabled: !t.enabled };
      await put(`/api/topics/${t.id}`, payload);
      setTopics((prev) => prev.map((x) => (x.id === t.id ? { ...x, enabled: !t.enabled } : x)));
      toast.push(!t.enabled ? `已启用「${t.name}」` : `已停用「${t.name}」`, "info");
      refreshStats();
    } catch (err: any) {
      toast.push(err.message || "操作失败", "error");
    } finally {
      setTogglingId(null);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await del(`/api/topics/${deleteTarget.id}`);
      toast.push(`已删除主题「${deleteTarget.name}」，其候选片单已清空。`, "info");
      setDeleteTarget(null);
      await Promise.all([load(), refreshStats()]);
    } catch (err: any) {
      toast.push(err.message || "删除失败", "error");
    } finally {
      setDeleting(false);
    }
  };

  const regularTopics = topics.filter((t) => t.kind !== "subscriptions");
  const visibleSubs = (subsFilter.trim()
    ? subs.filter((s) => s.title.toLowerCase().includes(subsFilter.trim().toLowerCase()))
    : subs);
  const shownSubs = subsExpanded ? visibleSubs : visibleSubs.slice(0, 12);

  return (
    <div className="page-enter">
      <PageHeader
        title="兴趣主题"
        actions={
          <>
            {regularTopics.length > 0 && (
              <button
                className="btn btn-ghost"
                onClick={() =>
                  setSelTopics((prev) =>
                    prev.size === regularTopics.length ? new Set() : new Set(regularTopics.map((t) => t.id)),
                  )
                }
              >
                {selTopics.size === regularTopics.length && regularTopics.length > 0 ? "取消全选" : "全选"}
              </button>
            )}
            {selTopics.size > 0 && (
              <>
                <button className="btn btn-secondary" onClick={() => bulkTopics("scan")} disabled={topicsBulk}>
                  扫描所选
                </button>
                <button className="btn btn-danger" onClick={() => bulkTopics("delete")} disabled={topicsBulk}>
                  删除所选
                </button>
              </>
            )}
            <button className="btn btn-primary btn-lg" onClick={openCreate}>
            <Plus size={17} /> 新建主题
          </button>
          </>
        }
      />

      <section className="card subs-panel">
        <div className="subs-head">
          <div className="subs-head-text">
            <h2><Tv size={18} /> 关注的频道</h2>
            <span className="subs-meta">
              {subs.length > 0
                ? `${subs.length} 个频道 · 已启用 ${subs.filter((s) => s.enabled).length} 个${subsTopic?.last_scan_at ? ` · 上次同步 ${relativeTime(subsTopic.last_scan_at)}` : ""}`
                : "读取账号关注的频道，把频道近期更新放进今日片单"}
            </span>
          </div>
          <div className="subs-actions">
            <Link className="text-btn" to="/settings?section=google">{googleConnected ? "Google 已连接" : "连接 Google"}</Link>
            {subs.length > 0 && (
              <>
                <button
                  className="btn btn-ghost btn-sm"
                  onClick={() =>
                    setSelSubs((prev) =>
                      prev.size === shownSubs.length ? new Set() : new Set(shownSubs.map((c) => c.channel_id)),
                    )
                  }
                >
                  {selSubs.size === shownSubs.length && shownSubs.length > 0 ? "取消全选" : "全选"}
                </button>
                {selSubs.size > 0 && (
                  <>
                    <button className="btn btn-secondary btn-sm" onClick={() => bulkSubs("enable")} disabled={subsBulk}>
                      启用所选
                    </button>
                    <button className="btn btn-secondary btn-sm" onClick={() => bulkSubs("disable")} disabled={subsBulk}>
                      停用所选
                    </button>
                    <button className="btn btn-danger btn-sm" onClick={() => bulkSubs("remove")} disabled={subsBulk}>
                      移除所选
                    </button>
                  </>
                )}
              </>
            )}
            <button className="btn btn-secondary btn-sm" onClick={refreshSubs} disabled={!!subsBusy}>
              {subsBusy === "refresh" ? <Spinner size={14} /> : <UserCheck size={15} />}
              {subs.length ? "重新读取关注频道" : "读取关注频道"}
            </button>
            <button className="btn btn-primary btn-sm" onClick={syncSubs} disabled={!!subsBusy || subs.length === 0}>
              {subsBusy === "sync" ? <Spinner size={14} /> : <RefreshCw size={15} />}
              同步近期更新
            </button>
          </div>
        </div>
        {subsError && <div className="subs-error">{subsError}</div>}
        {subs.length > 0 && (
          <>
            {subs.length > 8 && (
              <div className="subs-filter">
                <input
                  className="input"
                  value={subsFilter}
                  onChange={(e) => setSubsFilter(e.target.value)}
                  placeholder="筛选频道…"
                  aria-label="筛选频道"
                />
              </div>
            )}
            <div className="subs-grid">
              {shownSubs.map((ch) => (
                <div
                  key={ch.channel_id}
                  className={`subs-chip ${ch.enabled ? "" : "disabled"} ${selSubs.has(ch.channel_id) ? "selected" : ""}`}
                  onClick={(e) => clickSelectSub(e, ch.channel_id)}
                  aria-selected={selSubs.has(ch.channel_id)}
                >
                  {ch.thumbnail ? (
                    <img src={ch.thumbnail} alt="" className="subs-avatar" loading="lazy" referrerPolicy="no-referrer" />
                  ) : (
                    <span className="subs-avatar subs-avatar-fallback">{ch.title.slice(0, 1)}</span>
                  )}
                  <div className="subs-chip-body">
                    <a className="subs-name" href={`https://www.youtube.com/channel/${ch.channel_id}`} target="_blank" rel="noreferrer" title={ch.title}>
                      {ch.title}
                    </a>
                    <span className="subs-sub">{ch.subscriber_text || ch.video_count_text || "已关注"}</span>
                  </div>
                  <Toggle
                    checked={ch.enabled}
                    onChange={() => toggleSub(ch)}
                    ariaLabel={ch.title}
                  />
                  <button
                    className="icon-btn icon-btn-sm icon-btn-danger"
                    onClick={() => removeSub(ch)}
                    title="移除该频道"
                    aria-label={`移除频道 ${ch.title}`}
                  >
                    <X size={13} />
                  </button>
                </div>
              ))}
            </div>
            {visibleSubs.length > 12 && (
              <button className="text-btn subs-more" onClick={() => setSubsExpanded((v) => !v)}>
                {subsExpanded ? "收起" : `展开全部 ${visibleSubs.length} 个频道`}
              </button>
            )}
          </>
        )}
      </section>

      {loading ? (
        <div className="topic-grid">
          {[1, 2].map((i) => (
            <div className="topic-card skeleton-card" key={i} style={{ minHeight: 260 }}>
              <div className="skeleton-body">
                <div className="skeleton skeleton-line w-40" />
                <div className="skeleton skeleton-line w-90" />
                <div className="skeleton skeleton-line w-70" />
              </div>
            </div>
          ))}
        </div>
      ) : regularTopics.length === 0 ? (
        <EmptyState
          icon={<Radar size={28} />}
          title="还没有兴趣主题"
          actions={<button className="btn btn-primary" onClick={openCreate}><Plus size={16} /> 新建主题</button>}
        />
      ) : (
        <div className="topic-grid">
          {regularTopics.map((t) => (
            <article
              key={t.id}
              className={`topic-card card ${!t.enabled ? "topic-disabled" : ""} ${selTopics.has(t.id) ? "selected" : ""}`}
              onClick={(e) => clickSelectTopic(e, t.id)}
              aria-selected={selTopics.has(t.id)}
            >
              <div className="topic-head">
                <div className="topic-title-wrap">
                  <div className="topic-title-row">
                    <h3 title={t.name}>{t.name}</h3>
                  </div>
                  {t.brief && <p className="topic-brief clamp-2">{t.brief}</p>}
                </div>
                <div className="topic-head-actions">
                  <Toggle checked={t.enabled} onChange={() => toggleEnabled(t)} label={t.enabled ? "已启用" : "已停用"} disabled={togglingId === t.id} />
                </div>
              </div>

              <div className="topic-tags">
                {t.keywords.map((k, idx) => (
                  <span key={k} className={`kw-chip ${idx === 0 ? "kw-primary" : ""}`} title={k}>
                    {idx === 0 && <Sparkles size={12} />}
                    {k}
                  </span>
                ))}
                {t.exclude_keywords.length > 0 && (
                  <span className="exclude-tags">
                    排除：{t.exclude_keywords.join("、")}
                  </span>
                )}
              </div>

              <div className="topic-filters">
                <span><Clock3 size={14} /> {formatDuration(t.min_duration)} – {formatDuration(t.max_duration)}</span>
                {t.min_views > 0 && <span><Eye size={14} /> 播放 ≥ {formatViews(t.min_views)}</span>}
                {t.enabled && t.auto_scan && <span><CalendarClock size={14} /> 每 {formatInterval(t.scan_interval_minutes)}扫描</span>}
                {t.is_sample && <span>示例主题</span>}
                <span><Filter size={14} /> 每轮最多 {t.max_results} 条</span>
                <span><Tag size={14} /> {t.sort_by === "date" ? "最新发布优先" : "相关度优先"}</span>
                {t.upload_within_days > 0 && <span>近 {t.upload_within_days} 天</span>}
              </div>

              {t.kb ? (
                <Link to={`/knowledge?kb=${t.kb.id}`} className="topic-kb">
                  <BookOpen size={14} />
                  知识库「{t.kb.name}」·{" "}
                  {t.kb.status === "ready" ? `${t.kb.entry_count} 条标准译名` : t.kb.status === "failed" ? "搭建失败，点此重试" : "搭建中"}
                </Link>
              ) : (
                <button
                  type="button"
                  className="topic-kb topic-kb-btn"
                  onClick={async () => {
                    try {
                      await post(`/api/topics/${t.id}/kb`);
                      toast.push(`已开始为「${t.name}」搭建知识库`, "success");
                      await load();
                    } catch (err: any) {
                      toast.push(err.message || "无法开始搭建", "error");
                    }
                  }}
                >
                  <BookOpen size={14} /> 为该主题搭建知识库
                </button>
              )}

              <div className="topic-stats">
                <div>
                  <span>待确认</span>
                  <strong>{t.inbox_count}</strong>
                </div>
                <div>
                  <span>已确认</span>
                  <strong>{t.confirmed_count}</strong>
                </div>
                <div>
                  <span>视频库</span>
                  <strong>{t.video_count}</strong>
                </div>
                <div className="topic-lastscan">
                  <span>上次扫描</span>
                  <strong>{t.last_scan_at ? relativeTime(t.last_scan_at) : "尚未扫描"}</strong>
                </div>
              </div>

              <div className="topic-foot">
                <button className="btn btn-secondary btn-sm" onClick={() => scan(t)} disabled={!t.enabled || scanningId !== null}>
                  {scanningId === t.id ? <Spinner size={14} /> : <ScanSearch size={15} />}
                  {scanningId === t.id ? "扫描中…" : "立即扫描"}
                </button>
                <div className="topic-foot-right">
                  <button className="btn btn-ghost btn-sm" onClick={() => openEdit(t)}>
                    <Edit3 size={14} /> 编辑
                  </button>
                  <button className="btn btn-ghost btn-sm topic-delete-btn" onClick={() => setDeleteTarget(t)}>
                    <Trash2 size={14} /> 删除
                  </button>
                </div>
              </div>
            </article>
          ))}
        </div>
      )}

      <Modal
        open={modalOpen}
        onClose={() => !saving && setModalOpen(false)}
        title={editing ? "编辑兴趣主题" : "新建兴趣主题"}
        size="lg"
        footer={
          !editing && createStep === "describe" ? (
            <>
              <button className="btn btn-secondary" onClick={() => setModalOpen(false)} disabled={nlBusy}>取消</button>
              <button className="btn btn-primary" onClick={understandWithAi} disabled={nlBusy || !nlText.trim()}>
                {nlBusy ? <Spinner size={15} /> : <Sparkles size={15} />}
                {nlBusy ? "模型正在了解…" : "让模型先了解一下"}
              </button>
            </>
          ) : !editing && createStep === "confirm" ? (
            <>
              <button className="btn btn-ghost" onClick={() => setCreateStep("describe")} disabled={nlBusy}>重写描述</button>
              <button className="btn btn-primary" onClick={fillFromUnderstanding} disabled={nlBusy}>
                {nlBusy ? <Spinner size={15} /> : <Check size={15} />}
                {nlBusy ? "正在补全筛选条件…" : "方向对，补全筛选条件"}
              </button>
            </>
          ) : (
            <>
              {formError && <span className="modal-error"><X size={14} /> {formError}</span>}
              {!editing && (
                <button className="btn btn-ghost" onClick={() => setCreateStep("confirm")} disabled={saving}>上一步</button>
              )}
              <button className="btn btn-secondary" onClick={() => setModalOpen(false)} disabled={saving}>取消</button>
              <button className="btn btn-primary" onClick={submit} disabled={saving}>
                {saving ? <Spinner size={15} /> : editing ? <Edit3 size={15} /> : <Plus size={15} />}
                {saving ? "保存中…" : editing ? "保存修改" : "创建并开始扫描"}
              </button>
            </>
          )
        }
      >
        {!editing && createStep === "describe" && (
          <div className="topic-describe">
            <textarea
              className="input textarea topic-describe-input"
              rows={3}
              autoFocus
              value={nlText}
              onChange={(e) => setNlText(e.target.value)}
              placeholder="写一个关键词或一句话描述，例如：韩国女团打歌舞台"
            />
          </div>
        )}

        {!editing && createStep === "confirm" && understanding && (
          <div className="topic-confirm">
            <div className="field">
              <label>主题名称</label>
              <input
                className="input"
                value={understanding.name}
                onChange={(e) => setUnderstanding({ ...understanding, name: e.target.value })}
                maxLength={60}
              />
            </div>

            <div className="field">
              <label>模型的理解</label>
              <textarea
                className="input textarea"
                rows={2}
                value={understanding.summary}
                onChange={(e) => setUnderstanding({ ...understanding, summary: e.target.value })}
              />
            </div>

            {understanding.directions.length > 0 && (
              <div className="field">
                <label>内容方向（点选保留，模型会按勾中的方向补关键词）</label>
                <div className="pick-group">
                  {understanding.directions.map((d) => (
                    <button
                      key={d}
                      type="button"
                      className={`pick-chip ${pickedDirections.includes(d) ? "on" : ""}`}
                      onClick={() => togglePick(pickedDirections, setPickedDirections, d)}
                      aria-pressed={pickedDirections.includes(d)}
                    >
                      {d}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {understanding.excludes.length > 0 && (
              <div className="field">
                <label>排除方向</label>
                <div className="pick-group">
                  {understanding.excludes.map((d) => (
                    <button
                      key={d}
                      type="button"
                      className={`pick-chip ${pickedExcludes.includes(d) ? "on" : ""}`}
                      onClick={() => togglePick(pickedExcludes, setPickedExcludes, d)}
                      aria-pressed={pickedExcludes.includes(d)}
                    >
                      {d}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {understanding.questions.length > 0 && (
              <div className="field">
                <label>模型想确认</label>
                <ul className="topic-questions">
                  {understanding.questions.map((q) => (
                    <li key={q}>{q}</li>
                  ))}
                </ul>
              </div>
            )}

            <div className="field">
              <label>要补充或纠正的（可留空）</label>
              <input
                className="input"
                value={directionNote}
                onChange={(e) => setDirectionNote(e.target.value)}
                placeholder="例如：不要直播回放；只要 10 分钟以上的"
              />
            </div>
          </div>
        )}

        {(editing || createStep === "review") && (
        <>
        <div className="field">
          <label>主题名称</label>
          <input
            className="input"
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
            placeholder="例如：AI 编程工具与智能体"
            maxLength={60}
          />
        </div>

        {!advancedOpen && (
          <div className="topic-summary">
            <div className="topic-summary-chips">
              {form.keywords.length ? (
                form.keywords.map((k) => <span key={k} className="kw-chip">{k}</span>)
              ) : (
                <span className="muted small">还没有关键词，点「高级设置」补充</span>
              )}
            </div>
            <div className="topic-summary-meta">
              <span>{form.min_minutes}–{form.max_minutes} 分钟</span>
              {form.min_views > 0 && <span>播放 ≥ {formatViews(form.min_views)}</span>}
              {form.upload_within_days > 0 && <span>近 {form.upload_within_days} 天</span>}
              <span>每轮最多 {form.max_results} 条</span>
              <span>{form.sort_by === "date" ? "最新优先" : "相关度优先"}</span>
            </div>
          </div>
        )}

        <button type="button" className="adv-toggle" onClick={() => setAdvancedOpen((v) => !v)} aria-expanded={advancedOpen}>
          {advancedOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />} 高级设置
        </button>

        {advancedOpen && (
          <div className="form-grid">
            <div className="field span-2">
              <label>兴趣说明</label>
              <textarea
                className="input textarea"
                rows={3}
                value={form.brief}
                onChange={(e) => setForm({ ...form, brief: e.target.value })}
                placeholder="描述你关注的具体方向、喜欢的讲解风格与不想要的内容。"
              />
            </div>
            <div className="field span-2">
              <label>搜索关键词 · 每轮固定首词，轮换其余两条</label>
              <TagInput value={form.keywords} onChange={(v) => setForm({ ...form, keywords: v })} placeholder="首词固定搜索，其余每轮轮换两条" tone="accent" />
            </div>
            <div className="field span-2">
              <label>排除关键词</label>
              <TagInput value={form.exclude_keywords} onChange={(v) => setForm({ ...form, exclude_keywords: v })} placeholder="输入要排除的词，按回车添加" />
            </div>
            <div className="field">
              <label>最短时长（分钟）</label>
              <input type="number" className="input" min={1} max={720} value={form.min_minutes} onChange={(e) => setForm({ ...form, min_minutes: Number(e.target.value) })} />
            </div>
            <div className="field">
              <label>最长时长（分钟）</label>
              <input type="number" className="input" min={1} max={1440} value={form.max_minutes} onChange={(e) => setForm({ ...form, max_minutes: Number(e.target.value) })} />
            </div>
            <div className="field">
              <label>最低播放量</label>
              <input type="number" className="input" min={0} step={1000} value={form.min_views} onChange={(e) => setForm({ ...form, min_views: Number(e.target.value) })} />
            </div>
            <div className="field">
              <label>每轮最多新增候选</label>
              <input type="number" className="input" min={3} max={30} value={form.max_results} onChange={(e) => setForm({ ...form, max_results: Number(e.target.value) })} />
            </div>
            <div className="field">
              <label>搜索排序</label>
              <select className="input select" value={form.sort_by} onChange={(e) => setForm({ ...form, sort_by: e.target.value as "relevance" | "date" })}>
                <option value="relevance">相关度优先</option>
                <option value="date">最新发布优先</option>
              </select>
            </div>
            <div className="field">
              <label>发布窗口</label>
              <select className="input select" value={form.upload_within_days} onChange={(e) => setForm({ ...form, upload_within_days: Number(e.target.value) })}>
                <option value={0}>不限发布时间</option>
                <option value={7}>近 7 天</option>
                <option value={30}>近 30 天</option>
                <option value={90}>近 90 天</option>
                <option value={365}>近一年</option>
              </select>
            </div>
            <div className="field">
              <label>自动扫描间隔（小时）</label>
              <input type="number" className="input" min={0.25} step={0.25} value={form.interval_hours} onChange={(e) => setForm({ ...form, interval_hours: Number(e.target.value) })} />
            </div>
            <div className="field field-toggles">
              <label>运行选项</label>
              <div className="toggle-row">
                <Toggle checked={form.enabled} onChange={(v) => setForm({ ...form, enabled: v })} label="启用主题（参与扫描）" />
              </div>
              <div className="toggle-row">
                <Toggle checked={form.auto_scan} onChange={(v) => setForm({ ...form, auto_scan: v })} label="按间隔自动扫描" />
              </div>
              {!editing && (
                <div className="toggle-row">
                  <Toggle checked={form.auto_kb} onChange={(v) => setForm({ ...form, auto_kb: v })} label="同时搭建相关知识库" />
                </div>
              )}
            </div>
          </div>
        )}
        </>
        )}
      </Modal>


      <Modal
        open={!!deleteTarget}
        onClose={() => !deleting && setDeleteTarget(null)}
        title="删除这个兴趣主题？"
        size="sm"
        footer={
          <>
            <button className="btn btn-secondary" onClick={() => setDeleteTarget(null)} disabled={deleting}>取消</button>
            <button className="btn btn-danger" onClick={confirmDelete} disabled={deleting}>
              {deleting ? <Spinner size={15} /> : <Trash2 size={15} />} 确认删除
            </button>
          </>
        }
      >
        <p className="modal-text">
          将删除主题「{deleteTarget?.name}」以及它在「今日片单」中的 {deleteTarget?.inbox_count ?? 0} 条待确认候选、{deleteTarget?.confirmed_count ?? 0} 条已确认记录。已下载到视频库的视频与译制成果会保留。
        </p>
      </Modal>
    </div>
  );
}
