import { NavLink } from "react-router-dom";
import { BookOpen, Compass, LibraryBig, Link2, Radar, ListChecks, Settings2 } from "lucide-react";
import { useApp } from "../state";
import { openImportDialog } from "../desktop";

function BrandMark({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 40 40" fill="none" aria-hidden="true">
      <rect x="1.5" y="1.5" width="37" height="37" rx="10" stroke="currentColor" strokeOpacity=".22" strokeWidth="2" />
      <circle cx="18" cy="20" r="9" stroke="currentColor" strokeWidth="2.6" />
      <circle cx="18" cy="20" r="3.6" fill="var(--accent)" />
      <path d="M26 14.5L31.5 20L26 25.5V14.5Z" fill="currentColor" />
    </svg>
  );
}

export function Sidebar() {
  const { stats, system } = useApp();
  const inbox = stats?.inbox ?? 0;
  const active = stats?.active_jobs ?? 0;
  const failed = stats?.failed_jobs ?? 0;

  const engines = [
    { name: "yt-dlp", ok: !!system?.yt_dlp.ok, tip: `yt-dlp ${system?.yt_dlp.version || ""}` },
    { name: "FFmpeg", ok: !!system?.ffmpeg.libass, tip: system?.ffmpeg.libass ? "FFmpeg · libass 就绪" : "FFmpeg 缺少 libass" },
    { name: "翻译模型", ok: !!stats?.llm_configured, tip: stats?.llm_configured ? "翻译模型已配置" : "翻译模型待配置" },
    { name: "Cookies", ok: !!stats?.cookies_configured, tip: stats?.cookies_configured ? "YouTube Cookies 已配置" : "YouTube Cookies 未配置" },
  ];
  const coreOk = !!system && !!system.yt_dlp.ok && !!system.ffmpeg.libass && !!system.ffprobe.ok;
  const allOk = coreOk && !!stats?.llm_configured;
  const service = !system
    ? { tone: "off", label: "正在连接服务…" }
    : !coreOk
      ? { tone: "off", label: "服务异常" }
      : allOk
        ? { tone: "ok", label: "服务运行中" }
        : { tone: "warn", label: "服务运行中 · 待配置" };
  const serviceTip = engines.map((e) => `${e.ok ? "✓" : "✗"} ${e.tip}`).join("\n");

  return (
    <aside className="sidebar">
      <div className="brand">
        <BrandMark />
        <div className="brand-name">TubeLens</div>
      </div>

      <button className="btn btn-primary sidebar-import" onClick={() => openImportDialog()}>
        <Link2 size={15} /> 导入链接
      </button>

      <nav className="nav" aria-label="主导航">
        <NavLink to="/" end className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}>
          <Compass size={17} />
          <span className="nav-text">今日片单</span>
          {inbox > 0 && <span className="nav-count">{inbox}</span>}
        </NavLink>
        <NavLink to="/library" className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}>
          <LibraryBig size={17} />
          <span className="nav-text">视频库</span>
          {stats?.videos ? <span className="nav-count">{stats.videos}</span> : null}
        </NavLink>
        <NavLink to="/topics" className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}>
          <Radar size={17} />
          <span className="nav-text">兴趣主题</span>
        </NavLink>
        <NavLink to="/knowledge" className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}>
          <BookOpen size={17} />
          <span className="nav-text">知识库</span>
          {stats?.kb_entries ? <span className="nav-count">{stats.kb_entries}</span> : null}
        </NavLink>
        <NavLink to="/jobs" className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}>
          <ListChecks size={17} />
          <span className="nav-text">任务中心</span>
          {active > 0 && <span className="nav-live" title="有任务正在运行" />}
          {active === 0 && failed > 0 && <span className="nav-warn" title="有失败任务" />}
        </NavLink>
        <div className="nav-sep" />
        <NavLink to="/settings" className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}>
          <Settings2 size={17} />
          <span className="nav-text">设置</span>
        </NavLink>
      </nav>

      <div className="sidebar-spacer" />

      <div className={`service-status service-${service.tone}`} title={serviceTip} aria-label="服务状态">
        <i className={`dot ${service.tone === "ok" ? "dot-ok" : service.tone === "warn" ? "dot-warn" : "dot-off"}`} />
        <span>{service.label}</span>
      </div>

      <div className="sidebar-foot">v{system?.version || "0.1.0"}</div>
    </aside>
  );
}
