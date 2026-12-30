import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, usePageState } from "../navigation";
import {
  BookOpen,
  Database,
  Info,
  Layers,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  Wand2,
  X,
} from "lucide-react";
import { del, get, post, put } from "../api";
import { useApp, useToast } from "../state";
import { EmptyState, Modal, PageHeader, ProgressBar, Spinner, TagInput, Toggle } from "../components/ui";
import type { Job, KbEntry, KnowledgeBase } from "../types";
import { formatDateTime } from "../utils";

const STATUS_META: Record<string, { label: string; tone: "jade" | "gold" | "danger" | "info" | "neutral" }> = {
  ready: { label: "已就绪", tone: "jade" },
  building: { label: "搭建中", tone: "info" },
  paused: { label: "已暂停，可在任务中心继续", tone: "gold" },
  queued: { label: "排队中", tone: "info" },
  draft: { label: "待搭建", tone: "gold" },
  failed: { label: "搭建失败", tone: "danger" },
};

const SUGGESTIONS = [
  { name: "K-pop 流行文化", keywords: ["Kpop", "K-pop", "케이팝", "韩流"], description: "K-pop 团体、成员、粉丝名、打歌节目与饭圈术语的标准简体中文译名。" },
  { name: "韩剧与韩国综艺", keywords: ["Kdrama", "韩剧", "Korean variety show"], description: "韩剧、韩国综艺、演员与电视台、流媒体平台的标准译名与常用梗。" },
  { name: "Minecraft 我的世界", keywords: ["Minecraft", "我的世界", "MC"], description: "Minecraft 生物、方块、物品、机制与社区术语的标准简体中文译名。" },
  { name: "漫威与 DC 超级英雄", keywords: ["Marvel", "DC", " superhero"], description: "超级英雄、反派、演员、影视作品与漫画术语的官方中文译名。" },
  { name: "AI 与大模型", keywords: ["AI", "LLM", "Agent", "人工智能"], description: "AI 公司、模型、产品、技术概念与常见缩写的通行中文译名。" },
];

interface KbForm {
  name: string;
  keywords: string[];
  description: string;
  auto_build: boolean;
}

/** Parse "ko: 최애，ja: 推し" into {"ko": "최애", "ja": "推し"}. */
function parseLangs(text: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const part of (text || "").split(/[,，;；\n]/)) {
    const idx = part.search(/[:：]/);
    if (idx <= 0) continue;
    const code = part.slice(0, idx).trim().toLowerCase();
    const val = part.slice(idx + 1).trim();
    if (code && val) out[code] = val;
  }
  return out;
}

function formatLangs(langs?: Record<string, string>): string {
  return Object.entries(langs || {}).map(([k, v]) => `${k}: ${v}`).join("，");
}

