import { CueTools, type Check } from "../components/CueTools";
import { Recovery } from "../components/Recovery";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, ReturnButton, useReturn } from "../navigation";
import { useLocation, useParams, useSearchParams } from "react-router-dom";
import {
  AlertCircle,
  ArrowUpRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Download,
  Eye,
  FileArchive,
  FileJson,
  FileText,
  Film,
  FolderOpen,
  Image as ImageIcon,
  Info,
  Languages,
  Link2,
  Play,
  RefreshCw,
  ScanText,
  Search,
  ShieldCheck,
  Sparkles,
  Subtitles,
  Trash2,
  Video as VideoIcon,
  X,
} from "lucide-react";
import { del, get, post, put } from "../api";
import { useApp, useToast } from "../state";
import { Chip, EmptyState, Modal, ProgressBar, Spinner, Thumb } from "../components/ui";
import { PipelineStepper } from "../components/PipelineStepper";
import { ReviewReport } from "../components/ReviewReport";
import type { CueView, SubtitleView, Video, VideoFile } from "../types";
import {
  CATEGORY_LABELS,
  JOB_LABELS,
  PHASE_LABELS,
  SEVERITY_LABELS,
  formatDate,
  formatDuration,
  formatViews,
  languageLabel,
  sourceKindLabel,
} from "../utils";

type TabKey = "subtitles" | "review" | "preview" | "files";

const FILE_ICONS: Record<string, any> = {
  video: VideoIcon,
  image: ImageIcon,
  subtitle: Subtitles,
  report: FileText,
  meta: FileJson,
};

export function VideoDetailPage() {
  const { videoId = "" } = useParams();

  return <VideoDetail key={videoId} videoId={videoId} />;
}

