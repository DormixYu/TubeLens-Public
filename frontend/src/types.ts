export type StageType = "download" | "extract" | "translate" | "review" | "burn";
export type JobStatus = "paused" | "queued" | "running" | "done" | "failed";
export type JobType = "download" | "extract" | "translate" | "review" | "burn" | "kb_build";

export interface Topic {
  id: number;
  name: string;
  brief: string;
  keywords: string[];
  exclude_keywords: string[];
  min_duration: number;
  max_duration: number;
  min_views: number;
  upload_within_days: number;
  max_results: number;
  sort_by: "relevance" | "date";
  enabled: boolean;
  auto_scan: boolean;
  scan_interval_minutes: number;
  last_scan_at: string | null;
  is_sample: boolean;
  kind?: "search" | "subscriptions" | string;
  created_at: string;
  updated_at: string;
  inbox_count: number;
  confirmed_count: number;
  video_count: number;
  kb?: { id: number; name: string; status: string; entry_count: number } | null;
}

export interface SubscriptionChannel {
  channel_id: string;
  title: string;
  thumbnail: string;
  subscriber_text: string;
  video_count_text: string;
  last_upload_at: string | null;
  enabled: boolean;
  synced_at: string;
}

export interface YouTubeSearchItem {
  video_id: string;
  url: string;
  title: string;
  channel: string;
  channel_id: string;
  duration: number | null;
  view_count: number | null;
  thumbnail: string | null;
  in_library: boolean;
  in_inbox: boolean;
}

export interface Candidate {
  id: number;
  topic_id: number;
  topic_name: string;
  video_id: string;
  title: string;
  title_zh?: string | null;
  channel: string | null;
  channel_id: string | null;
  duration: number | null;
  view_count: number | null;
  thumbnail_url: string | null;
  thumbnail: string | null;
  url: string;
  description: string | null;
  upload_date: string | null;
  score: number;
  reasons: string[];
  score_parts?: Record<string, number>;
  manual_sub_langs: string[];
  auto_sub_langs: string[];
  status: string;
  enriched: boolean;
  discovered_at: string;
}

export interface Job {
  id: number;
  video_id: string | null;
  topic_id: number | null;
  type: JobType;
  status: JobStatus;
  progress: number;
  stage: string;
  message: string;
  error: string | null;
  detail: Record<string, any>;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  kb_name?: string | null;
  video_title?: string | null;
  video_thumbnail?: string | null;
  topic_name?: string | null;
}

export interface StageInfo {
  state: "pending" | "queued" | "running" | "done" | "failed" | "blocked";
  job: Job | null;
}

export interface ReviewSummary {
  overall_score: number;
  passed: boolean;
  scores: Record<string, number>;
  summary: string;
  model: string;
  reviewed_at: string;
  issues_fixed: number;
  issues_open: number;
  cues: number;
}

export interface VideoFile {
  group: string;
  kind: string;
  name: string;
  label: string;
  rel: string;
  size: number;
  size_label: string;
  url: string;
}

export interface Issue {
  id: number;
  cue_id: number | null;
  start: string | null;
  end: string | null;
  category: "terminology" | "timeline" | "accuracy" | "readability" | "chinese";
  severity: "critical" | "major" | "minor";
  problem: string;
  source: string | null;
  before: string | null;
  after: string | null;
  suggestion: string | null;
  status: "fixed" | "open";
  origin: "llm" | "programmatic";
}

export interface ReviewCue {
  id: number;
  start_ms: number;
  end_ms: number;
  start: string;
  end: string;
  source: string;
  translation: string;
  issue_ids: number[];
}

