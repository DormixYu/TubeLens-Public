import { useEffect, useState } from "react";
import { get, post } from "../api";
import { useToast } from "../state";
import type { CueView, KnowledgeBase, Video } from "../types";
import { Modal } from "./ui";

export interface Finding {
  id: number;
  reason: string;
  heard: string;
  start_ms: number;
  end_ms: number;
}

export interface Check {
  windows: number;
  language: string;
  lines: number;
  findings: Finding[];
}

export function CueTools({ video, cue, findings, close }: {
  video: Video;
  cue: CueView;
  findings: Finding[];
  close: () => void;
}) {
  const [books, setBooks] = useState<KnowledgeBase[]>([]);
  const [book, setBook] = useState("");
  const [source, setSource] = useState(cue.source.slice(0, 120));
  const [target, setTarget] = useState(cue.translation.slice(0, 120));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const toast = useToast();
  useEffect(() => {
    get<{ items: KnowledgeBase[] }>("/api/kbs").then(({ items }) => {
      setBooks(items);
      const linked = items.find(b => b.topic_id && b.topic_id === video.topic_id);
      if (linked) setBook(String(linked.id));
    }).catch(e => setError(e.message));
  }, [video.topic_id]);

  async function remember() {
    setBusy(true);
    setError("");
    try {
      const { kb } = await get<{ kb: KnowledgeBase }>(`/api/kbs/${book}`);
      if (kb.entries?.some(e => e.source.toLowerCase() === source.trim().toLowerCase())) {
        setError("已有同名词条，请在知识库中核对后修改。");
        return;
      }
      await post(`/api/kbs/${book}/entries`, { source: source.trim(), target: target.trim(), category: "人工校对" });
      toast.push("已记入知识库，字幕内容保持不变", "success");
      close();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const [selected, setSelected] = useState(0);
  const finding = findings[selected];
  const start = Math.max(0, (finding?.start_ms ?? cue.start_ms) / 1000 - 0.8);
  const end = (finding?.end_ms ?? cue.end_ms) / 1000 + 0.8;
  return (
    <Modal open onClose={close} title={`片段复核 · #${cue.id}`}>
      {video.stream_url && <video key={selected} className="check-video" controls playsInline autoPlay src={video.stream_url}
        onLoadedMetadata={e => { e.currentTarget.currentTime = start; }}
        onTimeUpdate={e => { if (e.currentTarget.currentTime >= end) e.currentTarget.currentTime = start; }}
        onEnded={e => { e.currentTarget.currentTime = start; void e.currentTarget.play().catch(() => {}); }} />}
      <p className="check-line">{cue.source}</p>
      <p className="check-line"><strong>{cue.translation}</strong></p>
      {findings.length > 1 && (
        <div className="check-tools">
          {findings.map((item, i) => (
            <button key={i} className={`toggle-pill ${i === selected ? "on" : ""}`}
              aria-pressed={i === selected} onClick={() => setSelected(i)}>
              疑点 {i + 1} · {Math.floor(item.start_ms / 60000)}:{String(Math.floor(item.start_ms / 1000) % 60).padStart(2, "0")}
            </button>
          ))}
        </div>
      )}
      {finding && <p className="check-line txt-gold">{finding.reason} · 听写「{finding.heard}」</p>}
      <details className="remember">
        <summary>将选定的词语记入知识库</summary>
        <div className="form-grid">
          <label>原词<input className="input" maxLength={120} value={source} onChange={e => setSource(e.target.value)} /></label>
          <label>中文惯称<input className="input" maxLength={120} value={target} onChange={e => setTarget(e.target.value)} /></label>
          <select aria-label="目标知识库" className="input select" value={book} onChange={e => setBook(e.target.value)}>
            <option value="">选择知识库</option>
            {books.map(b => <option key={b.id} value={b.id}>{b.name}</option>)}
          </select>
          <button className="btn btn-primary" disabled={!source.trim() || !target.trim() || !book || busy} onClick={remember}>保存词条</button>
        </div>
      </details>
      {error && <p role="alert" className="modal-error">{error}</p>}
    </Modal>
  );
}
