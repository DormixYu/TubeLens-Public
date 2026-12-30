import { useOrigin } from "../navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  ArrowRight,
  CheckCircle2,
  ClipboardPaste,
  Clock3,
  Download,
  Eye,
  Film,
  Link2,
  RefreshCw,
  Subtitles,
  X,
} from "lucide-react";
import { get, post } from "../api";
import { useApp, useToast } from "../state";
import { findYoutubeUrls, readClipboardText } from "../desktop";
import { Modal, Spinner, Thumb } from "./ui";
import type { Topic } from "../types";
import { formatDate, formatDuration, formatViews } from "../utils";

export interface LinkPreview {
  video_id: string;
  url: string;
  title: string;
  channel: string;
  duration: number | null;
  view_count: number | null;
  thumbnail: string | null;
  upload_date: string | null;
  description: string;
  manual_sub_langs: string[];
  auto_sub_langs: string[];
  existing: {
    video_id: string;
    title: string;
    status: string;
    has_source: boolean;
    has_translation: boolean;
    has_embedded: boolean;
  } | null;
  metadata_warning?: string;
}

interface Item {
  url: string;
  status: "loading" | "ok" | "error";
  preview?: LinkPreview;
  error?: string;
}

/** Import one or many YouTube links: parse → preview each → import as a batch. */
export function AddLinkDialog({
  open,
  initialUrls,
  onClose,
}: {
  open: boolean;
  initialUrls?: string[];
  onClose: () => void;
}) {
  const toast = useToast();
  const navigate = useNavigate();
  const origin = useOrigin();
  const { refreshStats } = useApp();
  const [text, setText] = useState("");
  const [items, setItems] = useState<Item[]>([]);
  const [topics, setTopics] = useState<Topic[]>([]);
  const [topicId, setTopicId] = useState<number | "none">("none");
  const [clipNote, setClipNote] = useState("");
  const [importing, setImporting] = useState<null | "library" | "download">(null);
  const [error, setError] = useState<string | null>(null);
  const seq = useRef(0);
  const lastKey = useRef("");
  const inputRef = useRef<HTMLTextAreaElement>(null);

  const urls = useMemo(() => findYoutubeUrls(text, { allowBareId: true }), [text]);

  const resolveUrls = useCallback(async (list: string[], request: number) => {
    const out: string[] = [];
    let playlists = 0;
    for (const u of list) {
      if (request !== seq.current || out.length > 20) break;
      if (!/[?&]list=/.test(u)) {
        if (!out.includes(u)) out.push(u);
        continue;
      }
      try {
        const res = await post<{ playlist?: boolean; urls?: string[] }>("/api/links/expand", { url: u });
        const items = res.urls && res.urls.length ? res.urls : [u];
        if (res.playlist) playlists += 1;
        for (const x of items) if (!out.includes(x)) out.push(x);
      } catch {
        if (!out.includes(u)) out.push(u);
      }
    }
    if (request !== seq.current) return [];
    if (playlists) setClipNote(out.length > 20
      ? "已展开播放列表，每批最多导入 20 条，仅预览前 20 条"
      : `已展开 ${playlists} 个播放列表，共 ${out.length} 条视频`);
    return out.slice(0, 20);
  }, []);

  const runPreviews = useCallback(async (rawList: string[]) => {
    const my = ++seq.current;
    lastKey.current = rawList.join("|");
    setItems([]);
    const list = await resolveUrls(rawList, my);
    if (my !== seq.current) return;
    if (!list.length) return;
    setError(null);
    setItems(list.map((url) => ({ url, status: "loading" })));
    const queue = [...list];
    const worker = async () => {
      while (queue.length) {
        const url = queue.shift() as string;
        try {
          const res = await post<{ preview: LinkPreview }>("/api/links/preview", { url });
          if (my !== seq.current) return;
          setItems((prev) => prev.map((it) => (it.url === url ? { url, status: "ok", preview: res.preview } : it)));
        } catch (err: any) {
          if (my !== seq.current) return;
          setItems((prev) => prev.map((it) => (it.url === url ? { url, status: "error", error: err?.message || "读取失败" } : it)));
        }
      }
    };
    await Promise.all([worker(), worker(), worker()]);
  }, [resolveUrls]);

  // Reset and seed from the trigger (or the clipboard) each time the dialog opens.
  useEffect(() => {
    if (!open) return;
    setError(null);
    setText("");
    setClipNote("");
    const opening = ++seq.current;
    setItems([]);
    lastKey.current = "";
    get<{ topics: Topic[] }>("/api/topics")
      .then((r) => setTopics(r.topics.filter((t) => t.enabled || t.inbox_count > 0)))
      .catch(() => setTopics([]));
    const timer = window.setTimeout(() => inputRef.current?.focus(), 60);
    (async () => {
      if (initialUrls && initialUrls.length) {
        const joined = initialUrls.join("\n");
        setText(joined);
        runPreviews(findYoutubeUrls(joined, { allowBareId: true }));
        return;
      }
      const clip = await readClipboardText();
      if (opening !== seq.current) return;
      const found = findYoutubeUrls(clip);
      if (found.length) {
        setText(found.join("\n"));
        setClipNote(`已从剪贴板读取 ${found.length} 条链接`);
        runPreviews(found);
      } else {
        setText("");
        setItems([]);
      }
    })();
    return () => {
      seq.current += 1;
      window.clearTimeout(timer);
    };
  }, [open, initialUrls, runPreviews]);

  // Debounced re-parse when the text is edited by hand.
  useEffect(() => {
    if (!open) return;
    const key = urls.join("|");
    if (key === lastKey.current) return;
    const timer = window.setTimeout(() => {
      if (key !== lastKey.current) runPreviews(urls);
    }, 450);
    return () => window.clearTimeout(timer);
  }, [open, urls, runPreviews]);

  const readClipboardAgain = async () => {
    const clip = await readClipboardText();
    const found = findYoutubeUrls(clip, { allowBareId: true });
    if (!found.length) {
      toast.push("剪贴板里没有 YouTube 链接。", "info");
      return;
    }
    setClipNote(`已从剪贴板读取 ${found.length} 条链接`);
    const merged = Array.from(new Set([...urls, ...found])).slice(0, 20);
    setText(merged.join("\n"));
    runPreviews(merged);
  };

  const importable = items.filter((it) => it.status === "ok" && !it.preview?.existing);
  const existingCount = items.filter((it) => it.status === "ok" && it.preview?.existing).length;
  const failedCount = items.filter((it) => it.status === "error").length;
  const loading = items.some((it) => it.status === "loading");

  const doImport = async (withDownload: boolean) => {
    if (!importable.length) return;
    setImporting(withDownload ? "download" : "library");
    try {
      const res = await post<{ results?: { ok: boolean; video_id?: string; error?: string }[] }>("/api/links/import-batch", {
        urls: importable.map((it) => it.url),
        topic_id: topicId === "none" ? null : topicId,
        download: withDownload,
      });
      const results = res.results || [];
      const okCount = results.filter((r) => r.ok).length;
      const failCount = results.length - okCount;
      if (okCount > 0) {
        toast.push(
          withDownload
            ? `已导入 ${okCount} 条并加入下载队列${failCount ? `，${failCount} 条失败` : ""}`
            : `已入库 ${okCount} 条${failCount ? `，${failCount} 条失败` : ""}`,
          "success",
        );
      }
      if (failCount) {
        toast.push(results.find((r) => !r.ok)?.error || "部分链接导入失败", "error");
      }
      await refreshStats();
      if (!okCount) return;
      onClose();
      const first = results.find((r) => r.ok && r.video_id);
      if (okCount === 1 && first?.video_id) navigate(`/videos/${first.video_id}`, { state: origin });
      else navigate("/library", { state: origin });
    } catch (err: any) {
      setError(err?.message || "导入失败");
    } finally {
      setImporting(null);
    }
  };

  return (
    <Modal
      open={open}
      onClose={() => !importing && onClose()}
      title="导入链接"
      size="lg"
      footer={
        <>
          {error && (
            <span className="modal-error">
              <X size={14} /> {error}
            </span>
          )}
          <button className="btn btn-secondary" onClick={onClose} disabled={!!importing}>
            取消
          </button>
          <button className="btn btn-secondary" onClick={() => doImport(false)} disabled={!!importing || loading || !importable.length}>
            {importing === "library" ? <Spinner size={15} /> : <Film size={15} />} 仅入库{importable.length > 1 ? ` ${importable.length} 条` : ""}
          </button>
          <button className="btn btn-primary" onClick={() => doImport(true)} disabled={!!importing || loading || !importable.length}>
            {importing === "download" ? <Spinner size={15} /> : <Download size={15} />} 导入并下载{importable.length > 1 ? ` ${importable.length} 条` : ""}
          </button>
        </>
      }
    >
      <div className="link-import">
        <div className="link-field">
          <Link2 size={17} className="link-field-icon" />
          <textarea
            ref={inputRef}
            className="input link-input link-textarea"
            rows={Math.min(4, Math.max(2, urls.length || 2))}
            value={text}
            onChange={(e) => {
              seq.current += 1;
              lastKey.current = "";
              setItems([]);
              setClipNote("");
              setText(e.target.value);
            }}
            placeholder="粘贴 YouTube 链接、播放列表或单个视频 ID，每批最多 20 条"
            spellCheck={false}
            autoComplete="off"
          />
          <button type="button" className="btn btn-secondary btn-sm" onClick={readClipboardAgain} title="读取剪贴板里的链接">
            <ClipboardPaste size={14} /> 剪贴板
          </button>
        </div>

        {clipNote && (
          <div className="link-hint">
            <CheckCircle2 size={13} /> {clipNote}
          </div>
        )}
        {urls.length > 1 && (
          <div className="link-hint">
            识别到 {urls.length} 条链接{existingCount ? ` · ${existingCount} 条已在库` : ""}
            {failedCount ? ` · ${failedCount} 条读取失败` : ""}
          </div>
        )}

        {items.length > 0 && (
          <div className="link-list">
            {items.map((it) => (
              <div key={it.url} className={`link-preview ${it.status === "loading" ? "is-loading" : ""}`}>
                {it.status === "loading" && (
                  <>
                    <div className="skeleton link-skel-thumb" />
                    <div className="link-skel-body">
                      <div className="skeleton skeleton-line w-40" />
                      <div className="skeleton skeleton-line w-90" />
                    </div>
                  </>
                )}
                {it.status === "ok" && it.preview && (
                  <>
                    <div className="link-preview-media">
                      <Thumb src={it.preview.thumbnail} alt={it.preview.title} duration={formatDuration(it.preview.duration)} />
                    </div>
                    <div className="link-preview-body">
                      <div className="link-preview-channel">{it.preview.channel || "未知频道"}</div>
                      <div className="link-preview-title">{it.preview.title}</div>
                      <div className="link-preview-meta">
                        {it.preview.view_count !== null && it.preview.view_count !== undefined && (
                          <span>
                            <Eye size={13} /> {formatViews(it.preview.view_count)} 次播放
                          </span>
                        )}
                        {it.preview.duration ? (
                          <span>
                            <Clock3 size={13} /> {formatDuration(it.preview.duration)}
                          </span>
                        ) : null}
                        {it.preview.upload_date && <span>{formatDate(it.preview.upload_date)} 发布</span>}
                      </div>
                      <div className="link-preview-subs">
                        {it.preview.existing ? (
                          <span className="link-sub-ok">
                            <CheckCircle2 size={13} /> 已在视频库
                            {it.preview.existing.has_embedded ? "（含内嵌成片）" : it.preview.existing.has_translation ? "（已有译文）" : ""}
                          </span>
                        ) : it.preview.metadata_warning ? (
                          <span className="link-sub-none">{it.preview.metadata_warning}</span>
                        ) : it.preview.manual_sub_langs.length > 0 ? (
                          <span className="link-sub-ok">
                            <Subtitles size={13} /> 上传者字幕 {it.preview.manual_sub_langs.slice(0, 4).join(" / ")}
                          </span>
                        ) : it.preview.auto_sub_langs.length > 0 ? (
                          <span className="link-sub-auto">
                            <Subtitles size={13} /> 自动字幕 {it.preview.auto_sub_langs.slice(0, 3).join(" / ")}
                          </span>
                        ) : (
                          <span className="link-sub-none">
                            <Subtitles size={13} /> 无字幕，可下载后 OCR / 语音识别
                          </span>
                        )}
                      </div>
                    </div>
                  </>
                )}
                {it.status === "error" && (
                  <div className="link-preview-body">
                    <div className="link-preview-title">{it.url}</div>
                    <div className="link-preview-meta">
                      <span className="link-sub-none">{it.error}</span>
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}

        {importable.length > 0 && (
          <div className="link-options">
            <label className="link-option">
              <span>归入主题</span>
              <select
                className="select select-sm"
                value={topicId === "none" ? "none" : String(topicId)}
                onChange={(e) => setTopicId(e.target.value === "none" ? "none" : Number(e.target.value))}
              >
                <option value="none">手动导入</option>
                {topics.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </select>
            </label>
            <div className="link-flow">
              <span className="link-flow-node">下载最高画质</span>
              <ArrowRight size={13} />
              <span className="link-flow-node">翻译简体中文</span>
              <ArrowRight size={13} />
              <span className="link-flow-node">审校</span>
              <ArrowRight size={13} />
              <span className="link-flow-node">内嵌成片</span>
            </div>
          </div>
        )}

        {items.length === 0 && !loading && !error && (
          <div className="link-empty">
            <RefreshCw size={15} />
            <span>粘贴链接后自动读取标题、频道、封面与字幕信息</span>
          </div>
        )}
      </div>
    </Modal>
  );
}