export interface Review {
  version: number;
  reviewed_at: string;
  video: {
    video_id: string;
    title: string;
    channel: string | null;
    duration: number | null;
    duration_label: string;
    url: string;
    topic_name: string | null;
  };
  source: { language: string; kind: string; file: string };
  model: string;
  content_brief: {
    summary: string;
    topics: string[];
    tone: string;
    domain: string;
    glossary: { source: string; target: string; note: string }[];
    translation_notes: string;
    speaker_notes: string;
  };
  summary: string;
  overall_score: number;
  passed: boolean;
  scores: { timeline: number; accuracy: number; readability: number; chinese: number };
  stats: {
    cues: number;
    llm_issues_found: number;
    llm_issues_fixed: number;
    llm_issues_open: number;
    programmatic_open: number;
    programmatic_fixed: number;
    issues_total: number;
    issues_fixed: number;
    issues_open: number;
    review_batches: number;
  };
  issues: Issue[];
  checks: {
    timeline: { cues: number; timing_mismatch: number; overlaps: number; short_cues: number; min_duration_s: number };
    readability: {
      max_cps: number;
      cps_limit: number;
      long_lines: number;
      too_many_lines: number;
      max_line_chars: number;
      line_limit: number;
      max_lines: number;
      avg_chars_per_line: number;
    };
    simplified: { traditional_cues: number };
    numbers: { missing_numbers: number };
  };
  cues: ReviewCue[];
  limitations: string;
}

export interface Video {
  id: number;
  video_id: string;
  topic_id: number | null;
  topic_name: string | null;
  title: string;
  title_zh?: string | null;
  channel: string | null;
  channel_id: string | null;
  duration: number | null;
  view_count: number | null;
  thumbnail_url: string | null;
  local_thumbnail: string | null;
  description: string | null;
  upload_date: string | null;
  url: string;
  status: string;
  source_video: string | null;
  source_lang: string | null;
  source_subtitle: string | null;
  source_subtitle_kind: "manual" | "auto" | "embedded" | "ocr" | "asr" | "fusion" | null;
  extraction?: ExtractionInfo | null;
  subtitle_files: string[];
  translated_srt: string | null;
  translated_ass: string | null;
  embedded_video: string | null;
  review_json: string | null;
  error: string | null;
  is_demo: boolean;
  created_at: string;
  updated_at: string;
  stages: Record<StageType, StageInfo>;
  phase: "queued" | "active" | "failed" | "ready" | "reviewed" | "translated" | "downloaded" | "attention";
  active_job: Job | null;
  last_failed_job: Job | null;
  latest_jobs: Partial<Record<StageType, Job>>;
  review_summary: ReviewSummary | null;
  has_source: boolean;
  has_source_subtitle: boolean;
  has_translation: boolean;
  has_review: boolean;
  has_embedded: boolean;
  thumbnail: string | null;
  stream_url: string | null;
  embedded_url: string | null;
  vtt_url: string | null;
  files?: VideoFile[];
  jobs?: Job[];
  review?: Review | null;
  translation_meta?: any;
  manifest?: Record<string, any>;
}

export interface CueView {
  graphic?: boolean;
  id: number;
  start_ms: number;
  end_ms: number;
  start: string;
  end: string;
  source: string;
  translation: string;
  issues: Issue[];
}

export interface SubtitleView {
  video_id: string;
  source: { available: boolean; language: string | null; kind: string | null; file: string | null; cues: number };
  translation: { available: boolean; file: string | null; cues: number };
  review_available: boolean;
  cues: CueView[];
}

export interface ExtractionInfo {
  method: "embedded" | "ocr" | "asr" | string;
  language?: string;
  file?: string;
  cues?: number;
  band?: { top: number; bottom: number } | null;
  provider?: string | null;
  model?: string | null;
  stats?: Record<string, any> | null;
  attempts?: { method: string; ok: boolean; error?: string; cues?: number }[];
  extracted_at?: string;
}

export interface KbEntry {
  id: number;
  kb_id: number;
  category: string;
  source: string;
  target: string;
  aliases: string[];
  langs?: Record<string, string>;
  note: string;
  origin: string;
  created_at: string;
}

export interface KnowledgeBase {
  topic_id?: number | null;
  id: number;
  name: string;
  keywords: string[];
  description: string;
  summary: string;
  status: string;
  is_builtin: boolean;
  model: string | null;
  built_at: string | null;
  created_at: string;
  updated_at: string;
  entry_count: number;
  categories: string[];
  entries?: KbEntry[];
}