export function KnowledgePage() {
  const { system, refreshStats } = useApp();
  const toast = useToast();
  const [kbs, setKbs] = useState<KnowledgeBase[]>([]);
  const [selectedId, setSelectedId] = usePageState<number | null>("selected", Number(new URLSearchParams(window.location.search).get("kb")) || null);
  const selectedRef = useRef(selectedId);
  selectedRef.current = selectedId;
  const detailRequest = useRef(0);
  const [detail, setDetail] = useState<KnowledgeBase | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("全部");
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<KnowledgeBase | null>(null);
  const [form, setForm] = useState<KbForm>({ name: "", keywords: [], description: "", auto_build: true });
  const [saving, setSaving] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<KnowledgeBase | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [entryForm, setEntryForm] = useState({ source: "", target: "", category: "", aliases: "", note: "", langs: "" });
  const [entrySaving, setEntrySaving] = useState(false);
  const [editEntry, setEditEntry] = useState<KbEntry | null>(null);
  const [editForm, setEditForm] = useState({ source: "", target: "", category: "", aliases: "", note: "", langs: "" });
  const [editSaving, setEditSaving] = useState(false);

  const loadList = useCallback(async () => {
    try {
      const res = await get<{ items: KnowledgeBase[] }>("/api/kbs");
      setKbs(res.items);
      setSelectedId((prev) => {
        if (prev && res.items.some((k) => k.id === prev)) return prev;
        return res.items[0]?.id ?? null;
      });
    } catch (err: any) {
      toast.push(err.message || "加载知识库失败", "error");
    } finally {
      setLoading(false);
    }
  }, [toast]);

  const loadDetail = useCallback(async (id: number, silent = false) => {
    if (id !== selectedRef.current) return;
    const request = ++detailRequest.current;
    const isCurrent = () => id === selectedRef.current && request === detailRequest.current;
    if (!silent) setDetailLoading(true);
    try {
      const res = await get<{ kb: KnowledgeBase }>(`/api/kbs/${id}`);
      if (isCurrent()) setDetail(res.kb);
    } catch (err: any) {
      if (isCurrent() && !silent) toast.push(err.message || "加载知识库详情失败", "error");
    } finally {
      if (isCurrent()) setDetailLoading(false);
    }
  }, [toast]);

  const loadJobs = useCallback(async () => {
    try {
      const res = await get<{ items: Job[] }>("/api/jobs?limit=30");
      setJobs(res.items);
    } catch {
      /* ignore */
    }
  }, []);

  useEffect(() => {
    loadList();
    loadJobs();
    const timer = window.setInterval(() => {
      loadList();
      loadJobs();
    }, 3000);
    return () => window.clearInterval(timer);
  }, [loadList, loadJobs]);

  useEffect(() => {
    setCategory("全部");
    setQuery("");
    setAddOpen(false);
    if (selectedId) loadDetail(selectedId);
    else setDetail(null);
  }, [selectedId, loadDetail]);

  // While a build job is active for the selected KB, refresh its detail quickly.
  const activeBuild = useMemo(() => {
    if (!selectedId) return null;
    return (
      jobs.find(
        (j) => j.type === "kb_build" && (j.status === "queued" || j.status === "running") && Number(j.detail?.kb_id) === selectedId,
      ) || null
    );
  }, [jobs, selectedId]);

  useEffect(() => {
    if (!selectedId || !activeBuild) return;
    const timer = window.setInterval(() => loadDetail(selectedId, true), 1800);
    return () => window.clearInterval(timer);
  }, [selectedId, activeBuild, loadDetail]);

  // When a build finishes, reload the list/detail once.
  const lastBuild = useMemo(() => {
    if (!selectedId) return null;
    return (
      jobs.find(
        (j) => j.type === "kb_build" && j.status === "done" && Number(j.detail?.kb_id) === selectedId,
      ) || null
    );
  }, [jobs, selectedId]);
  const addedEntries = ((lastBuild?.detail?.added_entries as any[]) || []).filter((e) => e && e.source);

  const prevBuildStatus = useMemo(() => {
    if (!selectedId) return "";
    const latest = jobs.find((j) => j.type === "kb_build" && Number(j.detail?.kb_id) === selectedId);
    return latest ? `${latest.id}:${latest.status}` : "";
  }, [jobs, selectedId]);
  useEffect(() => {
    if (!selectedId || !prevBuildStatus) return;
    if (prevBuildStatus.endsWith(":done") || prevBuildStatus.endsWith(":failed") || prevBuildStatus.endsWith(":paused")) {
      loadList();
      loadDetail(selectedId, true);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [prevBuildStatus]);

  const openCreate = () => {
    setEditing(null);
    setForm({ name: "", keywords: [], description: "", auto_build: true });
    setFormOpen(true);
  };

  const openEdit = (kb: KnowledgeBase) => {
    setEditing(kb);
    setForm({ name: kb.name, keywords: kb.keywords, description: kb.description, auto_build: false });
    setFormOpen(true);
  };

  const submitForm = async () => {
    if (!form.name.trim()) {
      toast.push("请填写知识库名称", "error");
      return;
    }
    if (!form.keywords.length) {
      toast.push("请至少填写一个关键词，例如 Kpop", "error");
      return;
    }
    setSaving(true);
    try {
      if (editing) {
        await put(`/api/kbs/${editing.id}`, { name: form.name, keywords: form.keywords, description: form.description, auto_build: false });
        toast.push("知识库信息已更新", "success");
        setFormOpen(false);
        await loadList();
        await loadDetail(editing.id, true);
      } else {
        const res = await post<{ kb: KnowledgeBase; job: any; warning?: string }>("/api/kbs", form);
        setFormOpen(false);
        toast.push(res.warning || "知识库已创建，正在自动搭建知识体系…", res.warning ? "info" : "success");
        await loadList();
        if (res.kb?.id) setSelectedId(res.kb.id);
        await loadJobs();
        refreshStats();
      }
    } catch (err: any) {
      toast.push(err.message || "保存失败", "error");
    } finally {
      setSaving(false);
    }
  };

  const [focusTarget, setFocusTarget] = useState<{ kb: KnowledgeBase; refresh: boolean } | null>(null);
  const [focusText, setFocusText] = useState("");

  const startBuild = async (kb: KnowledgeBase, focus = "") => {
    setBusy(`build:${kb.id}`);
    try {
      await post(`/api/kbs/${kb.id}/build`, focus ? { focus } : undefined);
      toast.push(`已开始自动搭建「${kb.name}」，通常需要 30–90 秒`, "success");
      await Promise.all([loadJobs(), loadList()]);
    } catch (err: any) {
      toast.push(err.message || "无法开始搭建", "error");
    } finally {
      setBusy(null);
    }
  };

  const startRefresh = async (kb: KnowledgeBase, focus = "") => {
    setBusy(`refresh:${kb.id}`);
    try {
      await post(`/api/kbs/${kb.id}/build`, { refresh: true, ...(focus ? { focus } : {}) });
      toast.push(`已开始增量更新「${kb.name}」：只补充新条目，现有条目与手动修改会保留`, "success");
      await Promise.all([loadJobs(), loadList()]);
    } catch (err: any) {
      toast.push(err.message || "无法开始更新", "error");
    } finally {
      setBusy(null);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await del(`/api/kbs/${deleteTarget.id}`);
      toast.push(`已删除知识库「${deleteTarget.name}」`, "info");
      setDeleteTarget(null);
      setSelectedId(null);
      setDetail(null);
      await loadList();
      refreshStats();
    } catch (err: any) {
      toast.push(err.message || "删除失败", "error");
    } finally {
      setDeleting(false);
    }
  };

  const submitEntry = async () => {
    if (!detail) return;
    if (!entryForm.source.trim() || !entryForm.target.trim()) {
      toast.push("请填写原文名称与标准简体中文译名", "error");
      return;
    }
    setEntrySaving(true);
    try {
      await post(`/api/kbs/${detail.id}/entries`, {
        source: entryForm.source.trim(),
        target: entryForm.target.trim(),
        category: entryForm.category.trim() || "通用",
        aliases: entryForm.aliases.split(/[,，、]/).map((s) => s.trim()).filter(Boolean),
        langs: parseLangs(entryForm.langs),
        note: entryForm.note.trim(),
      });
      toast.push("已添加条目", "success");
      setEntryForm({ source: "", target: "", category: "", aliases: "", note: "", langs: "" });
      setAddOpen(false);
      await Promise.all([loadDetail(detail.id, true), loadList()]);
      refreshStats();
    } catch (err: any) {
      toast.push(err.message || "添加失败", "error");
    } finally {
      setEntrySaving(false);
    }
  };

  const openEditEntry = (e: KbEntry) => {
    setEditEntry(e);
    setEditForm({
      source: e.source,
      target: e.target,
      category: e.category || "",
      aliases: (e.aliases || []).join(", "),
      note: e.note || "",
      langs: formatLangs(e.langs),
    });
  };

  const submitEditEntry = async () => {
    if (!detail || !editEntry) return;
    if (!editForm.source.trim() || !editForm.target.trim()) {
      toast.push("请填写原文名称与标准简体中文译名", "error");
      return;
    }
    setEditSaving(true);
    try {
      await put(`/api/kbs/${detail.id}/entries/${editEntry.id}`, {
        source: editForm.source.trim(),
        target: editForm.target.trim(),
        category: editForm.category.trim() || "通用",
        aliases: editForm.aliases.split(/[,，、]/).map((s) => s.trim()).filter(Boolean),
        langs: parseLangs(editForm.langs),
        note: editForm.note.trim(),
      });
      toast.push("条目已更新", "success");
      setEditEntry(null);
      await Promise.all([loadDetail(detail.id, true), loadList()]);
    } catch (err: any) {
      toast.push(err.message || "保存失败", "error");
    } finally {
      setEditSaving(false);
    }
  };

  const removeEntry = async (entry: KbEntry) => {
    if (!detail) return;
    setBusy(`entry:${entry.id}`);
    try {
      await del(`/api/kbs/${detail.id}/entries/${entry.id}`);
      await Promise.all([loadDetail(detail.id, true), loadList()]);
      refreshStats();
    } catch (err: any) {
      toast.push(err.message || "删除失败", "error");
    } finally {
      setBusy(null);
    }
  };

  const categories = detail?.categories?.length ? detail.categories : Array.from(new Set((detail?.entries || []).map((e) => e.category)));
  const filteredEntries = useMemo(() => {
    const entries = detail?.entries || [];
    const q = query.trim().toLowerCase();
    return entries.filter((e) => {
      if (category !== "全部" && e.category !== category) return false;
      if (!q) return true;
      return `${e.source} ${e.target} ${(e.aliases || []).join(" ")} ${Object.values(e.langs || {}).join(" ")} ${e.note}`.toLowerCase().includes(q);
    });
  }, [detail, query, category]);

  const llmReady = !!system?.llm_configured;
  const buildJobFor = (kbId: number) =>
    jobs.find((j) => j.type === "kb_build" && (j.status === "queued" || j.status === "running") && Number(j.detail?.kb_id) === kbId);
  const failedJobFor = (kbId: number) =>
    jobs.find((j) => j.type === "kb_build" && j.status === "failed" && Number(j.detail?.kb_id) === kbId);

  const currentBuild = activeBuild || (selectedId ? buildJobFor(selectedId) : null);
  const pausedBuild = jobs.find(j => j.type === "kb_build" && j.status === "paused" && Number(j.detail?.kb_id) === selectedId);
  const currentBuildFailed = selectedId && detail?.status === "failed" ? failedJobFor(selectedId) : null;

  return (
    <div className="page-enter">
      <PageHeader
        title="知识库"
        actions={
          <button className="btn btn-primary" onClick={openCreate}>
            <Plus size={16} /> 新建知识库
          </button>
        }
      />

      {loading ? (
        <div className="card skeleton-card" style={{ minHeight: 220 }}>
          <div className="skeleton-body">
            <div className="skeleton skeleton-line w-30" />
            <div className="skeleton skeleton-line w-80" />
            <div className="skeleton skeleton-line w-60" />
          </div>
        </div>
      ) : kbs.length === 0 ? (
        <EmptyState
          icon={<BookOpen size={28} />}
          title="还没有知识库"
          actions={
            <button className="btn btn-primary" onClick={openCreate}>
              <Plus size={16} /> 新建知识库
            </button>
          }
        />
      ) : (
        <div className="kb-layout">
          <aside className="kb-list">
            {kbs.map((kb) => {
              const meta = STATUS_META[kb.status] || STATUS_META.draft;
              const building = !!buildJobFor(kb.id) || kb.status === "building";
              return (
                <button
                  key={kb.id}
                  className={`kb-item ${selectedId === kb.id ? "active" : ""}`}
                  onClick={() => setSelectedId(kb.id)}
                >
                  <div className="kb-item-icon"><BookOpen size={17} /></div>
                  <div className="kb-item-body">
                    <div className="kb-item-name">
                      {kb.name}
                      {kb.is_builtin && <span className="kb-builtin">内置</span>}
                    </div>
                    <div className="kb-item-meta">
                      <span>{kb.entry_count} 条译名</span>
                      <span className="dot-sep">·</span>
                      <span>{building ? "正在搭建…" : meta.label}</span>
                    </div>
                  </div>
                  <i className={`dot ${kb.status === "ready" ? "dot-ok" : building ? "dot-warn" : "dot-off"}`} />
                </button>
              );
            })}
            <div className="kb-list-tip">
              <Info size={14} />
              <span>重新搭建仅替换模型生成的条目，手动添加和修改的条目会保留。</span>
            </div>
          </aside>

          <section className="kb-detail">
            {!detail || detail.id !== selectedId || detailLoading ? (
              <div className="card skeleton-card" style={{ minHeight: 300 }}>
                <div className="skeleton-body">
                  <div className="skeleton skeleton-line w-30" />
                  <div className="skeleton skeleton-line w-80" />
                  <div className="skeleton skeleton-line w-60" />
                </div>
              </div>
            ) : (
              <>
                <div className="card kb-head-card">
                  <div className="kb-head-top">
                    <div>
                      <div className="kb-head-title-row">
                        <h2>{detail.name}</h2>
                      </div>
                      <div className="kb-keywords">
                        {detail.keywords.map((k) => (
                          <span key={k} className="meta-text">{k}</span>
                        ))}
                      </div>
                    </div>
                    <div className="kb-head-actions">
                      {pausedBuild ? (
                        <Link className="btn btn-secondary btn-sm" to={`/jobs#job-${pausedBuild.id}`}>搭建已暂停 · 去继续</Link>
                      ) : llmReady ? (
                        <>
                          <button
                            className="btn btn-primary btn-sm"
                            onClick={() => { setFocusText(""); setFocusTarget({ kb: detail, refresh: false }); }}
                            disabled={!!currentBuild || busy === `build:${detail.id}`}
                          >
                            {currentBuild || busy === `build:${detail.id}` ? <Spinner size={14} /> : <Wand2 size={14} />}
                            {detail.entry_count > 0 ? "用模型重新搭建" : "自动搭建"}
                          </button>
                          {detail.entry_count > 0 && (
                            <button
                              className="btn btn-secondary btn-sm"
                              onClick={() => { setFocusText(""); setFocusTarget({ kb: detail, refresh: true }); }}
                              disabled={!!currentBuild || busy === `refresh:${detail.id}`}
                              title="只补充新条目，保留现有条目与手动修改"
                            >
                              {busy === `refresh:${detail.id}` ? <Spinner size={14} /> : <RefreshCw size={14} />}
                              增量更新
                            </button>
                          )}
                        </>
                      ) : (
                        <Link to="/settings?section=llm" className="btn btn-secondary btn-sm">
                          <Sparkles size={14} /> 配置模型后可自动搭建
                        </Link>
                      )}
                      <button className="icon-btn" onClick={() => openEdit(detail)} title="编辑名称与关键词" aria-label="编辑知识库">
                        <Pencil size={15} />
                      </button>
                      <button className="icon-btn icon-btn-danger" onClick={() => setDeleteTarget(detail)} title="删除知识库" aria-label="删除知识库">
                        <Trash2 size={15} />
                      </button>
                    </div>
                  </div>

                  {detail.description && <p className="kb-desc">{detail.description}</p>}
                  {detail.summary && (
                    <details className="kb-summary">
                      <summary className="kb-summary-label"><Database size={14} /> 知识体系概要</summary>
                      <p>{detail.summary}</p>
                    </details>
                  )}
                  <div className="kb-stats-line">
                    {detail.is_builtin && <span>内置示例</span>}
                    <span><Layers size={14} /> {detail.entry_count} 条标准译名 · {categories.length} 个分类</span>
                    {detail.built_at && <span>最近搭建：{formatDateTime(detail.built_at)}</span>}
                    {detail.model && <span>模型：{detail.model}</span>}
                  </div>

                  {addedEntries.length > 0 && (
                    <div className="kb-added">
                      <div className="kb-added-head">
                        <RefreshCw size={14} /> 本次{lastBuild?.detail?.refresh ? "增量更新" : "搭建"}新增 {addedEntries.length} 条
                      </div>
                      <div className="kb-added-list">
                        {addedEntries.slice(0, 60).map((e, i) => (
                          <span key={i} className="kb-added-item">
                            <b>{e.source}</b> → {e.target}
                          </span>
                        ))}
                      </div>
                    </div>
                  )}

                  {currentBuild && (
                    <div className="kb-build-progress">
                      <div className="job-progress-top">
                        <span className="job-progress-stage">
                          <Spinner size={14} /> {currentBuild.stage || "搭建知识库"} · {Math.round(currentBuild.progress)}%
                        </span>
                        <span className="job-progress-msg">{currentBuild.message}</span>
                      </div>
                      <ProgressBar value={currentBuild.progress} tone="accent" animated />
                    </div>
                  )}
                  {!currentBuild && detail.status === "failed" && (
                    <div className="callout callout-danger" style={{ marginTop: 14 }}>
                      <Info size={16} />
                      <div className="callout-body">
                        <div className="callout-text">
                          上次搭建失败：{currentBuildFailed?.error || "模型调用未成功，请检查翻译模型配置后重试。"}
                        </div>
                      </div>
                    </div>
                  )}
                  {!llmReady && detail.entry_count === 0 && (
                    <div className="callout callout-info" style={{ marginTop: 14 }}>
                      <Info size={16} />
                      <div className="callout-text">
                        当前知识库还是空的。配置翻译模型后点击「自动搭建」，模型会按分类生成标准译名；你也可以手动添加条目。
                      </div>
                    </div>
                  )}
                </div>

                <div className="card kb-entries-card">
                  <div className="kb-entries-head">
                    <div className="card-title">标准译名条目</div>
                    <div className="kb-entries-tools">
                      <div className="search-box">
                        <Search size={15} />
                        <input
                          value={query}
                          onChange={(e) => setQuery(e.target.value)}
                          placeholder="搜索原文、译名或别名…"
                          aria-label="搜索条目"
                        />
                        {query && (
                          <button className="search-clear" onClick={() => setQuery("")} aria-label="清空搜索">
                            <X size={13} />
                          </button>
                        )}
                      </div>
                      <button className="btn btn-secondary btn-sm" onClick={() => { setAddOpen((o) => !o); setEntryForm({ source: "", target: "", category: category !== "全部" ? category : "", aliases: "", note: "", langs: "" }); }}>
                        {addOpen ? <X size={14} /> : <Plus size={14} />} {addOpen ? "收起" : "手动添加"}
                      </button>
                    </div>
                  </div>

                  {categories.length > 0 && (
                    <div className="kb-cats">
                      {["全部", ...categories].map((c) => (
                        <button key={c} className={`kb-cat ${category === c ? "active" : ""}`} onClick={() => setCategory(c)}>
                          {c}
                          <span>{c === "全部" ? detail.entries?.length || 0 : (detail.entries || []).filter((e) => e.category === c).length}</span>
                        </button>
                      ))}
                    </div>
                  )}

                  {addOpen && (
                    <div className="kb-add-form">
                      <div className="kb-add-row">
                        <input className="input" placeholder="原文写法，如 BTS / 방탄소년단" value={entryForm.source} onChange={(e) => setEntryForm({ ...entryForm, source: e.target.value })} />
                        <input className="input" placeholder="标准简体中文译名，如 防弹少年团" value={entryForm.target} onChange={(e) => setEntryForm({ ...entryForm, target: e.target.value })} />
                        <input className="input" placeholder="分类，如 团体" value={entryForm.category} onChange={(e) => setEntryForm({ ...entryForm, category: e.target.value })} />
                      </div>
                      <div className="kb-add-row">
                        <input className="input" placeholder="别名（逗号分隔，用于字幕匹配）：방탄소년단, Bangtan Boys" value={entryForm.aliases} onChange={(e) => setEntryForm({ ...entryForm, aliases: e.target.value })} />
                        <input className="input" placeholder="多语言写法（可选）：ko: 방탄소년단，ja: 防弾少年団" value={entryForm.langs} onChange={(e) => setEntryForm({ ...entryForm, langs: e.target.value })} />
                      </div>
                      <div className="kb-add-row">
                        <input className="input" placeholder="简短说明（可选）" value={entryForm.note} onChange={(e) => setEntryForm({ ...entryForm, note: e.target.value })} />
                        <button className="btn btn-primary btn-sm" onClick={submitEntry} disabled={entrySaving}>
                          {entrySaving ? <Spinner size={14} /> : <Plus size={14} />} 添加
                        </button>
                      </div>
                    </div>
                  )}

                  {filteredEntries.length === 0 ? (
                    <div className="cue-empty">
                      <Info size={18} />
                      <span>
                        {detail.entry_count === 0
                          ? "还没有条目。可以点击上方「自动搭建」让模型生成，或手动添加。"
                          : "没有符合条件的条目，试试清空搜索或切换分类。"}
                      </span>
                    </div>
                  ) : (
                    <div className="kb-table-wrap">
                      <table className="kb-table">
                        <thead>
                          <tr>
                            <th>原文 / 别名</th>
                            <th>标准简体中文译名</th>
                            <th>多语言写法</th>
                            <th>分类</th>
                            <th>说明</th>
                            <th />
                          </tr>
                        </thead>
                        <tbody>
                          {filteredEntries.map((e) => (
                            <tr key={e.id}>
                              <td>
                                <div className="kb-source">{e.source}</div>
                                {e.aliases?.length > 0 && <div className="kb-aliases">{e.aliases.join(" · ")}</div>}
                              </td>
                              <td><span className="kb-target">{e.target}</span></td>
                              <td>
                                {e.langs && Object.keys(e.langs).length > 0 ? (
                                  <div className="kb-langs">
                                    {Object.entries(e.langs).map(([code, val]) => (
                                      <span className="kb-lang-chip" key={code} title={`${code}：${val}`}>
                                        <b>{code}</b>{val}
                                      </span>
                                    ))}
                                  </div>
                                ) : (
                                  <span className="muted">—</span>
                                )}
                              </td>
                              <td className="meta-text">{e.category}</td>
                              <td className="kb-note">{e.note || <span className="muted">—</span>}</td>
                              <td className="kb-row-actions">
                                <button
                                  className="icon-btn icon-btn-sm"
                                  onClick={() => openEditEntry(e)}
                                  title="编辑条目"
                                  aria-label={`编辑条目 ${e.source}`}
                                >
                                  <Pencil size={14} />
                                </button>
                                <button
                                  className="icon-btn icon-btn-danger icon-btn-sm"
                                  onClick={() => removeEntry(e)}
                                  disabled={busy === `entry:${e.id}`}
                                  title="删除条目"
                                  aria-label={`删除条目 ${e.source}`}
                                >
                                  {busy === `entry:${e.id}` ? <Spinner size={13} /> : <Trash2 size={14} />}
                                </button>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              </>
            )}
          </section>
        </div>
      )}

      {/* Create / edit modal */}
      <Modal
        open={!!focusTarget}
        onClose={() => setFocusTarget(null)}
        title={focusTarget?.refresh ? "增量更新" : "用模型重新搭建"}
        size="sm"
        footer={
          <>
            <button className="btn btn-secondary" onClick={() => setFocusTarget(null)}>
              取消
            </button>
            <button
              className="btn btn-primary"
              onClick={() => {
                if (!focusTarget) return;
                const { kb, refresh } = focusTarget;
                setFocusTarget(null);
                if (refresh) startRefresh(kb, focusText.trim());
                else startBuild(kb, focusText.trim());
              }}
            >
              开始
            </button>
          </>
        }
      >
        <p className="field-hint">{focusTarget?.refresh ? "只补充新词，保留已有条目。" : "替换模型生成的条目，保留手动添加和修改的词条。"}</p>
        <textarea
          className="input textarea"
          maxLength={600}
          rows={4}
          value={focusText}
          onChange={(e) => setFocusText(e.target.value)}
          placeholder="想让模型重点补充什么方向？例如：多收录综艺与打歌节目术语、补充成员昵称与粉丝黑话"
        />
      </Modal>

      <Modal
        open={formOpen}
        onClose={() => setFormOpen(false)}
        title={editing ? "编辑知识库" : "新建知识库"}
        size="md"
        footer={
          <>
            <button className="btn btn-secondary" onClick={() => setFormOpen(false)} disabled={saving}>取消</button>
            <button className="btn btn-primary" onClick={submitForm} disabled={saving}>
              {saving ? <Spinner size={15} /> : editing ? <Pencil size={15} /> : <Wand2 size={15} />}
              {editing ? "保存修改" : form.auto_build ? "创建并自动搭建" : "仅创建"}
            </button>
          </>
        }
      >
        <div className="kb-form">
          <div className="field">
            <label>知识库名称</label>
            <input className="input" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="例如 Kpop / 韩剧 / Minecraft" />
          </div>
          <div className="field">
            <label>关键词 <span className="field-hint">输入后回车，可多个；用于识别视频是否属于该领域</span></label>
            <TagInput value={form.keywords} onChange={(v) => setForm({ ...form, keywords: v })} placeholder="例如 Kpop、K-pop、케이팝，回车添加" />
          </div>
          <div className="field">
            <label>补充说明 <span className="field-hint">可选</span></label>
            <textarea
              className="input textarea"
              rows={3}
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
              placeholder="例如：主要看韩国偶像团体的打歌舞台、访谈和 vlog，需要准确的团体名、成员名、粉丝名与饭圈术语。"
            />
          </div>
          {!editing && (
            <>
              <div className="field-toggle-line">
                <div>
                  <label className="no-margin">创建后立即自动搭建</label>
                  <span className="field-hint">
                    按分类生成标准译名，同步收录设置中选定的语言，并检索社区讨论整理梗与圈内用语；约 1–2 分钟。
                    {!llmReady && " 当前尚未配置翻译模型，创建后可稍后再搭建。"}
                  </span>
                </div>
                <Toggle checked={form.auto_build} onChange={(v) => setForm({ ...form, auto_build: v })} />
              </div>
              {!editing && (
                <div className="kb-suggest">
                  <div className="kb-suggest-label">快速填入示例：</div>
                  <div className="kb-suggest-list">
                    {SUGGESTIONS.map((s) => (
                      <button
                        key={s.name}
                        type="button"
                        className="kb-suggest-item"
                        onClick={() => setForm({ name: s.name, keywords: s.keywords, description: s.description, auto_build: form.auto_build })}
                      >
                        {s.name}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </Modal>

      {/* Edit entry modal */}
      <Modal
        open={!!editEntry}
        onClose={() => !editSaving && setEditEntry(null)}
        title="编辑条目"
        size="md"
        footer={
          <>
            <button className="btn btn-secondary" onClick={() => setEditEntry(null)} disabled={editSaving}>取消</button>
            <button className="btn btn-primary" onClick={submitEditEntry} disabled={editSaving}>
              {editSaving ? <Spinner size={15} /> : <Pencil size={15} />} 保存修改
            </button>
          </>
        }
      >
        <div className="kb-form">
          <div className="kb-edit-row">
            <div className="field">
              <label>原文写法</label>
              <input className="input" value={editForm.source} onChange={(e) => setEditForm({ ...editForm, source: e.target.value })} />
            </div>
            <div className="field">
              <label>标准简体中文译名</label>
              <input className="input" value={editForm.target} onChange={(e) => setEditForm({ ...editForm, target: e.target.value })} />
            </div>
          </div>
          <div className="kb-edit-row">
            <div className="field">
              <label>分类</label>
              <input className="input" value={editForm.category} onChange={(e) => setEditForm({ ...editForm, category: e.target.value })} />
            </div>
            <div className="field">
              <label>多语言写法</label>
              <input
                className="input"
                value={editForm.langs}
                onChange={(e) => setEditForm({ ...editForm, langs: e.target.value })}
                placeholder="ko: 최애，ja: 推し"
              />
            </div>
          </div>
          <div className="field">
            <label>别名（逗号分隔，用于字幕匹配）</label>
            <input className="input" value={editForm.aliases} onChange={(e) => setEditForm({ ...editForm, aliases: e.target.value })} />
          </div>
          <div className="field">
            <label>说明</label>
            <textarea className="input textarea" rows={2} value={editForm.note} onChange={(e) => setEditForm({ ...editForm, note: e.target.value })} />
          </div>
        </div>
      </Modal>

      {/* Delete modal */}
      <Modal
        open={!!deleteTarget}
        onClose={() => setDeleteTarget(null)}
        title="删除这个知识库？"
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
          「{deleteTarget?.name}」中的 {deleteTarget?.entry_count ?? 0} 条标准译名会被一并删除，之后翻译时不再命中这些译名。此操作不可撤销。
        </p>
      </Modal>
    </div>
  );
}
