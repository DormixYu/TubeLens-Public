import { useState } from "react";
import { createPortal } from "react-dom";
import { History, Trash2 } from "lucide-react";
import { del, get, post } from "../api";
import { useToast } from "../state";
import { formatDateTime } from "../utils";
import { Modal, Spinner } from "./ui";

interface Entry {
  id?: number;
  reason?: string;
  created_at?: string;
  token?: string;
  title?: string;
  deleted_at?: string;
  state?: "moving" | "restoring" | "stored" | "purging";
}

export function Recovery({ videoId, onChange }: { videoId?: string; onChange: () => Promise<void> }) {
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Entry[]>([]);
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState<{ entry: Entry; purge: boolean } | null>(null);
  const [error, setError] = useState("");
  const base = videoId ? `/api/videos/${videoId}/versions` : "/api/trash";
  const title = videoId ? "字幕历史" : "回收站";

  const refresh = async () => {
    setBusy(true);
    setError("");
    try {
      setItems((await get<{ items: Entry[] }>(base)).items);
    } catch (err: any) {
      setError(err.message || "无法加载记录");
    } finally {
      setBusy(false);
    }
  };

  const apply = async (entry: Entry, purge: boolean) => {
    setBusy(true);
    const url = `${base}/${entry.token ?? entry.id}`;
    try {
      if (purge) await del(`${url}?confirm=true`);
      else await post(`${url}/restore`);
      toast.push(purge ? "已永久删除" : videoId ? "已恢复字幕版本" : entry.state === "stored" ? "已恢复到视频库" : "已修复移动记录", "success");
      await onChange();
      if (videoId) setOpen(false);
    } catch (err: any) {
      toast.push(err.message || "操作失败", "error");
    } finally {
      setConfirm(null);
      await refresh();
    }
  };

  return (
    <>
      <button className={videoId ? "text-btn" : "btn btn-secondary"} onClick={() => {
        setOpen(true);
        setConfirm(null);
        refresh();
      }}>
        {videoId ? <History size={14} /> : <Trash2 size={15} />} {title}
      </button>
      {createPortal(
        <Modal open={open} onClose={() => { if (!busy) setOpen(false); }}
          title={confirm ? confirm.purge ? "永久删除这条视频？" : "恢复此字幕版本？" : title}
          footer={confirm && <>
            <button className="btn btn-secondary" disabled={busy} onClick={() => setConfirm(null)}>取消</button>
            <button className={confirm.purge ? "btn btn-danger" : "btn btn-primary"} disabled={busy}
              onClick={() => apply(confirm.entry, confirm.purge)}>{confirm.purge ? "永久删除" : "确认恢复"}</button>
          </>}>
          {confirm ? (
            <p className="modal-text">{confirm.purge
              ? `将清除「${confirm.entry.title}」的素材、成片、导出包和全部字幕历史。此操作不可撤销。`
              : `将恢复版本 #${confirm.entry.id} 的源字幕、译文与对应报告。当前版本会自动备份，已有成片需重新生成。`}</p>
          ) : (
            <>
              <p className="notice notice-info">{videoId
                ? "修改、识别、翻译与审校前自动备份。恢复时不会替换原视频。"
                : "回收站不会自动清空。永久删除后才会释放素材占用的磁盘空间。"}</p>
              {busy ? <Spinner /> : error ? <p role="alert">{error}</p> : !items.length
                ? <p className="modal-text">{videoId ? "暂无历史版本" : "回收站为空"}</p>
                : items.map((entry) => (
                  <div className="recovery-row" key={entry.token ?? entry.id}>
                    <div>
                      <strong>{videoId ? `#${entry.id} · ${entry.reason}` : entry.title}</strong>
                      <div className="meta-text">{formatDateTime(entry.created_at || entry.deleted_at || "")}</div>
                    </div>
                    {videoId ? <button className="btn btn-secondary btn-sm" onClick={() => setConfirm({ entry, purge: false })}>恢复此版</button> :
                      entry.state === "stored" ? <>
                        <button className="btn btn-secondary btn-sm" onClick={() => apply(entry, false)}>恢复</button>
                        <button className="btn btn-danger btn-sm" onClick={() => setConfirm({ entry, purge: true })}>永久删除</button>
                      </> : entry.state === "purging"
                        ? <button className="btn btn-danger btn-sm" onClick={() => setConfirm({ entry, purge: true })}>重试清理</button>
                        : <button className="btn btn-secondary btn-sm" onClick={() => apply(entry, false)}>重试修复</button>}
                  </div>
                ))}
            </>
          )}
        </Modal>, document.body)}
    </>
  );
}