export interface CookieStats {
  total: number;
  youtube: number;
  login: number;
  has_login: boolean;
  path: string;
  exists: boolean;
}

export interface CookiesStatus {
  configured: boolean;
  mode: "none" | "browser" | "file";
  browser: string;
  managed_path: string;
  using_managed_file: boolean;
  stats: CookieStats;
  browsers: { id: string; name: string; installed: boolean }[];
  access?: Record<string, { readable: boolean; error: string }>;
}

export interface LlmSettings {
  preset: string;
  base_url: string;
  api_key?: string;
  api_key_set: boolean;
  configured: boolean;
  model: string;
  temperature: number;
  timeout: number;
  context_analysis?: boolean;
}

export interface Settings {
  llm: LlmSettings;
  pipeline: {
    auto_translate: boolean;
    auto_review: boolean;
    auto_burn: boolean;
    burn_quality: "original" | "1080p" | "720p";
    burn_preset: "veryfast" | "fast" | "medium" | "slow";
    burn_crf: number;
    burn_encoder: "auto" | "x264" | "videotoolbox";
    concurrency: { download: number; llm: number; burn: number; extract: number };
  };
  download: {
    cookies_mode: "none" | "browser" | "file";
    cookies_browser: string;
    cookies_file: string;
    proxy: string;
    download_auto_captions: boolean;
    max_manual_sub_langs: number;
    preferred_source_lang: string;
    retries: number;
    concurrent_fragments: number;
    http_chunk_size_mb: number;
  };
  subtitle: {
    max_chars_per_line: number;
    max_lines: number;
    max_cps: number;
    min_duration: number;
    font_size: number;
    font_family: string;
    font_file: string;
  };
  discovery: {
    scheduler_enabled: boolean;
    enrich_top_n: number;
  };
  translation: {
    keywords: string[];
    kb_enabled: boolean;
    kb_max_entries: number;
    kb_langs: string[];
    kb_auto_update: boolean;
    kb_update_days: number;
  };
  extract: {
    audio_check: boolean;
    auto_extract: boolean;
    use_embedded: boolean;
    use_ocr: boolean;
    use_asr: boolean;
    prefer: "ocr_first" | "asr_first" | "fusion";
    ocr_interval: number;
    ocr_min_confidence: number;
    ocr_region: "bottom" | "lower_half" | "full";
    ocr_langs: string;
    ocr_placement: "above" | "cover";
    asr_provider: "auto" | "local" | "api";
    asr_model: string;
    asr_language: string;
    asr_api_base_url: string;
    asr_api_key?: string;
    asr_api_key_set: boolean;
    asr_api_model: string;
  };
}

export interface SystemInfo {
  version: string;
  python: string;
  platform: string;
  yt_dlp: { version: string; ok: boolean };
  ffmpeg: { path: string; version: string; libass: boolean };
  ffprobe: { path: string | null; ok: boolean };
  font: { path: string | null; family: string; bundled: boolean; source?: string; is_pingfang?: boolean };
  extract: {
    embedded: boolean;
    ocr: boolean;
    ocr_engine: string;
    asr: boolean;
    fusion: boolean;
    asr_local: boolean;
    asr_api: boolean;
    any: boolean;
  };
  knowledge_bases: number;
  kb_entries: number;
  data_dir: string;
  db_path: string;
  frontend_built: boolean;
  llm_configured: boolean;
  cookies_configured: boolean;
  scheduler_enabled: boolean;
}

export interface Stats {
  inbox: number;
  videos: number;
  ready: number;
  topics: number;
  active_jobs: number;
  failed_jobs: number;
  llm_configured: boolean;
  cookies_configured: boolean;
  knowledge_bases?: number;
  kb_entries?: number;
}

export interface ScanSummary {
  topic_id: number;
  topic_name: string;
  queries?: string[];
  scanned?: number;
  filtered?: number;
  added: number;
  existing?: number;
  enriched?: number;
  warning?: string | null;
  errors?: string[];
  error?: string;
}

export interface ScanAllResult {
  topics: ScanSummary[];
  added: number;
  enriched: number;
  errors: ScanSummary[];
  message?: string;
}