function VideoDetail({ videoId }: { videoId: string }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const { state } = useLocation();
  const back = useReturn();
  const { system, refreshStats } = useApp();
  const toast = useToast();
  const tab = (["subtitles", "review", "preview", "files"].includes(searchParams.get("tab") || "")
    ? (searchParams.get("tab") as TabKey)
    : "subtitles");
  const [detail, setDetail] = useState<Video | null>(null);
  const [subtitles, setSubtitles] = useState<SubtitleView | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [descOpen, setDescOpen] = useState(false);
  const [confirm, setConfirm] = useState<{ action: "translate" | "review" | "burn" | "fusion"; title: string; desc: string; label: string } | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const sigRef = useRef("");
  const loadSeq = useRef(0);

  const load = useCallback(
    async (forceSubtitles = false) => {
      if (!videoId) return;
      const request = ++loadSeq.current;
      try {
        const d = await get<Video>(`/api/videos/${videoId}`);
        if (request !== loadSeq.current) return;
        setDetail(d);
        setLoadError(null);
        const sig = [
          d.video_id,
          d.manifest?.subtitle_revision,
          d.updated_at,
          d.has_translation,
          d.has_review,
          d.has_embedded,
          (d.jobs || []).map((j) => `${j.id}:${j.status}`).join(","),
        ].join("|");
        if (forceSubtitles || sig !== sigRef.current) {
          try {
            const s = await get<SubtitleView>(`/api/videos/${videoId}/subtitles`);
            if (request !== loadSeq.current) return;
            sigRef.current = sig;
            setSubtitles(s);
          } catch {
            if (request !== loadSeq.current) return;
            sigRef.current = "";
            setSubtitles(null);
          }
        }
      } catch (err: any) {
        if (request !== loadSeq.current) return;
        setLoadError(err.message || "加载视频失败");
      } finally {
        if (request === loadSeq.current) setLoading(false);
      }
    },
    [videoId],
  );

  // The title is shown in Chinese: translate it once if it is not cached yet.
  const translating = useRef(false);
  const lastTranslateAt = useRef(0);
  useEffect(() => {
    if (!detail || detail.title_zh || translating.current) return;
    if (Date.now() - lastTranslateAt.current < 60000) return;
    translating.current = true;
    lastTranslateAt.current = Date.now();
    post<{ ok: boolean; translated: number }>("/api/titles/translate", { kind: "videos", limit: 40 })
      .then((res) => (res.ok && res.translated > 0 ? load() : undefined))
      .catch(() => undefined)
      .finally(() => {
        translating.current = false;
      });
  }, [detail, load]);

  useEffect(() => {
    setLoading(true);
    sigRef.current = "";
    load(true);
    const timer = window.setInterval(() => load(), 2200);
    return () => window.clearInterval(timer);
  }, [load]);

  const changeTab = (t: TabKey) => {
    const next = new URLSearchParams(searchParams);
    if (t === "subtitles") next.delete("tab");
    else next.set("tab", t);
    setSearchParams(next, { replace: true, state });
  };

  const runAction = async (action: "translate" | "review" | "burn" | "retry" | "download" | "extract" | "fusion", successMsg: string) => {
    if (!detail) return;
    setBusy(action);
    try {
      if (action === "extract" || action === "fusion") await post(`/api/videos/${detail.video_id}/extract`, { method: action === "fusion" ? action : "auto", chain_review: true });
      else await post(`/api/videos/${detail.video_id}/${action}`);
      toast.push(successMsg, "success");
      setConfirm(null);
      await load(true);
      refreshStats();
    } catch (err: any) {
      toast.push(err.message || "操作失败", "error");
    } finally {
      setBusy(null);
    }
  };

  const handleDelete = async () => {
    if (!detail) return;
    setDeleting(true);
    try {
      await del(`/api/videos/${detail.video_id}`);
      toast.push("已移入回收站，可在视频库恢复。", "info");
      refreshStats();
      back();
    } catch (err: any) {
      toast.push(err.message || "删除失败", "error");
    } finally {
      setDeleting(false);
      setDeleteOpen(false);
    }
  };

  const embeddedFile = useMemo(() => {
    if (!detail?.files || !detail.embedded_video) return null;
    return detail.files.find((f) => f.rel === detail.embedded_video) || null;
  }, [detail]);

  if (loading && !detail) {
    return (
      <div className="page-enter">
        <div className="skeleton skeleton-line w-20" style={{ marginBottom: 18 }} />
        <div className="detail-hero skeleton-card" style={{ minHeight: 220 }}>
          <div className="skeleton skeleton-thumb" style={{ width: 320, height: 180 }} />
          <div className="skeleton-body">
            <div className="skeleton skeleton-line w-30" />
            <div className="skeleton skeleton-line w-80" />
            <div className="skeleton skeleton-line w-60" />
          </div>
        </div>
      </div>
    );
  }

  if (!detail) {
    return (
      <div className="page-enter">
        <EmptyState
          icon={<Film size={28} />}
          title="没有找到这条视频"
          description={loadError || "它可能已从视频库中删除。"}
          actions={<ReturnButton fallback />}
        />
      </div>
    );
  }

  const v = detail;
  const active = v.active_job;
  const errorMsg = v.last_failed_job?.error || v.error;
  const showError = (v.phase === "failed" || v.phase === "attention") && errorMsg;
  const errText = `${v.last_failed_job?.error || ""} ${v.error || ""}`;
  const needsCookies = /Cookies|登录验证|人机校验|bot/i.test(errText);
  const needsLlm = /翻译模型|模型配置|API Key|模型服务/i.test(errText) || ((v.phase === "downloaded" || v.phase === "translated") && !system?.llm_configured);
  const downloadWarning = v.manifest?.download_warning || v.latest_jobs.download?.detail?.warning;
  const chainNote = v.latest_jobs.download?.detail?.auto_chain_note;
  const canExtract = !!system?.extract?.any;
  const extraction = v.extraction || null;

  const renderPrimary = () => {
    if (active) {
      return (
        <button className="btn btn-primary btn-lg" disabled>
          <Spinner size={17} /> 正在{JOB_LABELS[active.type]} · {Math.round(active.progress)}%
        </button>
      );
    }
    const paused = Object.values(v.latest_jobs).find(j => j?.status === "paused");
    if (paused) return <Link to={`/jobs#job-${paused.id}`} className="btn btn-secondary">
      {JOB_LABELS[paused.type]}已暂停 · 去继续
    </Link>;
    if (v.phase === "failed" || v.phase === "attention") {
      if (needsCookies) {
        return (
          <Link to="/settings?section=download" className="btn btn-primary btn-lg">
            去配置 Cookies
          </Link>
        );
      }
      if (needsLlm) {
        return (
          <Link to="/settings?section=llm" className="btn btn-primary btn-lg">
            去配置翻译模型
          </Link>
        );
      }
      const ft = v.last_failed_job?.type || "download";
      return (
        <button
          className="btn btn-primary btn-lg"
          onClick={() =>
            runAction(ft === "download" ? "download" : "retry", ft === "download" ? "已重新加入下载队列" : `已重新发起${JOB_LABELS[ft]}任务`)
          }
          disabled={!!busy}
        >
          {busy ? <Spinner size={16} /> : <RefreshCw size={16} />} 重试{JOB_LABELS[ft]}
        </button>
      );
    }
    if (v.phase === "downloaded") {
      if (!v.has_source_subtitle) {
        if (canExtract) {
          return (
            <button className="btn btn-primary btn-lg" onClick={() => runAction("extract", "已开始识别字幕（画面字幕 OCR / 语音识别），完成后自动翻译")} disabled={!!busy}>
              {busy === "extract" ? <Spinner size={16} /> : <ScanText size={17} />} 识别字幕（OCR / ASR）
            </button>
          );
        }
        return (
          <button className="btn btn-primary btn-lg" disabled>
            <Subtitles size={17} /> 无可用字幕，无法翻译
          </button>
        );
      }
      if (!system?.llm_configured) {
        return (
          <Link to="/settings?section=llm" className="btn btn-primary btn-lg">
            <Sparkles size={17} /> 配置翻译模型后开始译制
          </Link>
        );
      }
      return (
        <button className="btn btn-primary btn-lg" onClick={() => runAction("translate", "已开始翻译并审校，请稍候")} disabled={!!busy}>
          {busy === "translate" ? <Spinner size={16} /> : <Languages size={17} />} 翻译并审校
        </button>
      );
    }
    if (v.phase === "translated") {
      if (!system?.llm_configured) {
        return (
          <Link to="/settings?section=llm" className="btn btn-primary btn-lg">
            <ShieldCheck size={17} /> 配置模型后开始审校
          </Link>
        );
      }
      return (
        <button className="btn btn-primary btn-lg" onClick={() => runAction("review", "已开始审校")} disabled={!!busy}>
          {busy === "review" ? <Spinner size={16} /> : <ShieldCheck size={17} />} 开始审校
        </button>
      );
    }
    if (v.phase === "reviewed") {
      return (
        <button className="btn btn-primary btn-lg" onClick={() => runAction("burn", "已开始重编码并烧录字幕")} disabled={!!busy}>
          {busy === "burn" ? <Spinner size={16} /> : <Sparkles size={17} />} 生成内嵌视频
        </button>
      );
    }
    if (v.phase === "ready") {
      return (
        <>
          <a className="btn btn-primary btn-lg" href={`/api/videos/${v.video_id}/export?include_embedded=true`}>
            <FileArchive size={17} /> 下载成片包
          </a>
          <button className="btn btn-secondary btn-lg" onClick={() => changeTab("preview")}>
            <Play size={16} /> 播放成片
          </button>
        </>
      );
    }
    return null;
  };

  return (
    <div className="page-enter">
      <div className="detail-topbar">
        <ReturnButton fallback />
        <div className="detail-topbar-right">
          {v.is_demo ? (
            <span className="demo-origin-note"><Sparkles size={14} /> 演示样片 · 由 TubeLens 本地合成</span>
          ) : (
            <a href={v.url} target="_blank" rel="noreferrer" className="text-btn">
              <ArrowUpRight size={14} /> 在 YouTube 打开
            </a>
          )}
        </div>
      </div>

      <section className="detail-hero card">
        <div className="detail-cover">
          <Thumb
            src={v.thumbnail}
            alt={v.title}
            duration={formatDuration(v.duration)}
            badge={v.is_demo ? <span className="thumb-topic">演示样片</span> : undefined}
          />
        </div>
        <div className="detail-info">
          <div className="detail-metadata">
            {active ? `${JOB_LABELS[active.type]}中` : PHASE_LABELS[v.phase] || v.phase}
            {v.has_source_subtitle ? ` · ${languageLabel(v.source_lang)} · ${sourceKindLabel(v.source_subtitle_kind)}` : v.has_source && " · 无可用字幕"}
          </div>
          <h1 className="detail-title">{v.title_zh || v.title}</h1>
          {v.title_zh && v.title_zh !== v.title && <div className="detail-title-orig">{v.title}</div>}
          {!v.is_demo && (
            <div className="detail-link">
              <Link2 size={13} />
              <a href={`https://www.youtube.com/watch?v=${v.video_id}`} target="_blank" rel="noreferrer" className="mono">
                https://www.youtube.com/watch?v={v.video_id}
              </a>
            </div>
          )}
          <div className="detail-meta">
            <span className="detail-channel">{v.channel || "未知频道"}</span>
            <span className="dot-sep">·</span>
            <span><Eye size={14} /> {formatViews(v.view_count)} 次播放</span>
            <span className="dot-sep">·</span>
            <span>{formatDuration(v.duration)}</span>
            {v.upload_date && (<><span className="dot-sep">·</span><span>{formatDate(v.upload_date)} 发布</span></>)}
            {v.topic_name && (<><span className="dot-sep">·</span><span>主题：{v.topic_name}</span></>)}
          </div>
          {v.description && (
            <div className="detail-desc">
              <p className={descOpen ? "" : "clamp-2"}>{v.description}</p>
              {v.description.length > 110 && (
                <button className="text-btn" onClick={() => setDescOpen((o) => !o)}>
                  {descOpen ? <>收起简介 <ChevronUp size={14} /></> : <>展开完整简介 <ChevronDown size={14} /></>}
                </button>
              )}
            </div>
          )}
          <div className="detail-actions">
            <div className="detail-actions-main">
              {renderPrimary()}
              {v.has_source && (
                <a className="btn btn-secondary" href={`/api/videos/${v.video_id}/export?include_embedded=false`}>
                  <FileArchive size={16} /> 素材包
                </a>
              )}
              {v.has_embedded && (
                <a className="btn btn-secondary" href={`/api/videos/${v.video_id}/export?include_embedded=true`}>
                  <FileArchive size={16} /> 成片包
                </a>
              )}
              <button className="icon-btn icon-btn-danger" onClick={() => setDeleteOpen(true)} title="从视频库删除" aria-label="从视频库删除">
                <Trash2 size={17} />
              </button>
            </div>
            <div className="detail-actions-rerun">
              <Recovery videoId={v.video_id} onChange={async () => { await Promise.all([load(true), refreshStats()]); }} />
              {!active && v.has_source && v.has_source_subtitle && system?.extract?.fusion && (
                <button className="text-btn" onClick={() => setConfirm({
                  action: "fusion", title: "改用画面和语音重新识别？",
                  desc: "将重新识别整片。成功后原字幕可从历史恢复，旧翻译、审校和成片会失效。请同时启用 OCR 和语音识别。使用云端语音时会上传音轨。",
                  label: "融合识别",
                })}><ScanText size={14} /> 重新融合识别</button>
              )}
              {!active && v.has_translation && v.has_source_subtitle && system?.llm_configured && (
                <button
                  className="text-btn"
                  onClick={() =>
                    setConfirm({
                      action: "translate",
                      title: "重新翻译整条视频？",
                      desc: "将重新通读全片并生成新的简体中文译文。现有的审校报告与内嵌成片会在新译文完成后失效，需要重新审校与生成。",
                      label: "重新翻译",
                    })
                  }
                >
                  <Languages size={14} /> 重新翻译
                </button>
              )}
              {!active && v.has_review && system?.llm_configured && (
                <button
                  className="text-btn"
                  onClick={() =>
                    setConfirm({
                      action: "review",
                      title: "重新审校字幕？",
                      desc: "将基于全片内容重新逐条审校当前译文，并覆盖现有审校报告。已生成的内嵌成片将标为过期，需要重新生成。",
                      label: "重新审校",
                    })
                  }
                >
                  <ShieldCheck size={14} /> 重新审校
                </button>
              )}
              {!active && v.has_embedded && (
                <button
                  className="text-btn"
                  onClick={() =>
                    setConfirm({
                      action: "burn",
                      title: "重新生成内嵌视频？",
                      desc: "将按当前设置重新编码并烧录字幕，覆盖现有成片。",
                      label: "重新生成内嵌",
                    })
                  }
                >
                  <Sparkles size={14} /> 重新生成内嵌
                </button>
              )}
              {!active && v.has_translation && !v.has_review && !v.has_embedded && v.phase !== "failed" && (
                <button
                  className="text-btn"
                  onClick={() =>
                    setConfirm({
                      action: "burn",
                      title: "跳过审校直接生成内嵌视频？",
                      desc: "当前译文还没有经过审校。建议先完成审校再内嵌；如只需快速预览，也可以直接生成。",
                      label: "直接生成内嵌",
                    })
                  }
                >
                  <Sparkles size={14} /> 跳过审校直接内嵌
                </button>
              )}
            </div>
          </div>
        </div>
      </section>

      {(v.manifest?.review_stale || v.manifest?.embedded_stale) && (
        <div className="notice notice-info" role="status">
          <AlertCircle size={15} />
          <span>字幕已变更。
            {v.manifest?.review_stale && "旧报告已过期，素材包不再包含它。请重新审校。"}
            {v.manifest?.embedded_stale && "旧成片已过期，请重新生成后再导出。"}
          </span>
        </div>
      )}
      <section className="detail-pipeline card">
        <div className="detail-pipeline-head">
          <div className="card-title">译制流水线</div>
          {v.review_summary && (
            <button className="pipeline-score-link" onClick={() => changeTab("review")}>
              <ShieldCheck size={14} /> 审校 {v.review_summary.overall_score} 分 · {v.review_summary.passed ? "已通过" : "建议复核"}
            </button>
          )}
        </div>
        <PipelineStepper video={v} />
        {active && (
          <div className="job-progress detail-job-progress">
            <div className="job-progress-top">
              <span className="job-progress-stage"><Spinner size={14} /> {active.stage || JOB_LABELS[active.type]} · {Math.round(active.progress)}%</span>
              <span className="job-progress-msg">{active.message}</span>
            </div>
            <ProgressBar value={active.progress} tone={active.type === "download" ? "accent" : active.type === "burn" ? "jade" : "info"} animated />
          </div>
        )}
        {showError && (
          <div className={`callout ${v.phase === "attention" ? "callout-warn" : "callout-danger"}`} style={{ marginTop: 14 }}>
            <AlertCircle size={16} />
            <div className="callout-body">
              <div className="callout-text">{errorMsg}</div>
              {v.phase === "attention" && <div className="callout-sub">之前已生成的成果仍然保留；重新执行对应步骤即可刷新。</div>}
            </div>
          </div>
        )}
        {!active && !showError && v.phase === "downloaded" && (
          <div className="callout callout-info" style={{ marginTop: 14 }}>
            <Info size={16} />
            <div className="callout-text">
              {!v.has_source_subtitle
                ? canExtract
                  ? "该视频没有上传者字幕或 YouTube 自动字幕。点击「识别字幕」将按设置顺序尝试：提取内嵌软字幕 → OCR 识别画面自带的硬字幕 → 语音识别（ASR）；识别完成后自动进入翻译。"
                  : "该视频没有可用字幕。请在「设置 → 字幕识别」开启画面字幕 OCR 或语音识别，然后点击「识别字幕」；配置 Cookies 后重新下载也可能获取上传者字幕或自动字幕。"
                : chainNote || "素材已下载完成，等待开始翻译。"}
            </div>
          </div>
        )}
        {extraction && (
          <div className="extract-info">
            <ScanText size={15} />
            <div className="extract-info-body">
              <div className="extract-info-title">
                识别字幕来源：<strong>{sourceKindLabel(extraction.method)}</strong>
                {extraction.language && <span className="meta-text">{languageLabel(extraction.language)}</span>}
                {typeof extraction.cues === "number" && <span className="meta-text">{extraction.cues} 条</span>}
                {extraction.provider && <span className="meta-text">{extraction.provider}{extraction.model ? ` · ${extraction.model}` : ""}</span>}
                {extraction.band && (
                  <span className="meta-text">字幕带 {Math.round(extraction.band.top * 100)}%–{Math.round(extraction.band.bottom * 100)}%</span>
                )}
              </div>
              {extraction.attempts && extraction.attempts.length > 1 && (
                <div className="extract-info-attempts">
                  {extraction.attempts.map((a, i) => (
                    <span key={i} className={a.ok ? "ok" : "fail"}>
                      {a.ok ? <CheckCircle2 size={12} /> : <X size={12} />}
                      {sourceKindLabel(a.method)}
                      {a.ok ? (typeof a.cues === "number" ? ` ${a.cues} 条` : "") : `：${a.error || "未识别到字幕"}`}
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
        {v.has_source_subtitle && ["ocr", "asr", "embedded", "fusion"].includes(v.source_subtitle_kind || "") && !extraction && (
          <div className="extract-info">
            <ScanText size={15} />
            <div className="extract-info-body">
              <div className="extract-info-title">源字幕来自 <strong>{sourceKindLabel(v.source_subtitle_kind)}</strong>，中文译文将按设置排布并保持苹方字体。</div>
            </div>
          </div>
        )}
        {downloadWarning && (
          <div className="callout callout-warn" style={{ marginTop: 10 }}>
            <Subtitles size={16} />
            <div className="callout-text">{downloadWarning}</div>
          </div>
        )}
      </section>

      <div className="detail-tabs" role="tablist">
        <button role="tab" aria-selected={tab === "subtitles"} className={`detail-tab ${tab === "subtitles" ? "active" : ""}`} onClick={() => changeTab("subtitles")}>
          <Subtitles size={16} /> 字幕对照
          {subtitles?.cues.length ? <span>{subtitles.cues.length}</span> : null}
        </button>
        <button role="tab" aria-selected={tab === "review"} className={`detail-tab ${tab === "review" ? "active" : ""}`} onClick={() => changeTab("review")}>
          <ShieldCheck size={16} /> 审校报告
          {v.review_summary ? (
            <span className={v.review_summary.passed ? "tab-score-pass" : "tab-score-warn"}>{v.review_summary.overall_score}</span>
          ) : null}
        </button>
        <button role="tab" aria-selected={tab === "preview"} className={`detail-tab ${tab === "preview" ? "active" : ""}`} onClick={() => changeTab("preview")}>
          <Film size={16} /> 成片预览
          {v.has_embedded && <i className="tab-live tab-live-jade" />}
        </button>
        <button role="tab" aria-selected={tab === "files"} className={`detail-tab ${tab === "files" ? "active" : ""}`} onClick={() => changeTab("files")}>
          <FolderOpen size={16} /> 素材文件
          {v.files?.length ? <span>{v.files.length}</span> : null}
        </button>
      </div>

      {tab === "subtitles" && (
        <SubtitlesPanel key={v.video_id}
          video={v}
          subtitles={subtitles}
          onChanged={() => { load(true); refreshStats(); }}
          active={!!active}
          busy={busy}
          systemReady={!!system?.llm_configured}
          canExtract={canExtract}
          onExtract={() => runAction("extract", "已开始识别字幕（画面字幕 OCR / 语音识别），完成后自动翻译")}
          onTranslate={() => runAction("translate", "已开始翻译并审校，请稍候")}
        />
      )}
      {tab === "review" && (
        <ReviewPanel
          video={v}
          active={!!active}
          busy={busy}
          systemReady={!!system?.llm_configured}
          canExtract={canExtract}
          onExtract={() => runAction("extract", "已开始识别字幕（画面字幕 OCR / 语音识别），完成后自动翻译")}
          onReview={() => runAction("review", "已开始审校")}
          onTranslate={() => runAction("translate", "已开始翻译并审校，请稍候")}
          onGoSubtitles={() => changeTab("subtitles")}
        />
      )}
      {tab === "preview" && (
        <PreviewPanel
          video={v}
          embeddedFile={embeddedFile}
          active={!!active}
          busy={busy}
          onBurn={() => runAction("burn", "已开始重编码并烧录字幕")}
          onReburn={() =>
            setConfirm({
              action: "burn",
              title: "重新生成内嵌视频？",
              desc: "将按当前设置重新编码并烧录字幕，覆盖现有成片。",
              label: "重新生成内嵌",
            })
          }
        />
      )}
      {tab === "files" && <FilesPanel video={v} />}

      <Modal
        open={!!confirm}
        onClose={() => setConfirm(null)}
        title={confirm?.title || ""}
        size="sm"
        footer={
          <>
            <button className="btn btn-secondary" onClick={() => setConfirm(null)} disabled={!!busy}>取消</button>
            <button
              className="btn btn-primary"
              onClick={() => confirm && runAction(confirm.action, `已开始${confirm.label}任务`)}
              disabled={!!busy}
            >
              {busy ? <Spinner size={15} /> : <RefreshCw size={15} />} {confirm?.label}
            </button>
          </>
        }
      >
        <p className="modal-text">{confirm?.desc}</p>
      </Modal>

      <Modal
        open={deleteOpen}
        onClose={() => setDeleteOpen(false)}
        title="将这条视频移入回收站？"
        size="sm"
        footer={
          <>
            <button className="btn btn-secondary" onClick={() => setDeleteOpen(false)} disabled={deleting}>取消</button>
            <button className="btn btn-danger" onClick={handleDelete} disabled={deleting}>
              {deleting ? <Spinner size={15} /> : <Trash2 size={15} />} 移入回收站
            </button>
          </>
        }
      >
        <p className="modal-text">
          原视频、字幕历史、审校报告、内嵌成片和导出包会一起移入回收站。可在视频库恢复。
        </p>
        <div className="modal-video-line">
          <Film size={15} /> {v.title}
        </div>
      </Modal>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Subtitles panel
// ---------------------------------------------------------------------------

function SubtitlesPanel({
  video,
  subtitles,
  onChanged,
  active,
  busy,
  systemReady,
  canExtract,
  onExtract,
  onTranslate,
}: {
  video: Video;
  subtitles: SubtitleView | null;
  onChanged: () => void;
  active: boolean;
  busy: string | null;
  systemReady: boolean;
  canExtract: boolean;
  onExtract: () => void;
  onTranslate: () => void;
}) {
  const [query, setQuery] = useState("");
  const [clip, setClip] = useState<CueView | null>(null);
  const [manual, setManual] = useState<Check | null>(null);
  const check: Check | null = manual ?? video.manifest?.audio_check ?? null;
  const [checking, setChecking] = useState(false);
  const [riskOnly, setRiskOnly] = useState(false);
  const toast = useToast();
  useEffect(() => { setManual(null); setRiskOnly(false); }, [subtitles?.source.file, video.active_job?.id]);
  const findings = useMemo(() => {
    const groups = new Map<number, Check["findings"]>();
    for (const f of check?.findings ?? []) {
      const group = groups.get(f.id) ?? [];
      group.push(f);
      groups.set(f.id, group);
    }
    return groups;
  }, [check]);
  const atRisk = useCallback((cue: CueView) => cue.graphic || findings.has(cue.id)
    || cue.issues.some(issue => issue.status === "open"), [findings]);
  const runCheck = async () => {
    setChecking(true);
    try {
      const result = await post<Check>(`/api/videos/${video.video_id}/audio-check`);
      setManual(result);
      setOnlyIssues(false);
      setRiskOnly(result.findings.length > 0);
    } catch (e: any) {
      toast.push(e.message, "error");
    } finally {
      setChecking(false);
    }
  };
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [edits, setEdits] = useState<Record<number, string>>({});
  const [visible, setVisible] = useState(60);
  useEffect(() => setEdits({}), [subtitles]);
  const cues = subtitles?.cues || [];
  const issueCueCount = cues.filter((c) => c.issues.length > 0).length;
  const openCueCount = cues.filter((c) => c.issues.some((i) => i.status === "open")).length;

  useEffect(() => {
    setVisible(60);
  }, [query, onlyIssues, riskOnly, video.video_id]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return cues.filter((c) => {
      if (riskOnly && !atRisk(c)) return false;
      if (onlyIssues && c.issues.length === 0) return false;
      if (q && !(`${c.source} ${edits[c.id] ?? c.translation}`.toLowerCase().includes(q))) return false;
      return true;
    });
  }, [cues, edits, query, onlyIssues, riskOnly, atRisk]);

  if (!video.has_source_subtitle && !video.has_translation) {
    return (
      <EmptyState
        icon={<Subtitles size={28} />}
        title="没有可用的源字幕"
        actions={
          canExtract ? (
            <button className="btn btn-primary" onClick={onExtract} disabled={active || !!busy}>
              {busy === "extract" || active ? <Spinner size={16} /> : <ScanText size={16} />} 识别字幕（OCR / ASR）
            </button>
          ) : (
            <Link to="/settings?section=extract" className="btn btn-primary">去开启字幕识别</Link>
          )
        }
      />
    );
  }

  return (
    <div className="subs-panel">
      {!video.has_translation && (
        <div className="translate-cta card">
          <div className="translate-cta-icon"><Languages size={24} /></div>
          <div className="translate-cta-text">
            <h3>还没有简体中文译文</h3>
            <p>
              将先通读全片字幕生成内容提要、语气与术语表，再逐条翻译为自然、地道的简体中文，并在翻译后基于全片内容自动审校时间轴、准确性、易读性与中文表达。
            </p>
            <div className="translate-cta-meta">
              <span className="meta-text">源字幕 {cues.length} 条</span>
              <span className="meta-text">{languageLabel(subtitles?.source.language)} · {sourceKindLabel(subtitles?.source.kind)}</span>
              <Chip tone={systemReady ? "jade" : "gold"}>{systemReady ? "翻译模型已就绪" : "翻译模型待配置"}</Chip>
            </div>
          </div>
          <div className="translate-cta-action">
            {systemReady ? (
              <button className="btn btn-primary btn-lg" onClick={onTranslate} disabled={active || !!busy}>
                {busy === "translate" || active ? <Spinner size={16} /> : <Sparkles size={16} />} 翻译并审校
              </button>
            ) : (
              <Link to="/settings?section=llm" className="btn btn-primary btn-lg">配置翻译模型</Link>
            )}
          </div>
        </div>
      )}

      {video.has_translation && (
        <div className="subs-toolbar card">
          <div className="subs-toolbar-left">
            <div className="search-box search-box-lg">
              <Search size={15} />
              <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="搜索原文或译文…" aria-label="搜索字幕" />
              {query && <button className="search-clear" onClick={() => setQuery("")} aria-label="清空"><X size={13} /></button>}
            </div>
            <button className={`toggle-pill ${onlyIssues ? "on" : ""}`} onClick={() => { setRiskOnly(false); setOnlyIssues((v) => !v); }}>
              <ShieldCheck size={14} /> 审校标记
              <span>{issueCueCount}</span>
            </button>
            {openCueCount > 0 && <Chip tone="gold">{openCueCount} 条有待留意提示</Chip>}
          </div>
          <div className="subs-toolbar-right">
            <a className="btn btn-secondary btn-sm" href={`/media/${video.video_id}/translation/zh-Hans.srt`} download={`${video.video_id}.zh-Hans.srt`}>
              <Download size={14} /> SRT
            </a>
            <a className="btn btn-secondary btn-sm" href={`/media/${video.video_id}/translation/zh-Hans.ass`} download={`${video.video_id}.zh-Hans.ass`}>
              <Download size={14} /> ASS
            </a>
          </div>
        </div>
      )}

      {video.has_source_subtitle && video.has_source && (
        <div className="check-tools">
          <button className="btn btn-secondary btn-sm" onClick={runCheck} disabled={checking || active || !!busy}>
            {checking ? <Spinner size={14} /> : <ScanText size={14} />} {checking ? "正在听写…" : "本地音轨抽检"}
          </button>
          <button className={`toggle-pill ${riskOnly ? "on" : ""}`} aria-pressed={riskOnly}
            onClick={() => { setRiskOnly(!riskOnly); setOnlyIssues(false); }}>
            仅看待复核 <span>{cues.filter(atRisk).length}</span>
          </button>
          <span className="meta-text">{check
            ? `抽检 ${check.windows} 段 · ${check.language} · 听写 ${check.lines} 句 · ${check.findings.length} 处疑点`
            : "最多抽取前中后各 16 秒，首次使用需下载语音模型"}</span>
        </div>
      )}
      {clip && <CueTools video={video} cue={clip} findings={findings.get(clip.id) ?? []} close={() => setClip(null)} />}
      {cues.length === 0 ? (
        <EmptyState icon={<Subtitles size={28} />} title="字幕文件为空" description="源字幕可能下载不完整，请重新下载视频后再试。" />
      ) : (
        <div className="cue-table card">
          <div className="cue-head">
            <div>时间轴</div>
            <div>原文 · {languageLabel(subtitles?.source.language)}</div>
            <div>简体中文 · {video.has_translation ? "zh-Hans.srt" : "待翻译"}</div>
          </div>
          {filtered.length === 0 ? (
            <div className="cue-empty">
              <Info size={18} />
              <span>没有符合条件的字幕条目。{onlyIssues ? "可以关闭「审校标记」查看全部。" : ""}</span>
            </div>
          ) : (
            <>
              {filtered.slice(0, visible).map((c) => (
                <CueRow
                  key={c.id}
                  cue={c}
                  finding={findings.get(c.id)?.[0]?.reason}
                  replay={() => setClip({ ...c, translation: edits[c.id] ?? c.translation })}
                  hasTranslation={video.has_translation}
                  videoId={video.video_id}
                  override={edits[c.id]}
                  onSaved={(id, text) => { setEdits((prev) => ({ ...prev, [id]: text })); onChanged(); }}
                />
              ))}
              {filtered.length > visible && (
                <div className="cue-more">
                  <button className="btn btn-secondary" onClick={() => setVisible((n) => n + 80)}>
                    显示更多（剩余 {filtered.length - visible} 条）
                  </button>
                  <span className="muted small">当前显示 {Math.min(visible, filtered.length)} / {filtered.length} 条</span>
                </div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}

function CueRow({
  cue, replay, finding,
  hasTranslation,
  videoId,
  override,
  onSaved,
}: {
  cue: CueView;
  replay: () => void;
  finding?: string;
  hasTranslation: boolean;
  videoId: string;
  override?: string;
  onSaved?: (id: number, text: string) => void;
}) {
  const toast = useToast();
  const current = override ?? cue.translation ?? "";
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(current);
  const [saving, setSaving] = useState(false);
  const hasOpen = cue.issues.some((i) => i.status === "open");
  const hasIssues = cue.issues.length > 0;

  const save = async () => {
    setEditing(false);
    const next = draft.trim();
    if (next === current.trim()) return;
    setSaving(true);
    try {
      const res = await put<{ text: string }>(`/api/videos/${videoId}/subtitles`, { index: cue.id, text: next });
      onSaved?.(cue.id, res.text);
      toast.push("译文已保存，重新生成内嵌成片后生效", "success");
    } catch (err: any) {
      toast.push(err.message || "保存失败", "error");
      setDraft(current);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className={`cue-row ${hasIssues ? (hasOpen ? "cue-open" : "cue-fixed") : ""}`}>
      <div className="cue-time">
        <button className="text-btn" onClick={replay} aria-label={`复核第 ${cue.id} 条`}><Play size={12} /> #{cue.id}</button>
        <span className="mono cue-time-start">{cue.start.replace(",", ".")}</span>
        <span className="mono cue-time-end">{cue.end.replace(",", ".")}</span>
      </div>
      <div className="cue-source">{cue.graphic && <div className="txt-gold small">画面与语音不同</div>}
        {finding && <div className="txt-gold small">{finding}</div>}{cue.source || <span className="muted">（无原文）</span>}</div>
      <div className="cue-zh">
        {hasTranslation ? (
          <div className="cue-zh-text" onClick={() => {
            if (editing || saving) return;
            setDraft(current);
            setEditing(true);
          }} title="点击修改译文">
            {editing ? (
              <input
                className="input cue-edit-input"
                autoFocus
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                onBlur={save}
                onKeyDown={(e) => {
                  if (e.nativeEvent.isComposing) return;
                  if (e.key === "Enter") {
                    e.preventDefault();
                    e.currentTarget.blur();
                  } else if (e.key === "Escape") {
                    setDraft(current);
                    setEditing(false);
                  }
                }}
              />
            ) : (
              current || <span className="muted">（空）</span>
            )}
            {saving && <Spinner size={12} />}
          </div>
        ) : (
          <div className="muted cue-placeholder">确认翻译后，这里会显示简体中文译文</div>
        )}
        {cue.issues.map((it) => (
          <div key={it.id} className={`cue-issue cue-issue-${it.status}`}>
            <div className="cue-issue-head">
              <Chip tone={it.category === "accuracy" ? "accent" : it.category === "terminology" ? "danger" : it.category === "timeline" ? "info" : it.category === "readability" ? "gold" : "jade"}>
                {CATEGORY_LABELS[it.category] || it.category}
              </Chip>
              <Chip tone={it.severity === "minor" ? "neutral" : it.severity === "major" ? "gold" : "danger"}>
                {SEVERITY_LABELS[it.severity] || it.severity}
              </Chip>
              <span className={`cue-issue-status ${it.status}`}>
                {it.status === "fixed" ? <><CheckCircle2 size={12} /> 已修正</> : <><AlertCircle size={12} /> 待留意</>}
              </span>
              <span className="cue-issue-problem">{it.problem}</span>
            </div>
            {it.status === "fixed" && it.before && it.after && it.before !== it.after && (
              <div className="cue-issue-fix">
                <span>初稿</span> {it.before.replace(/\n/g, " / ")}
                <span className="fix-arrow">→</span>
                <span>修订</span> {it.after.replace(/\n/g, " / ")}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Review panel
// ---------------------------------------------------------------------------

function ReviewPanel({
  video,
  active,
  busy,
  systemReady,
  onReview,
  onTranslate,
  onGoSubtitles,
  canExtract,
  onExtract,
}: {
  video: Video;
  active: boolean;
  busy: string | null;
  systemReady: boolean;
  onReview: () => void;
  onTranslate: () => void;
  onGoSubtitles: () => void;
  canExtract: boolean;
  onExtract: () => void;
}) {
  if (video.review) {
    return <ReviewReport review={video.review} />;
  }
  if (!video.has_source_subtitle && !video.has_translation) {
    return (
      <EmptyState
        icon={<Subtitles size={28} />}
        title="没有可用的源字幕"
        actions={
          canExtract ? (
            <button className="btn btn-primary" onClick={onExtract} disabled={active || !!busy}>
              {busy === "extract" || active ? <Spinner size={16} /> : <ScanText size={16} />} 识别字幕（OCR / ASR）
            </button>
          ) : (
            <Link to="/settings?section=extract" className="btn btn-primary">去开启字幕识别</Link>
          )
        }
      />
    );
  }
  if (!video.has_translation) {
    return (
      <EmptyState
        icon={<ShieldCheck size={28} />}
        title="先完成翻译，再审校"

        actions={
          <>
            {systemReady ? (
              <button className="btn btn-primary" onClick={onTranslate} disabled={active || !!busy}>
                {busy === "translate" ? <Spinner size={15} /> : <Languages size={15} />} 翻译并审校
              </button>
            ) : (
              <Link to="/settings?section=llm" className="btn btn-primary">配置翻译模型</Link>
            )}
            {video.has_source_subtitle && (
              <button className="btn btn-secondary" onClick={onGoSubtitles}>查看源字幕</button>
            )}
          </>
        }
      />
    );
  }
  return (
    <EmptyState
      icon={<ShieldCheck size={28} />}
      title="译文已生成，还没有审校报告"

      actions={
        <>
          {systemReady ? (
            <button className="btn btn-primary btn-lg" onClick={onReview} disabled={active || !!busy}>
              {busy === "review" || active ? <Spinner size={16} /> : <ShieldCheck size={16} />} 开始审校
            </button>
          ) : (
            <Link to="/settings?section=llm" className="btn btn-primary btn-lg">配置翻译模型</Link>
          )}
          <button className="btn btn-secondary btn-lg" onClick={onGoSubtitles}>查看字幕对照</button>
        </>
      }
    />
  );
}

// ---------------------------------------------------------------------------
// Preview panel
// ---------------------------------------------------------------------------

function PreviewPanel({
  video,
  embeddedFile,
  active,
  busy,
  onBurn,
  onReburn,
}: {
  video: Video;
  embeddedFile: VideoFile | null;
  active: boolean;
  busy: string | null;
  onBurn: () => void;
  onReburn: () => void;
}) {
  const checks = video.manifest?.burn_checks;
  const burning = active && video.active_job?.type === "burn";

  if (!video.has_embedded) {
    const canBurn = video.has_translation;
    return (
      <EmptyState
        icon={<Film size={28} />}
        title={burning ? "正在生成内嵌成片…" : "还没有内嵌字幕的成片"}
        actions={
          burning ? (
            <span className="btn btn-secondary btn-lg" aria-disabled="true"><Spinner size={16} /> 烧录中 · {Math.round(video.active_job?.progress || 0)}%</span>
          ) : canBurn ? (
            <button className="btn btn-primary btn-lg" onClick={onBurn} disabled={active || !!busy}>
              {busy === "burn" ? <Spinner size={16} /> : <Sparkles size={16} />} 生成内嵌视频
            </button>
          ) : !video.has_translation ? (
            <span className="muted">请先完成翻译与审校，再生成内嵌成片。</span>
          ) : null
        }
      />
    );
  }

  return (
    <div className="preview-panel">
      <section className="card player-card">
        <div className="player-head">
          <div>
            <div className="card-title"><Film size={17} /> 内嵌中文字幕成片</div>
            <div className="player-sub">字幕已烧录进画面，可直接播放、分享或下载</div>
          </div>
          <div className="player-actions">
            <a className="btn btn-primary btn-sm" href={`/api/videos/${video.video_id}/export?include_embedded=true`}>
              <FileArchive size={14} /> 下载成片包
            </a>
            <a className="btn btn-secondary btn-sm" href={video.embedded_url || "#"} download>
              <Download size={14} /> 仅下载 MP4
            </a>
            <button className="btn btn-secondary btn-sm" onClick={onReburn} disabled={active || !!busy}>
              {busy === "burn" ? <Spinner size={14} /> : <RefreshCw size={14} />} 重新生成
            </button>
          </div>
        </div>
        <div className="player-frame">
          <video controls playsInline preload="metadata" poster={video.thumbnail || undefined} src={video.embedded_url || undefined} />
        </div>
        <div className="player-meta">
          {checks?.output_width && checks?.output_height && <span className="meta-text">{checks.output_width} × {checks.output_height}</span>}
          {checks?.video_codec && <span className="meta-text">视频 {String(checks.video_codec).toUpperCase()}</span>}
          {checks?.audio_codec && <span className="meta-text">音频 {String(checks.audio_codec).toUpperCase()}</span>}
          <span className="meta-text">{formatDuration(video.duration)}</span>
          {embeddedFile && <span className="meta-text">{embeddedFile.size_label}</span>}
          {checks?.duration_match && <Chip tone="jade"><CheckCircle2 size={12} /> 时长校验通过</Chip>}
          <Chip tone="jade"><CheckCircle2 size={12} /> 字幕已烧录</Chip>
        </div>
      </section>

      {video.stream_url && (
        <section className="card player-card player-card-soft">
          <div className="player-head">
            <div>
              <div className="card-title"><Subtitles size={17} /> 原片 + 中文字幕轨预览</div>
              <div className="player-sub">保留最高画质原片，通过播放器字幕轨加载 zh-Hans.vtt（可在播放器右下角开关字幕）</div>
            </div>
          </div>
          <div className="player-frame player-frame-soft">
            <video controls playsInline preload="metadata" poster={video.thumbnail || undefined} src={video.stream_url} crossOrigin="anonymous">
              {video.vtt_url && (
                <track
                  key={`${video.vtt_url}-${video.updated_at}`}
                  kind="subtitles"
                  label="简体中文"
                  srcLang="zh-Hans"
                  src={video.vtt_url}
                  default
                />
              )}
            </video>
          </div>
        </section>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Files panel
// ---------------------------------------------------------------------------

function FilesPanel({ video }: { video: Video }) {
  const files = video.files || [];
  const groups: string[] = [];
  const map = new Map<string, VideoFile[]>();
  for (const f of files) {
    if (!map.has(f.group)) {
      map.set(f.group, []);
      groups.push(f.group);
    }
    map.get(f.group)!.push(f);
  }
  return (
    <div className="files-panel">
      <div className="files-top card">
        <div>
          <div className="card-title"><FolderOpen size={17} /> 本地素材与译审文件</div>
          <div className="player-sub">所有文件均保存在本机视频库目录，可单独下载，也可打包成素材包或成片包。</div>
        </div>
        <div className="files-top-actions">
          {video.has_source && (
            <a className="btn btn-secondary btn-sm" href={`/api/videos/${video.video_id}/export?include_embedded=false`}>
              <FileArchive size={14} /> 下载素材包
            </a>
          )}
          {video.has_embedded && (
            <a className="btn btn-primary btn-sm" href={`/api/videos/${video.video_id}/export?include_embedded=true`}>
              <FileArchive size={14} /> 下载成片包
            </a>
          )}
        </div>
      </div>
      {files.length === 0 ? (
        <EmptyState icon={<FolderOpen size={28} />} title="还没有本地文件" />
      ) : (
        <div className="file-groups">
          {groups.map((g) => (
            <section className="card file-group" key={g}>
              <div className="file-group-title">{g} <span>{map.get(g)!.length}</span></div>
              <div className="file-list">
                {map.get(g)!.map((f) => {
                  const Icon = FILE_ICONS[f.kind] || FileText;
                  return (
                    <div className="file-row" key={f.rel}>
                      <div className={`file-icon file-icon-${f.kind}`}><Icon size={18} /></div>
                      <div className="file-info">
                        <div className="file-label">{f.label}</div>
                        <div className="file-name mono">{f.name}</div>
                      </div>
                      <div className="file-size">{f.size_label}</div>
                      <a className="btn btn-ghost btn-sm" href={f.url} download={f.name} title={`下载 ${f.name}`}>
                        <Download size={15} /> 下载
                      </a>
                    </div>
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
