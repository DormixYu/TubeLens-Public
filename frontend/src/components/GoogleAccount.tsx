import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "../navigation";
import { ExternalLink, FileKey2, Youtube } from "lucide-react";
import { del, get, post } from "../api";
import { isDesktop, openExternalUrl } from "../desktop";
import { Chip, Modal, Spinner } from "./ui";

interface GoogleStatus {
  connected: boolean;
  persistent: boolean;
  pending: boolean;
  error: string;
}

export function GoogleAccount() {
  const file = useRef<HTMLInputElement>(null);
  const [status, setStatus] = useState<GoogleStatus>();
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const next = await get<GoogleStatus>("/api/google/status");
      setStatus(next);
      if (!next.pending) setUrl("");
    } catch (err: any) {
      setError(err.message);
    }
  }, []);
  useEffect(() => { refresh(); }, [refresh]);
  useEffect(() => {
    if (!status?.pending && !url) return;
    const timer = window.setInterval(refresh, 1500);
    return () => window.clearInterval(timer);
  }, [refresh, status?.pending, url]);

  const connect = async (input: File) => {
    setBusy(true);
    setError("");
    try {
      if (input.size > 65536) throw new Error("请选择 Google Cloud 下载的桌面应用 JSON。");
      const { installed } = JSON.parse(await input.text());
      if (!installed?.client_id) throw new Error("缺少桌面应用配置，请检查客户端类型。");
      const res = await post<{ url: string }>("/api/google/connect", {
        installed: { client_id: installed.client_id, client_secret: installed.client_secret },
      });
      setUrl(res.url);
      if (isDesktop()) openExternalUrl(res.url);
      await refresh();
    } catch (err: any) {
      setError(err instanceof SyntaxError ? "JSON 格式不正确，请重新选择文件。" : err.message);
    } finally {
      setBusy(false);
    }
  };

  const disconnect = async () => {
    setBusy(true);
    setConfirm(false);
    setError("");
    try {
      const res = await del<{ warning: string }>("/api/google");
      setError(res.warning);
      await refresh();
    } catch (err: any) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section id="google" className="card settings-card">
      <div className="settings-card-head">
        <h2><Youtube size={19} /> Google 授权</h2>
        <Chip tone={status?.connected ? "jade" : "neutral"}>
          {status?.connected ? "已连接 · 只读" : status?.pending ? "等待浏览器授权" : "未连接"}
        </Chip>
      </div>
      <p className="notice notice-info">
        使用 YouTube Data API 搜索视频、扫描主题和读取订阅，会消耗 Google 项目配额。下载仍使用下方独立的 Cookies 设置，两个账号可不同。
      </p>
      {status?.connected ? (
        <div className="cookie-status-bar">
          <Link className="btn btn-primary btn-sm" to="/topics">前往兴趣主题读取关注频道</Link>
          <button className="btn btn-secondary btn-sm" onClick={() => setConfirm(true)} disabled={busy}>断开授权</button>
        </div>
      ) : status?.pending || url ? (
        <div className="cookie-status-bar">
          <div className="cookie-status-actions">
            <Spinner size={15} />
            {url ? <a className="btn btn-primary btn-sm" target="_blank" rel="noreferrer" href={url}>在浏览器中授权 <ExternalLink size={13} /></a>
              : <span>请在已打开的 Google 页面完成授权</span>}
          </div>
          <button className="btn btn-secondary btn-sm" onClick={disconnect} disabled={busy}>取消等待</button>
        </div>
      ) : (
        <>
          <ol className="google-steps">
            <li>在同一个 Google Cloud 项目中<a href="https://console.cloud.google.com/apis/library/youtube.googleapis.com" target="_blank" rel="noreferrer">启用 YouTube Data API v3</a>。</li>
            <li>配置 <a href="https://console.cloud.google.com/auth/audience" target="_blank" rel="noreferrer">OAuth 受众</a>，测试模式下将自己的 Google 邮箱加入测试用户。数据访问权限选择 youtube.readonly。</li>
            <li>在<a href="https://console.cloud.google.com/auth/clients" target="_blank" rel="noreferrer">客户端</a>创建「桌面应用」，下载 JSON 后在此导入。</li>
          </ol>
          <input hidden type="file" accept=".json,application/json" ref={file} onChange={(e) => {
            const selected = e.target.files?.[0];
            e.target.value = "";
            if (selected) connect(selected);
          }} />
          <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => file.current?.click()}>
            {busy ? <Spinner size={15} /> : <FileKey2 size={15} />} 导入 JSON 并连接 Google
          </button>
        </>
      )}
      <div className="cookie-status-desc">
        {status?.persistent ? "刷新令牌保存在本机 macOS 钥匙串。" : "本次连接仅在后端运行期间保留。"}
        不需要 Google 密码。可在 <a className="notice-link" target="_blank" rel="noreferrer" href="https://myaccount.google.com/connections">Google 账号</a> 管理授权。
      </div>
      {(error || status?.error) && <p role="alert" className="modal-error">{error || status?.error}</p>}
      <Modal open={confirm} onClose={() => setConfirm(false)} title="断开 Google 授权？"
        footer={<><button className="btn btn-secondary" onClick={() => setConfirm(false)}>取消</button>
          <button className="btn btn-danger" onClick={disconnect}>断开授权</button></>}>
        <p className="modal-text">将撤销授权并清除 Google 关注频道缓存。保留视频库、Cookies 和之前通过 Cookies 读取的频道。</p>
      </Modal>
    </section>
  );
}
