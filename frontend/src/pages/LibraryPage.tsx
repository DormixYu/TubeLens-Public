import { Recovery } from "../components/Recovery";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, usePageState } from "../navigation";
import {
  AlertCircle,
  ArrowRight,
  CheckCheck,
  CheckCircle2,
  Eye,
  FileArchive,
  Info,
  Languages,
  LayoutGrid,
  List,
  RefreshCw,
  ScanText,
  Search,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { del, get, post } from "../api";
import { useApp, useToast } from "../state";
import { Chip, EmptyState, Modal, PageHeader, ProgressBar, Spinner, Thumb } from "../components/ui";
import { PipelineStepper } from "../components/PipelineStepper";
import type { Video } from "../types";
import {
  JOB_LABELS,
  PHASE_LABELS,
  formatDate,
  formatDuration,
  formatViews,
  phaseTone,
  relativeTime,
} from "../utils";

type TabKey = "all" | "active" | "attention" | "ready";

export function LibraryPage() {
  const { system, refreshStats } = useApp();
  const toast = useToast();
  const [videos, setVideos] = useState<Video[]>([]);
  const [loading, setLoading] = useState(true);
  const [tab, setTab] = usePageState<TabKey>("tab", "all");
  const [query, setQuery] = usePageState("query", "");
  const [busy, setBusy] = useState<string | null>(null);
  const [view, setView] = useState<"list" | "grid">(() => (localStorage.getItem("tubelens.libraryView") === "grid" ? "grid" : "list"));
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [bulkBusy, setBulkBusy] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Video | null>(null);
  const [deleting, setDeleting] = useState(false);

  const changeView = (next: "list" | "grid") => {
    setView(next);
    try {
      localStorage.setItem("tubelens.libraryView", next);
    } catch {
      /* ignore */
    }
  };

  const clickSelect = (e: React.MouseEvent, videoId: string) => {
    const t = e.target as HTMLElement;
    if (t.closest("a, button, input, textarea, select, label")) return;
    toggleSelect(videoId);
  };

  const toggleSelect = (videoId: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(videoId)) next.delete(videoId);
      else next.add(videoId);
      return next;
    });
  };

  const bulkDelete = async () => {
    if (!selected.size) return;
    setBulkBusy(true);
    let ok = 0;
    const failed: string[] = [];
    for (const vid of Array.from(selected)) {
      try {
        await del(`/api/videos/${vid}`);
        ok += 1;
      } catch {
        failed.push(vid);
      }
    }
    setBulkBusy(false);
    setSelected(new Set(failed));
    toast.push(
      failed.length ? `已将 ${ok} 条视频移入回收站，${failed.length} 条失败` : `已将 ${ok} 条视频移入回收站`,
      failed.length ? "error" : "success",
    );
    await Promise.all([load(), refreshStats()]);
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await del(`/api/videos/${deleteTarget.video_id}`);
      toast.push("已移入回收站", "success");
      setDeleteTarget(null);
      await Promise.all([load(), refreshStats()]);
    } catch (err: any) {
      toast.push(err.message || "删除失败", "error");
    } finally {
      setDeleting(false);
    }
  };

  const load = useCallback(async () => {
    try {
      const res = await get<{ items: Video[] }>("/api/videos");
      setVideos(res.items);
      const existing = new Set(res.items.map((v) => v.video_id));
      setSelected((prev) => {
        const next = new Set([...prev].filter((id) => existing.has(id)));
        return next.size === prev.size ? prev : next;
      });
    } catch (err: any) {
      toast.push(err.message || "加载视频库失败", "error");
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    load();
    const timer = window.setInterval(() => {
      load();
      refreshStats();
    }, 2600);
    return () => window.clearInterval(timer);
  }, [load, refreshStats]);

  // Titles are shown in Chinese: ask the backend to translate any that are not cached yet.
  const translating = useRef(false);
  const lastTranslateAt = useRef(0);
  useEffect(() => {
    if (!videos.length || translating.current) return;
    if (!videos.some((v) => !v.title_zh)) return;
    if (Date.now() - lastTranslateAt.current < 60000) return;
    translating.current = true;
    lastTranslateAt.current = Date.now();
    post<{ ok: boolean; translated: number }>("/api/titles/translate", { kind: "videos", limit: 40 })
      .then((res) => (res.ok && res.translated > 0 ? load() : undefined))
      .catch(() => undefined)
      .finally(() => {
        translating.current = false;
      });
  }, [videos, load]);

  const counts = useMemo(() => {
    return {
      all: videos.length,
      active: videos.filter((v) => v.phase === "active" || v.phase === "queued").length,
      attention: videos.filter((v) => v.phase === "failed" || v.phase === "attention").length,
      ready: videos.filter((v) => v.phase === "ready").length,
    };
  }, [videos]);

  const filtered = useMemo(() => {
    let list = videos;
    if (tab === "active") list = list.filter((v) => v.phase === "active" || v.phase === "queued");
    if (tab === "attention") list = list.filter((v) => v.phase === "failed" || v.phase === "attention");
    if (tab === "ready") list = list.filter((v) => v.phase === "ready");
    if (query.trim()) {
      const q = query.trim().toLowerCase();
      list = list.filter(
        (v) =>
          v.title.toLowerCase().includes(q) ||
          (v.title_zh || "").toLowerCase().includes(q) ||
          (v.channel || "").toLowerCase().includes(q),
      );
    }
    return list;
  }, [videos, tab, query]);

  const allSelected = filtered.length > 0 && filtered.every((v) => selected.has(v.video_id));
  const toggleSelectAll = () => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (allSelected) filtered.forEach((v) => next.delete(v.video_id));
      else filtered.forEach((v) => next.add(v.video_id));
      return next;
    });
  };


  const act = async (video: Video, action: "translate" | "review" | "burn" | "retry" | "download" | "extract", successMsg: string) => {
    setBusy(`${video.video_id}:${action}`);
    try {
      if (action === "extract") await post(`/api/videos/${video.video_id}/extract`, { method: "auto", chain_review: true });
      else await post(`/api/videos/${video.video_id}/${action}`);
      toast.push(successMsg, "success");
      await Promise.all([load(), refreshStats()]);
    } catch (err: any) {
      toast.push(err.message || "操作失败", "error");
    } finally {
      setBusy(null);
    }
  };

  const needsConfig = (video: Video): "llm" | "cookies" | null => {
    const err = `${video.error || ""} ${video.last_failed_job?.error || ""}`;
    if (/Cookies|登录验证|人机校验|bot/i.test(err)) return "cookies";
    if (/翻译模型|模型配置|API Key|模型服务/i.test(err)) return "llm";
    if ((video.phase === "downloaded" || video.phase === "translated") && !system?.llm_configured) return "llm";
    return null;
  };

  const renderActions = (v: Video) => {
    const active = v.active_job;
    if (active) {
      return (
        <Link to={`/videos/${v.video_id}`} className="btn btn-secondary btn-sm">
          查看进度 <ArrowRight size={15} />
        </Link>
      );
    }
    const paused = Object.values(v.latest_jobs).find(j => j?.status === "paused");
    if (paused) return <Link to={`/jobs#job-${paused.id}`} className="btn btn-secondary">
      {JOB_LABELS[paused.type]}已暂停 · 去继续
    </Link>;
    const cfg = needsConfig(v);
    const b = busy?.startsWith(v.video_id) ? busy.split(":")[1] : null;

    if (v.phase === "failed" || v.phase === "attention") {
      const failedType = v.last_failed_job?.type || "download";
      return (
        <>
          {cfg ? (
            <Link to={`/settings?section=${cfg === "cookies" ? "download" : cfg}`} className="btn btn-primary btn-sm">
              去配置{cfg === "cookies" ? " Cookies" : "模型"}
            </Link>
          ) : (
            <button
              className="btn btn-primary btn-sm"
              onClick={() =>
                act(
                  v,
                  failedType === "download" ? "download" : "retry",
                  failedType === "download" ? "已重新加入下载队列" : `已重新发起${JOB_LABELS[failedType]}任务`,
                )
              }
              disabled={!!busy}
            >
              {b ? <Spinner size={14} /> : <RefreshCw size={14} />} 重试{JOB_LABELS[failedType]}
            </button>
          )}
          <Link to={`/videos/${v.video_id}`} className="btn btn-secondary btn-sm">详情</Link>
        </>
      );
    }

    if (v.phase === "downloaded") {
      if (!v.has_source_subtitle) {
        if (system?.extract?.any) {
          return (
            <>
              <button
                className="btn btn-primary btn-sm"
                onClick={() => act(v, "extract", "已开始识别字幕（画面字幕 OCR / 语音识别），完成后自动翻译")}
                disabled={!!busy}
              >
                {b === "extract" ? <Spinner size={14} /> : <ScanText size={14} />} 识别字幕
              </button>
              <Link to={`/videos/${v.video_id}`} className="btn btn-secondary btn-sm">详情</Link>
            </>
          );
        }
        return (
          <>
            <span className="action-hint"><AlertCircle size={14} /> 无可用字幕</span>
            <Link to={`/videos/${v.video_id}`} className="btn btn-secondary btn-sm">详情</Link>
          </>
        );
      }
      if (!system?.llm_configured) {
        return (
          <>
            <Link to="/settings?section=llm" className="btn btn-primary btn-sm">配置翻译模型</Link>
            <Link to={`/videos/${v.video_id}`} className="btn btn-secondary btn-sm">详情</Link>
          </>
        );
      }
      return (
        <>
          <button
            className="btn btn-primary btn-sm"
            onClick={() => act(v, "translate", "已开始翻译并审校，请稍候")}
            disabled={!!busy}
          >
            {b ? <Spinner size={14} /> : <Languages size={15} />} 翻译并审校
          </button>
          <Link to={`/videos/${v.video_id}`} className="btn btn-secondary btn-sm">详情</Link>
        </>
      );
    }

    if (v.phase === "translated") {
      if (!system?.llm_configured) {
        return (
          <>
            <Link to="/settings?section=llm" className="btn btn-primary btn-sm">配置翻译模型</Link>
            <Link to={`/videos/${v.video_id}`} className="btn btn-secondary btn-sm">查看译文</Link>
          </>
        );
      }
      return (
        <>
          <button
            className="btn btn-primary btn-sm"
            onClick={() => act(v, "review", "已开始审校")}
            disabled={!!busy}
          >
            {b ? <Spinner size={14} /> : <ShieldCheck size={15} />} 开始审校
          </button>
          <Link to={`/videos/${v.video_id}`} className="btn btn-secondary btn-sm">查看译文</Link>
        </>
      );
    }

    if (v.phase === "reviewed") {
      return (
        <>
          <button
            className="btn btn-primary btn-sm"
            onClick={() => act(v, "burn", "已开始重编码并烧录字幕")}
            disabled={!!busy}
          >
            {b ? <Spinner size={14} /> : <Sparkles size={15} />} 生成内嵌视频
          </button>
          <Link to={`/videos/${v.video_id}?tab=review`} className="btn btn-secondary btn-sm">审校报告</Link>
        </>
      );
    }

    if (v.phase === "ready") {
      return (
        <>
          <Link to={`/videos/${v.video_id}?tab=preview`} className="btn btn-primary btn-sm">
            查看成片 <ArrowRight size={15} />
          </Link>
          <a className="btn btn-secondary btn-sm" href={`/api/videos/${v.video_id}/export?include_embedded=true`}>
            <FileArchive size={14} /> 成片包
          </a>
        </>
      );
    }

    return (
      <Link to={`/videos/${v.video_id}`} className="btn btn-secondary btn-sm">
        查看详情
      </Link>
    );
  };

  return (
    <div className="page-enter">
      <PageHeader
        title="视频库"
        actions={
          <>
            <Recovery onChange={async () => { await Promise.all([load(), refreshStats()]); }} />
            <Link to="/" className="btn btn-primary">去今日片单挑片</Link>
          </>
        }
      />

      <div className="toolbar toolbar-library">
        <div className="tabs">
          {(
            [
              ["all", "全部", counts.all],
              ["active", "处理中", counts.active],
              ["attention", "需处理", counts.attention],
              ["ready", "已就绪", counts.ready],
            ] as [TabKey, string, number][]
          ).map(([key, label, count]) => (
            <button key={key} className={`tab ${tab === key ? "active" : ""}`} onClick={() => setTab(key)}>
              {label}
              <span>{count}</span>
              {key === "active" && count > 0 && <i className="tab-live" />}
            </button>
          ))}
        </div>
        <button type="button" className="text-btn" onClick={toggleSelectAll}>
          <CheckCheck size={14} /> {allSelected ? "取消全选" : "全选当前"}
        </button>
        <div className="toolbar-right">
          <div className="search-box">
            <Search size={15} />
            <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索标题或频道" aria-label="搜索视频库" />
            {query && (
              <button className="search-clear" onClick={() => setQuery("")} aria-label="清空搜索">
                <X size={13} />
              </button>
            )}
          </div>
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

      {loading ? (
        <div className="video-list">
          {[1, 2].map((i) => (
            <div className="video-card skeleton-card" key={i} style={{ minHeight: 190 }}>
              <div className="skeleton skeleton-thumb" style={{ width: 260, height: 146 }} />
              <div className="skeleton-body">
                <div className="skeleton skeleton-line w-30" />
                <div className="skeleton skeleton-line w-80" />
                <div className="skeleton skeleton-line w-60" />
              </div>
            </div>
          ))}
        </div>
      ) : videos.length === 0 ? (
        <EmptyState
          icon={<Languages size={28} />}
          title="视频库还是空的"
          description="在「今日片单」确认下载后，视频会出现在这里。"
          actions={
            <Link to="/" className="btn btn-primary">
              去今日片单挑片
            </Link>
          }
        />
      ) : filtered.length === 0 ? (
        <EmptyState
          icon={<Search size={28} />}
          title="没有符合条件的视频"

          actions={
            <button className="btn btn-secondary" onClick={() => { setTab("all"); setQuery(""); }}>
              查看全部视频
            </button>
          }
        />
      ) : view === "grid" ? (
        <div className="video-grid">
          {filtered.map((v) => {
            const active = v.active_job;
            return (
              <article
                key={v.video_id}
                className={`video-tile card video-card-${v.phase} ${selected.has(v.video_id) ? "selected" : ""}`}
                onClick={(e) => clickSelect(e, v.video_id)}
                aria-selected={selected.has(v.video_id)}
              >
                <Link to={`/videos/${v.video_id}`} className="video-tile-cover">
                  <Thumb src={v.thumbnail} alt={v.title} duration={formatDuration(v.duration)} />
                  {v.phase === "ready" && (
                    <span className="ready-ribbon"><CheckCircle2 size={13} /> 成片就绪</span>
                  )}
                </Link>
                <div className="video-tile-body">
                  <div className="video-tile-top">
                    <Chip tone={phaseTone(v.phase)}>{active ? `${JOB_LABELS[active.type]}中` : PHASE_LABELS[v.phase] || v.phase}</Chip>
                    <button
                      className="icon-btn icon-btn-sm icon-btn-danger"
                      onClick={() => setDeleteTarget(v)}
                      title="移入回收站"
                      aria-label={`删除 ${v.title}`}
                    >
                      <Trash2 size={14} />
                    </button>
                  </div>
                  <Link to={`/videos/${v.video_id}`} className="video-tile-title" title={v.title}>
                    {v.title_zh || v.title}
                  </Link>
                  <div className="video-tile-meta">{v.channel || "未知频道"}</div>
                  {active && (
                    <div className="video-tile-progress">
                      <ProgressBar value={active.progress} tone={active.type === "download" ? "accent" : active.type === "burn" ? "jade" : "info"} animated />
                    </div>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      ) : (
        <div className="video-list">
          {filtered.map((v) => {
            const active = v.active_job;
            const note = v.latest_jobs.download?.detail?.auto_chain_note;
            const errorMsg = v.last_failed_job?.error || v.error;
            const showError = (v.phase === "failed" || v.phase === "attention") && errorMsg;
            return (
              <article
                key={v.video_id}
                className={`video-card video-card-${v.phase} ${selected.has(v.video_id) ? "selected" : ""}`}
                onClick={(e) => clickSelect(e, v.video_id)}
                aria-selected={selected.has(v.video_id)}
              >
                <Link to={`/videos/${v.video_id}`} className="video-cover">
                  <Thumb
                    src={v.thumbnail}
                    alt={v.title}
                    duration={formatDuration(v.duration)}
                    badge={v.is_demo ? <span className="thumb-topic">演示样片</span> : undefined}
                  />
                  {v.phase === "ready" && (
                    <span className="ready-ribbon"><CheckCircle2 size={14} /> 成片就绪</span>
                  )}
                </Link>
                <div className="video-main">
                  <div className="video-head">
                    <div className="video-head-text">
                      <div className="video-kicker">
                        <span>{v.channel || "未知频道"}</span>
                        <span className="dot-sep">·</span>
                        <span>{formatViews(v.view_count)} 次播放</span>
                        {v.upload_date && (
                          <>
                            <span className="dot-sep">·</span>
                            <span>{formatDate(v.upload_date)}</span>
                          </>
                        )}
                        <span className="dot-sep">·</span>
                        <span>更新于 {relativeTime(v.updated_at)}</span>
                      </div>
                      <Link to={`/videos/${v.video_id}`} className="video-title" title={v.title}>
                        {v.title_zh || v.title}
                      </Link>
                    </div>
                    <div className="video-head-badges">
                      <button
                        className="icon-btn icon-btn-sm icon-btn-danger"
                        onClick={() => setDeleteTarget(v)}
                        title="移入回收站"
                        aria-label={`删除 ${v.title}`}
                      >
                        <Trash2 size={14} />
                      </button>
                      {v.is_demo && <Chip tone="gold">演示样片</Chip>}
                      <Chip tone={phaseTone(v.phase)}>{active ? `${JOB_LABELS[active.type]}中` : PHASE_LABELS[v.phase] || v.phase}</Chip>
                      {v.manifest?.review_stale && <Chip tone="gold">报告已过期</Chip>}
                      {v.manifest?.embedded_stale && <Chip tone="gold">成片已过期</Chip>}
                      {v.review_summary && (
                        <span className={`score-badge ${v.review_summary.passed ? "score-pass" : "score-warn"}`} title="字幕审校综合评分">
                          <ShieldCheck size={13} /> {v.review_summary.overall_score}
                        </span>
                      )}
                    </div>
                  </div>

                  <PipelineStepper video={v} compact />

                  {active && (
                    <div className="job-progress">
                      <div className="job-progress-top">
                        <span className="job-progress-stage">
                          <Spinner size={14} /> {active.stage || JOB_LABELS[active.type]} · {Math.round(active.progress)}%
                        </span>
                        <span className="job-progress-msg">{active.message}</span>
                      </div>
                      <ProgressBar value={active.progress} tone={active.type === "download" ? "accent" : active.type === "burn" ? "jade" : "info"} animated />
                    </div>
                  )}

                  {showError && (
                    <div className={`callout ${v.phase === "attention" ? "callout-warn" : "callout-danger"}`}>
                      <AlertCircle size={16} />
                      <div className="callout-body">
                        <div className="callout-text">{errorMsg}</div>
                        {v.phase === "attention" && (
                          <div className="callout-sub">之前已生成的成果仍然保留；重新执行对应步骤即可刷新。</div>
                        )}
                      </div>
                    </div>
                  )}

                  {!active && !showError && v.phase === "downloaded" && (
                    <div className="callout callout-info">
                      <Info size={16} />
                      <div className="callout-text">
                        {!v.has_source_subtitle
                          ? system?.extract?.any
                            ? "该视频没有上传者字幕或 YouTube 自动字幕。点击「识别字幕」可按设置顺序提取内嵌软字幕、OCR 识别画面硬字幕或语音识别（ASR），完成后自动进入翻译。"
                            : "该视频没有可用字幕，暂时无法翻译。可到「设置 → 字幕识别」开启画面字幕 OCR / 语音识别；配置 Cookies 后重新下载也可能获取字幕。"
                          : note || "素材已下载完成，等待开始翻译。"}
                      </div>
                    </div>
                  )}

                  <div className="video-foot">
                    <div className="video-actions">{renderActions(v)}</div>
                    <div className="video-exports">
                      {v.has_source && (
                        <a className="export-link" href={`/api/videos/${v.video_id}/export?include_embedded=false`} title="下载原视频、上传者字幕、封面、简介与译审文件">
                          <FileArchive size={14} /> 素材包
                        </a>
                      )}
                      {v.has_embedded && (
                        <a className="export-link" href={`/api/videos/${v.video_id}/export?include_embedded=true`} title="下载内嵌成片与封面">
                          <FileArchive size={14} /> 成片包
                        </a>
                      )}
                      <Link to={`/videos/${v.video_id}`} className="export-link">
                        <Eye size={14} /> 字幕与报告
                      </Link>
                    </div>
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      )}

      {selected.size > 0 && (
        <div className="selection-bar">
          <div className="selection-info">
            <span className="selection-count">{selected.size}</span>
            <span>条已选</span>
          </div>
          <div className="selection-actions">
            <button className="btn btn-dark-ghost btn-sm" onClick={() => setSelected(new Set())} disabled={bulkBusy}>
              清空
            </button>
            <button className="btn btn-danger btn-sm" onClick={bulkDelete} disabled={bulkBusy}>
              {bulkBusy ? <Spinner size={14} /> : <Trash2 size={14} />} 移入回收站
            </button>
          </div>
        </div>
      )}

      <Modal
        open={!!deleteTarget}
        onClose={() => !deleting && setDeleteTarget(null)}
        title="移入回收站"
        size="sm"
        footer={
          <>
            <button className="btn btn-secondary" onClick={() => setDeleteTarget(null)} disabled={deleting}>
              取消
            </button>
            <button className="btn btn-danger" onClick={confirmDelete} disabled={deleting}>
              {deleting ? <Spinner size={15} /> : <Trash2 size={15} />} 移入回收站
            </button>
          </>
        }
      >
        <p className="modal-text">视频、字幕历史与导出包会移入回收站，可随时恢复。</p>
      </Modal>
    </div>
  );
}
