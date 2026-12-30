import { useState } from "react";
import { post } from "../api";
import type { CookiesStatus } from "../types";
import { Spinner } from "./ui";

interface Props {
  status: CookiesStatus | null;
  busy: string | null;
  onBusy: (key: string | null) => void;
  onStatus: (status: CookiesStatus) => void;
}

export function CookiesWizard({ status, busy, onBusy, onStatus }: Props) {
  const [selected, setSelected] = useState("");
  const [error, setError] = useState("");
  const choices = status?.browsers.filter(b => b.installed) ?? [];
  const browser = selected || choices.find(b => b.id === status?.browser)?.id || choices[0]?.id;
  if (!browser) return null;
  const denied = status?.access?.[browser]?.readable === false;

  async function read() {
    onBusy("browser");
    setError("");
    try {
      const res = await post<{ status: CookiesStatus }>("/api/cookies/from-browser", { browser });
      onStatus(res.status);
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取失败，请改用文件导入。");
    } finally {
      onBusy(null);
    }
  }

  return (
    <div className="browser-import">
      <div className="cookie-alt-row">
        <select className="input select" aria-label="登录 YouTube 的浏览器" value={browser} disabled={!!busy}
          onChange={e => { setSelected(e.target.value); setError(""); }}>
          {choices.map(b => <option key={b.id} value={b.id}>{b.name}</option>)}
        </select>
        <button className="btn btn-secondary" disabled={!!busy || denied} onClick={read}>
          {busy === "browser" && <Spinner size={14} />} 读取并保存到本机
        </button>
      </div>
      {denied ? <p className="field-hint">系统限制读取此浏览器。可直接导入已有文件，无需授权完全磁盘访问。</p>
        : error && <p role="alert" className="modal-error">{error}</p>}
    </div>
  );
}
