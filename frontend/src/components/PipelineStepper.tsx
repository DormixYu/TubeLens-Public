import {
  AlertCircle,
  Check,
  Clock3,
  Download,
  Film,
  Languages,
  Loader2,
  ScanText,
  ShieldCheck,
  Subtitles,
} from "lucide-react";
import type { StageInfo, StageType, Video } from "../types";

const STEPS: { type: StageType; label: string; icon: any }[] = [
  { type: "download", label: "下载素材", icon: Download },
  { type: "extract", label: "字幕就绪", icon: ScanText },
  { type: "translate", label: "翻译中文", icon: Languages },
  { type: "review", label: "审校润色", icon: ShieldCheck },
  { type: "burn", label: "内嵌成片", icon: Film },
];

function stateText(stage: StageInfo, type: StageType): string {
  const job = stage.job;
  switch (stage.state) {
    case "done":
      return type === "download" ? "原画原声" : type === "extract" ? "源字幕就绪" : type === "translate" ? "简体中文" : type === "review" ? "已出报告" : "字幕已烧录";
    case "running":
      return job ? `${job.stage || "进行中"} ${Math.round(job.progress)}%` : "进行中";
    case "queued":
      return "排队中";
    case "failed":
      return "失败，待重试";
    case "blocked":
      return "无可用字幕";
    default:
      return type === "burn" ? "待生成" : type === "extract" ? "无字幕时识别" : "待开始";
  }
}

function iconFor(stage: StageInfo, type: StageType) {
  const StepIcon = STEPS.find((s) => s.type === type)!.icon;
  switch (stage.state) {
    case "done":
      return <Check size={15} strokeWidth={3} />;
    case "running":
      return <Loader2 size={15} className="spin" />;
    case "queued":
      return <Clock3 size={14} />;
    case "failed":
      return <AlertCircle size={15} />;
    case "blocked":
      return <Subtitles size={14} />;
    default:
      return <StepIcon size={15} />;
  }
}

export function PipelineStepper({ video, compact = false }: { video: Video; compact?: boolean }) {
  return (
    <div className={`pipeline ${compact ? "pipeline-compact" : ""}`}>
      {STEPS.map((s, idx) => {
        const stage = video.stages[s.type];
        const prev = idx > 0 ? video.stages[STEPS[idx - 1].type] : null;
        const connected = prev?.state === "done";
        return (
          <div className={`pipe-step pipe-${stage.state}`} key={s.type}>
            {idx > 0 && <span className={`pipe-line ${connected ? "connected" : ""}`} />}
            <div className="pipe-node">{iconFor(stage, s.type)}</div>
            <div className="pipe-text">
              <div className="pipe-label">{s.label}</div>
              <div className="pipe-state">{stateText(stage, s.type)}</div>
            </div>
          </div>
        );
      })}
    </div>
  );
}
