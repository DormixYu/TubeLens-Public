export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "—";
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function formatViews(views: number | null | undefined): string {
  if (views === null || views === undefined) return "—";
  if (views >= 100_000_000) return `${(views / 100_000_000).toFixed(1)} 亿`;
  if (views >= 10_000) return `${(views / 10_000).toFixed(1)} 万`;
  return String(views);
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "";
  const v = value.replace(/-/g, "");
  if (/^\d{8}/.test(v)) return `${v.slice(0, 4)}-${v.slice(4, 6)}-${v.slice(6, 8)}`;
  return value;
}

export function relativeTime(value: string | null | undefined): string {
  if (!value) return "从未";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  const diff = Math.max(0, Date.now() - d.getTime());
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return "刚刚";
  if (mins < 60) return `${mins} 分钟前`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours} 小时前`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days} 天前`;
  return d.toLocaleDateString("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" });
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return value;
  return d.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function formatInterval(minutes: number): string {
  if (minutes % 1440 === 0) return `${minutes / 1440} 天`;
  if (minutes % 60 === 0) return `${minutes / 60} 小时`;
  return `${minutes} 分钟`;
}

export function pct(n: number): string {
  return `${Math.round(n)}%`;
}

export const JOB_LABELS: Record<string, string> = {
  download: "下载",
  extract: "字幕识别",
  translate: "翻译",
  review: "审校",
  burn: "内嵌",
  kb_build: "知识库搭建",
};

export const SOURCE_KIND_LABELS: Record<string, string> = {
  manual: "上传者字幕",
  auto: "YouTube 自动字幕",
  embedded: "内嵌软字幕",
  ocr: "画面字幕 OCR",
  asr: "语音识别",
  fusion: "OCR + 语音融合",
};

export function sourceKindLabel(kind: string | null | undefined): string {
  if (!kind) return "无";
  return SOURCE_KIND_LABELS[kind] || kind;
}

export const CATEGORY_LABELS: Record<string, string> = {
  timeline: "时间轴",
  accuracy: "准确性",
  readability: "易读性",
  chinese: "中文表达",
  terminology: "术语",
};

export const SEVERITY_LABELS: Record<string, string> = {
  critical: "严重",
  major: "重要",
  minor: "提示",
};

export const PHASE_LABELS: Record<string, string> = {
  queued: "排队中",
  active: "处理中",
  failed: "需处理",
  ready: "已就绪",
  reviewed: "已审校",
  translated: "已翻译",
  downloaded: "待翻译",
  attention: "有提醒",
};

export function phaseTone(phase: string): "jade" | "gold" | "danger" | "info" | "neutral" {
  if (phase === "ready") return "jade";
  if (phase === "active" || phase === "queued" || phase === "translated" || phase === "reviewed") return "info";
  if (phase === "failed") return "danger";
  if (phase === "attention") return "gold";
  return "gold";
}

export function languageLabel(lang: string | null | undefined): string {
  if (!lang) return "未知";
  const map: Record<string, string> = {
    en: "英语",
    "en-US": "英语（美国）",
    "en-GB": "英语（英国）",
    zh: "中文",
    "zh-Hans": "简体中文",
    "zh-Hant": "繁体中文",
    ja: "日语",
    ko: "韩语",
    fr: "法语",
    de: "德语",
    es: "西班牙语",
    ru: "俄语",
  };
  return map[lang] || lang;
}

export function truncate(text: string, n: number): string {
  if (!text) return "";
  return text.length > n ? `${text.slice(0, n)}…` : text;
}

/** YouTube Shorts: short vertical clips, /shorts/ links or #shorts titles. */
export function isShorts(item: {
  url?: string | null;
  duration?: number | null;
  title?: string | null;
}): boolean {
  const url = String(item.url || "").toLowerCase();
  if (url.includes("/shorts/")) return true;
  const title = String(item.title || "");
  if (/#shorts\b/i.test(title)) return true;
  const d = item.duration;
  return typeof d === "number" && Number.isFinite(d) && d > 0 && d <= 60;
}
