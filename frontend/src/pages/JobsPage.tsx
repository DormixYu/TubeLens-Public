import { useCallback, useEffect, useMemo, useState } from "react";
import { useLocation } from "react-router-dom";
import { Link } from "../navigation";
import {
  Activity,
  AlertCircle,
  ArrowUpRight,
  CheckCircle2,
  Clock3,
  Download,
  Film,
  Languages,
  ListChecks,
  Pause,
  Play,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { get, post } from "../api";
import { useToast } from "../state";
import { Chip, EmptyState, PageHeader, ProgressBar, Spinner } from "../components/ui";
import type { Job } from "../types";
import { JOB_LABELS, formatDateTime, relativeTime } from "../utils";

const TYPE_ICONS: Record<string, any> = {
  download: Download,
  translate: Languages,
  review: ShieldCheck,
  burn: Film,
};

function statusChip(job: Job) {
  if (job.status === "running") return <Chip tone="info"><Spinner size={12} /> 进行中</Chip>;
  if (job.status === "queued") return <Chip tone="gold"><Clock3 size={12} /> 排队中</Chip>;
  if (job.status === "paused") return <Chip tone="neutral"><Pause size={12} /> 已暂停</Chip>;
  if (job.status === "done") return <Chip tone="jade"><CheckCircle2 size={12} /> 已完成</Chip>;
  return <Chip tone="danger"><AlertCircle size={12} /> 失败</Chip>;
}

function JobTarget({ job, action = false, className }: { job: Job; action?: boolean; className: string }) {
  const book = job.type === "kb_build";
  const name = book ? job.kb_name : job.video_title;
  if (!name) return action ? null : <span className="muted">{book ? "知识库已移除" : "视频已移除"}</span>;
  const tab = job.type === "review" ? "?tab=review" : job.type === "burn" ? "?tab=preview" : "";
  const path = book ? `/knowledge?kb=${job.detail.kb_id}` : `/videos/${job.video_id}${tab}`;
  return <Link to={path} className={className}>{action ? <>查看{book ? "知识库" : "视频"} <ArrowUpRight size={13} /></> : name}</Link>;
}

function jobMessage(job: Job) {
  if (job.status === "paused" && job.type === "burn" && !job.message.includes("磁盘")) return "继续时将从头压制";
  if (job.status !== "failed") return job.message || (job.status === "paused" ? "已暂停" : "完成");
  const error = job.error || "任务失败";
  if (/退出码 228|No space left/i.test(error)) return "压制写入失败，可能是磁盘空间不足。清理后再试。";
  if (/unable to open database file/i.test(error)) return "无法打开数据库，请检查磁盘空间和数据目录的访问权限。";
  if (/截断|不是合法 JSON/.test(error)) return "模型返回的 JSON 不完整或格式错误。可重新发起任务。";
  return error;
}

export function JobsPage() {
  const toast = useToast();
  const { hash } = useLocation();
  const [jobs, setJobs] = useState<Job[]>([]);
  const [activeCount, setActiveCount] = useState(0);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const res = await get<{ items: Job[]; active_count: number }>("/api/jobs?limit=120");
      setJobs(res.items);
      setActiveCount(res.active_count);
    } catch (err: any) {
      toast.push(err.message || "加载任务失败", "error");
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 2000);
    return () => window.clearInterval(timer);
  }, [load]);

  useEffect(() => {
    if (!loading && /^#job-\d+$/.test(hash)) {
      document.getElementById(hash.slice(1))?.scrollIntoView({ block: "center" });
    }
  }, [loading, hash]);

  const [busyId, setBusyId] = useState<number | null>(null);
  const togglePause = async (job: Job) => {
    setBusyId(job.id);
    try {
      if (job.status === "paused") await post(`/api/jobs/${job.id}/resume`);
      else await post(`/api/jobs/${job.id}/pause`);
      await load();
    } catch (err: any) {
      toast.push(err.message || "操作失败", "error");
    } finally {
      setBusyId(null);
    }
  };

  const activeJobs = useMemo(() => jobs.filter((j) => j.status === "running" || j.status === "queued"), [jobs]);
  const historyJobs = useMemo(() => jobs.filter((j) => j.status === "done" || j.status === "failed" || j.status === "paused"), [jobs]);

  return (
    <div className="page-enter">
      <PageHeader
        title="任务中心"
        actions={
          <button className="btn btn-secondary" onClick={load}>
            <RefreshCw size={15} /> 刷新
          </button>
        }
      />

      <section className="active-jobs">
        <div className="section-head-row">
          <h2 className="section-heading"><Activity size={18} /> 运行中 <span className="count-pill">{activeCount}</span></h2>
        </div>
        {activeJobs.length === 0 ? (
          <div className="idle-line">
            <CheckCircle2 size={16} /> 队列空闲
          </div>
        ) : (
          <div className="active-job-grid">
            {activeJobs.map((j) => {
              const Icon = TYPE_ICONS[j.type] || ListChecks;
              return (
                <article className="card active-job-card" key={j.id}>
                  <div className="active-job-head">
                    <div className={`job-type-icon job-type-${j.type}`}><Icon size={18} /></div>
                    <div className="active-job-title">
                      <div className="active-job-kicker">
                        {JOB_LABELS[j.type]}任务
                        {j.topic_name && <span>· {j.topic_name}</span>}
                      </div>
                      <JobTarget job={j} className="active-job-video" />
                    </div>
                    {statusChip(j)}
                    {j.status !== "paused" && (
                      <button
                        className="icon-btn icon-btn-sm"
                        onClick={() => togglePause(j)}
                        disabled={busyId === j.id}
                        title="暂停任务"
                        aria-label="暂停任务"
                      >
                        {busyId === j.id ? <Spinner size={13} /> : <Pause size={14} />}
                      </button>
                    )}
                  </div>
                  <div className="active-job-progress">
                    <div className="job-progress-top">
                      <span className="job-progress-stage">{j.stage || "准备中"} · {Math.round(j.progress)}%</span>
                      <span className="job-progress-msg">{j.message}</span>
                    </div>
                    <ProgressBar value={j.progress} tone={j.type === "download" ? "accent" : j.type === "burn" ? "jade" : "info"} animated />
                  </div>
                  <div className="active-job-foot">
                    <span>开始于 {j.started_at ? relativeTime(j.started_at) : "等待调度"}</span>
                    <JobTarget job={j} action className="text-btn" />
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      <section className="job-history">
        <div className="section-head-row">
          <h2 className="section-heading"><ListChecks size={18} /> 历史记录 <span className="count-pill">{historyJobs.length}</span></h2>
        </div>
        {loading ? (
          <div className="card skeleton-card" style={{ minHeight: 160 }}>
            <div className="skeleton-body">
              <div className="skeleton skeleton-line w-60" />
              <div className="skeleton skeleton-line w-90" />
              <div className="skeleton skeleton-line w-40" />
            </div>
          </div>
        ) : historyJobs.length === 0 ? (
          <EmptyState icon={<ListChecks size={28} />} title="还没有历史任务" />
        ) : (
          <div className="card job-table-wrap">
            <div className="job-table">
              <div className="job-row job-row-head">
                <div>任务</div>
                <div>视频或知识库</div>
                <div>状态</div>
                <div>结果 / 错误</div>
                <div>完成时间</div>
              </div>
              {historyJobs.map((j) => {
                const Icon = TYPE_ICONS[j.type] || ListChecks;
                return (
                  <div className="job-row" aria-current={hash === `#job-${j.id}` ? "location" : undefined} id={`job-${j.id}`} key={j.id}>
                    <div className="job-cell-type">
                      <div className={`job-type-icon job-type-${j.type} job-type-sm`}><Icon size={15} /></div>
                      <div>
                        <div className="job-type-name">{JOB_LABELS[j.type]}</div>
                      </div>
                    </div>
                    <div className="job-cell-video">
                      <JobTarget job={j} className="job-video-link" />
                    </div>
                    <div className="job-cell-status">
                      {statusChip(j)}
                      {j.status === "paused" && (j.type === "kb_build" ? j.kb_name : j.video_title) && (
                        <button
                          className="icon-btn icon-btn-sm"
                          onClick={() => togglePause(j)}
                          disabled={busyId === j.id}
                          title="继续任务"
                          aria-label="继续任务"
                        >
                          {busyId === j.id ? <Spinner size={13} /> : <Play size={14} />}
                        </button>
                      )}
                    </div>
                    <div className={`job-cell-result ${j.status === "failed" ? "job-error-text" : ""}`}>
                      {jobMessage(j)}
                      {j.status === "failed" && j.error && jobMessage(j) !== j.error && (
                        <details><summary>错误详情</summary>{j.error}</details>
                      )}
                      {j.detail?.auto_chain_note && j.status === "done" && (
                        <div className="job-note">{j.detail.auto_chain_note}</div>
                      )}
                    </div>
                    <div className="job-cell-time">
                      <span>{j.finished_at ? formatDateTime(j.finished_at) : "—"}</span>
                      <span className="job-elapsed">
                        {j.started_at && j.finished_at
                          ? `${Math.max(0, Math.round((new Date(j.finished_at).getTime() - new Date(j.started_at).getTime()) / 1000))} 秒`
                          : ""}
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
