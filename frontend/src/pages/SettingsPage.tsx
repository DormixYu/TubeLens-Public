import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "../navigation";
import { useLocation, useSearchParams } from "react-router-dom";
import {
  AudioLines,
  BookOpen,
  Bot,
  CheckCircle2,
  ChevronRight,
  ClipboardPaste,
  Cookie,
  Cpu,
  Eraser,
  Eye,
  EyeOff,
  FileKey2,
  Film,
  FolderOpen,
  Gauge,
  HardDrive,
  Languages,
  RefreshCw,
  Save,
  ScanText,
  Server,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Subtitles,
  Terminal,
  Type,
  Wand2,
  XCircle,
  Youtube,
  Zap,
} from "lucide-react";
import { del, get, post, put } from "../api";
import { useApp, useToast } from "../state";
import { Chip, PageHeader, Spinner, TagInput, Toggle } from "../components/ui";
import { GoogleAccount } from "../components/GoogleAccount";
import { CookiesWizard } from "../components/CookiesWizard";
import { isDesktop, pickCookiesFileText } from "../desktop";
import type { CookiesStatus, Settings, SystemInfo } from "../types";

const PRESETS = [
  { id: "deepseek", name: "DeepSeek", base_url: "https://api.deepseek.com/v1", models: ["deepseek-chat", "deepseek-reasoner"], needsKey: true },
  { id: "openai", name: "OpenAI", base_url: "https://api.openai.com/v1", models: ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4o"], needsKey: true },
  { id: "dashscope", name: "通义千问（DashScope 兼容模式）", base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", models: ["qwen-plus", "qwen-max", "qwen-turbo"], needsKey: true },
  { id: "moonshot", name: "Moonshot / Kimi", base_url: "https://api.moonshot.cn/v1", models: ["moonshot-v1-8k", "kimi-k2-0905-preview"], needsKey: true },
  { id: "siliconflow", name: "硅基流动 SiliconFlow", base_url: "https://api.siliconflow.cn/v1", models: ["deepseek-ai/DeepSeek-V3", "Qwen/Qwen3-32B"], needsKey: true },
  { id: "openrouter", name: "OpenRouter", base_url: "https://openrouter.ai/api/v1", models: ["openai/gpt-4o-mini", "google/gemini-2.5-flash", "anthropic/claude-3.5-sonnet"], needsKey: true },
  { id: "ollama", name: "Ollama 本地模型", base_url: "http://localhost:11434/v1", models: ["qwen3:8b", "qwen2.5:7b", "gemma3:12b"], needsKey: false },
  { id: "custom", name: "自定义 OpenAI 兼容接口", base_url: "", models: [], needsKey: true },
];

const FONT_OPTIONS = [
  "PingFang SC",
  "Hiragino Sans GB",
  "Heiti SC",
  "STHeiti",
  "Songti SC",
  "Kaiti SC",
  "Arial Unicode MS",
  "Noto Sans CJK SC",
];

const KB_LANG_OPTIONS: [string, string][] = [
  ["en", "英语"],
  ["ko", "韩语"],
  ["ja", "日语"],
  ["zh", "中文"],
  ["es", "西班牙语"],
  ["fr", "法语"],
  ["de", "德语"],
];

const SECTION_IDS = ["llm", "translation", "extract", "google", "download", "pipeline", "subtitle", "system"] as const;
type SectionId = (typeof SECTION_IDS)[number];

const ASR_MODELS = [
  ["tiny", "tiny（约 75 MB）"],
  ["base", "base（约 145 MB）"],
  ["small", "small（推荐，约 480 MB）"],
  ["medium", "medium（约 1.5 GB）"],
  ["large-v3-turbo", "large-v3-turbo（约 1.6 GB）"],
];

export function SettingsPage() {
  const { system, refreshSystem, refreshStats } = useApp();
  const toast = useToast();
  const { state } = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const [form, setForm] = useState<Settings | null>(null);
  const [loading, setLoading] = useState(true);
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [clearKey, setClearKey] = useState(false);
  const [saving, setSaving] = useState<string | null>(null);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);
  const requested = searchParams.get("section") as SectionId;
  const activeSection = SECTION_IDS.includes(requested) ? requested : "llm";
  const [asrKeyInput, setAsrKeyInput] = useState("");
  const [showAsrKey, setShowAsrKey] = useState(false);
  const [clearAsrKey, setClearAsrKey] = useState(false);
  const [cookieStatus, setCookieStatus] = useState<CookiesStatus | null>(null);
  const [cookieBusy, setCookieBusy] = useState<string | null>(null);
  const [cookieResult, setCookieResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [pasteOpen, setPasteOpen] = useState(false);
  const [pasteText, setPasteText] = useState("");
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [cookiePath, setCookiePath] = useState("");

  const load = useCallback(async () => {
    try {
      const res = await get<{ settings: Settings }>("/api/settings");
      setForm(res.settings);
    } catch (err: any) {
      toast.push(err.message || "加载设置失败", "error");
    } finally {
      setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    load();
  }, [load]);

  const loadCookies = useCallback(async () => {
    try {
      const st = await get<CookiesStatus>("/api/cookies");
      setCookieStatus(st);
      setCookiePath((prev) => prev || st.stats.path || "");
    } catch {
      /* ignore */
    }
  }, []);

  useEffect(() => {
    loadCookies();
  }, [loadCookies]);

  const preset = useMemo(() => PRESETS.find((p) => p.id === form?.llm.preset) || PRESETS[PRESETS.length - 1], [form?.llm.preset]);

  const goSection = (id: SectionId) => {
    setSearchParams({ section: id }, { replace: true, state });
    window.scrollTo({ top: 0, behavior: "instant" });
  };

  const updateLlm = (patch: Partial<Settings["llm"]>) => setForm((prev) => (prev ? { ...prev, llm: { ...prev.llm, ...patch } } : prev));
  const updateDownload = (patch: Partial<Settings["download"]>) => setForm((prev) => (prev ? { ...prev, download: { ...prev.download, ...patch } } : prev));
  const updatePipeline = (patch: Partial<Settings["pipeline"]>) => setForm((prev) => (prev ? { ...prev, pipeline: { ...prev.pipeline, ...patch } } : prev));
  const updateSubtitle = (patch: Partial<Settings["subtitle"]>) => setForm((prev) => (prev ? { ...prev, subtitle: { ...prev.subtitle, ...patch } } : prev));
  const updateDiscovery = (patch: Partial<Settings["discovery"]>) => setForm((prev) => (prev ? { ...prev, discovery: { ...prev.discovery, ...patch } } : prev));
  const updateTranslation = (patch: Partial<Settings["translation"]>) => setForm((prev) => (prev ? { ...prev, translation: { ...prev.translation, ...patch } } : prev));
  const updateExtract = (patch: Partial<Settings["extract"]>) => setForm((prev) => (prev ? { ...prev, extract: { ...prev.extract, ...patch } } : prev));

  const applyPreset = (id: string) => {
    const p = PRESETS.find((x) => x.id === id);
    if (!p) return;
    updateLlm({
      preset: p.id,
      base_url: p.base_url || form?.llm.base_url || "",
      model: p.models[0] || (p.id === "custom" ? form?.llm.model || "" : form?.llm.model || ""),
    });
    setTestResult(null);
  };

  const saveSection = async (section: "llm" | "translation" | "extract" | "download" | "pipeline" | "subtitle", msg: string) => {
    if (!form) return;
    setSaving(section);
    try {
      let payload: any = {};
      if (section === "llm") {
        payload = { llm: { ...form.llm, api_key: apiKeyInput, clear_api_key: clearKey } };
      } else if (section === "translation") {
        payload = { translation: form.translation };
      } else if (section === "extract") {
        payload = { extract: { ...form.extract, asr_api_key: asrKeyInput, clear_asr_api_key: clearAsrKey } };
      } else if (section === "download") {
        payload = { download: Object.fromEntries(Object.entries(form.download).filter(([key]) => !key.startsWith("cookies_"))) };
      } else if (section === "pipeline") {
        payload = { pipeline: form.pipeline, discovery: form.discovery };
      } else {
        payload = { subtitle: form.subtitle };
      }
      const res = await put<{ settings: Settings }>("/api/settings", payload);
      setForm(prev => prev && ({ ...prev, [section]: res.settings[section],
        ...(section === "pipeline" ? { discovery: res.settings.discovery } : {}) }));
      if (section === "llm") {
        setApiKeyInput("");
        setClearKey(false);
        setShowKey(false);
        setTestResult(null);
      }
      if (section === "extract") {
        setAsrKeyInput("");
        setClearAsrKey(false);
        setShowAsrKey(false);
      }
      toast.push(msg, "success");
      refreshSystem();
      refreshStats();
      if (section === "download" || section === "extract") loadCookies();
    } catch (err: any) {
      toast.push(err.message || "保存失败", "error");
    } finally {
      setSaving(null);
    }
  };

  // ---- One-click cookies actions -------------------------------------------
  const cookiesPaste = async () => {
    if (!pasteText.trim()) {
      setCookieResult({ ok: false, text: "请先粘贴 cookies.txt 的内容" });
      return;
    }
    setCookieBusy("paste");
    setCookieResult(null);
    try {
      const res = await post<{ result: any; status: CookiesStatus }>("/api/cookies/paste", { content: pasteText });
      setCookieStatus(res.status);
      const r = res.result;
      setCookieResult({ ok: true, text: `已保存 ${r.total} 条 Cookies（YouTube / Google ${r.youtube} 条，登录态 ${r.login} 项）→ ${r.saved_to}` });
      setPasteText("");
      setPasteOpen(false);
      toast.push("Cookies 已保存并启用", "success");
      refreshStats();
      refreshSystem();
      setCookiePath(res.status.stats.path || "");
    } catch (err: any) {
      setCookieResult({ ok: false, text: err.message || "保存 Cookies 失败" });
    } finally {
      setCookieBusy(null);
    }
  };

  const cookiesPickFile = async (file?: File) => {
    setCookieBusy("file");
    setCookieResult(null);
    try {
      if (file && file.size > 5 * 1024 * 1024) throw new Error("文件不能超过 5 MB");
      const text = file ? await file.text() : await pickCookiesFileText();
      if (!text) {
        setCookieBusy(null);
        return;
      }
      const res = await post<{ result: any; status: CookiesStatus }>("/api/cookies/paste", { content: text });
      setCookieStatus(res.status);
      const r = res.result;
      setCookieResult({ ok: true, text: `已从文件导入 ${r.total} 条 Cookies（YouTube / Google ${r.youtube} 条，登录态 ${r.login} 项）→ ${r.saved_to}` });
      toast.push("Cookies 已导入并启用", "success");
      refreshStats();
      refreshSystem();
      setCookiePath(res.status.stats.path || "");
    } catch (err: any) {
      setCookieResult({ ok: false, text: err.message || "导入 Cookies 文件失败" });
    } finally {
      setCookieBusy(null);
    }
  };

  const cookiesCheck = async () => {
    setCookieBusy("check");
    setCookieResult(null);
    try {
      const res = await post<{ ok: boolean; message?: string; title?: string; error?: string }>("/api/cookies/check");
      setCookieResult({ ok: !!res.ok, text: res.ok ? `${res.message}（测试视频：${res.title}）` : res.error || "Cookies 校验未通过" });
    } catch (err: any) {
      setCookieResult({ ok: false, text: err.message || "校验失败" });
    } finally {
      setCookieBusy(null);
    }
  };

  const cookiesClear = async () => {
    setCookieBusy("clear");
    setCookieResult(null);
    try {
      const res = await del<{ status: CookiesStatus }>("/api/cookies");
      setCookieStatus(res.status);
      setCookieResult({ ok: true, text: "已清除本机保存的 Cookies。" });
      toast.push("已清除 Cookies", "info");
      refreshStats();
      refreshSystem();
      setCookiePath(res.status.stats.path || "");
    } catch (err: any) {
      setCookieResult({ ok: false, text: err.message || "清除失败" });
    } finally {
      setCookieBusy(null);
    }
  };

  const cookiesUsePath = async () => {
    if (!cookiePath.trim()) return;
    setCookieBusy("path");
    setCookieResult(null);
    try {
      await put("/api/settings", { download: { cookies_mode: "file", cookies_file: cookiePath.trim() } });
      await loadCookies();
      setCookieResult({ ok: true, text: `已改为使用外部 Cookies 文件：${cookiePath.trim()}` });
      toast.push("已启用外部 cookies.txt", "success");
      refreshStats();
      refreshSystem();
    } catch (err: any) {
      setCookieResult({ ok: false, text: err.message || "设置失败" });
    } finally {
      setCookieBusy(null);
    }
  };

  const testConnection = async () => {
    if (!form || testing) return;
    setTesting(true);
    setTestResult(null);
    try {
      const res = await post<{ ok: boolean; reply?: string; latency_ms?: number; model?: string; error?: string }>("/api/settings/test-llm", {
        base_url: form.llm.base_url,
        model: form.llm.model,
        api_key: apiKeyInput,
        temperature: form.llm.temperature,
        timeout: form.llm.timeout,
      });
      if (res.ok) {
        setTestResult({ ok: true, text: `连接成功 · ${res.model} · ${res.latency_ms} ms · 模型回复「${res.reply}」` });
      } else {
        setTestResult({ ok: false, text: res.error || "连接失败" });
      }
    } catch (err: any) {
      setTestResult({ ok: false, text: err.message || "连接测试失败" });
    } finally {
      setTesting(false);
    }
  };

  if (loading || !form) {
    return (
      <div className="page-enter">
        <PageHeader title="设置" />
        <div className="card skeleton-card" style={{ minHeight: 280 }}>
          <div className="skeleton-body">
            <div className="skeleton skeleton-line w-30" />
            <div className="skeleton skeleton-line w-80" />
            <div className="skeleton skeleton-line w-60" />
          </div>
        </div>
      </div>
    );
  }

  const keyPlaceholder = form.llm.api_key_set ? "已保存 API Key（留空保持不变）" : preset.needsKey ? "sk-… 粘贴你的 API Key" : "本地模型可留空";

  return (
    <div className="page-enter">
      <PageHeader title="设置" />

      <div className="settings-layout">
        <aside className="settings-nav">
          {(
            [
              ["llm", "翻译模型", Bot],
              ["translation", "翻译与知识库", BookOpen],
              ["extract", "字幕识别", ScanText],
              ["google", "Google 授权", Youtube],
              ["download", "下载与 Cookies", Cookie],
              ["pipeline", "自动化与成片", Zap],
              ["subtitle", "字幕规范", Type],
              ["system", "运行环境", Server],
            ] as [SectionId, string, any][]
          ).map(([id, label, Icon]) => (
            <button key={id} aria-current={activeSection === id ? "page" : undefined} className={`settings-nav-item ${activeSection === id ? "active" : ""}`} onClick={() => goSection(id)}>
              <Icon size={16} /> {label} <ChevronRight size={14} className="settings-nav-arrow" />
            </button>
          ))}
        </aside>

        <div className="settings-content" data-section={activeSection}>
          {/* ------------------------------------------------------------ LLM */}
          <section id="llm" className="card settings-card">
            <div className="settings-card-head">
              <h2><Bot size={19} /> 翻译模型</h2>
              <button className="btn btn-primary" onClick={() => saveSection("llm", "翻译模型设置已保存")} disabled={!!saving}>
                {saving === "llm" ? <Spinner size={15} /> : <Save size={15} />} 保存
              </button>
            </div>

            <div className="form-grid">
              <div className="field">
                <label>服务商预设</label>
                <select className="input select" value={form.llm.preset} onChange={(e) => applyPreset(e.target.value)}>
                  {PRESETS.map((p) => (
                    <option key={p.id} value={p.id}>{p.name}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>模型名称</label>
                <input
                  className="input"
                  list="model-suggestions"
                  value={form.llm.model}
                  onChange={(e) => updateLlm({ model: e.target.value })}
                  placeholder="例如 deepseek-chat"
                />
                <datalist id="model-suggestions">
                  {preset.models.map((m) => <option key={m} value={m} />)}
                </datalist>
              </div>
              <div className="field span-2">
                <label>Base URL</label>
                <input
                  className="input mono"
                  value={form.llm.base_url}
                  onChange={(e) => updateLlm({ base_url: e.target.value })}
                  placeholder="https://api.example.com/v1"
                />
              </div>
              <div className="field span-2">
                <label>
                  API Key
                  {form.llm.api_key_set && !clearKey && <Chip tone="jade" className="label-chip"><CheckCircle2 size={11} /> 已保存</Chip>}
                  {clearKey && <Chip tone="gold" className="label-chip">保存后清除</Chip>}
                </label>
                <div className="input-with-actions">
                  <input
                    className="input mono"
                    type={showKey ? "text" : "password"}
                    value={apiKeyInput}
                    onChange={(e) => { setApiKeyInput(e.target.value); setClearKey(false); }}
                    placeholder={keyPlaceholder}
                    autoComplete="off"
                    disabled={clearKey}
                  />
                  <button type="button" className="icon-btn" onClick={() => setShowKey((s) => !s)} title={showKey ? "隐藏" : "显示"} aria-label="切换 API Key 可见性">
                    {showKey ? <EyeOff size={16} /> : <Eye size={16} />}
                  </button>
                  {form.llm.api_key_set && !clearKey && (
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => { setClearKey(true); setApiKeyInput(""); }}>
                      清除
                    </button>
                  )}
                </div>
              </div>
              <div className="field">
                <label>采样温度 <span className="field-value mono">{form.llm.temperature.toFixed(2)}</span></label>
                <input
                  type="range"
                  className="range"
                  min={0}
                  max={1}
                  step={0.05}
                  value={form.llm.temperature}
                  onChange={(e) => updateLlm({ temperature: Number(e.target.value) })}
                />
              </div>
              <div className="field">
                <label>单次请求超时（秒）</label>
                <input
                  type="number"
                  className="input"
                  min={20}
                  max={900}
                  value={form.llm.timeout}
                  onChange={(e) => updateLlm({ timeout: Number(e.target.value) })}
                />
              </div>
            </div>

            <div className="test-box">
              <div className="test-box-left">
                <button className="btn btn-secondary" onClick={testConnection} disabled={testing || clearKey}>
                  {testing ? <Spinner size={15} /> : <Terminal size={15} />} {testing ? "正在测试连接…" : "测试连接"}
                </button>
              </div>
              {testResult && (
                <div className={`test-result ${testResult.ok ? "ok" : "fail"}`}>
                  {testResult.ok ? <CheckCircle2 size={16} /> : <XCircle size={16} />}
                  <span>{testResult.text}</span>
                </div>
              )}
            </div>
          </section>

          {/* ------------------------------------------------------------ Translation hints & KB */}
          <section id="translation" className="card settings-card">
            <div className="settings-card-head">
              <h2><BookOpen size={19} /> 翻译与知识库</h2>
              <button className="btn btn-primary" onClick={() => saveSection("translation", "翻译与知识库设置已保存")} disabled={!!saving}>
                {saving === "translation" ? <Spinner size={15} /> : <Save size={15} />} 保存
              </button>
            </div>

            <div className="field">
              <label>翻译方向关键词</label>
              <TagInput
                value={form.translation.keywords}
                onChange={(v) => updateTranslation({ keywords: v })}
                placeholder="输入关键词后回车，例如 Kpop"
              />
            </div>

            <div className="divider" />

            <div className="auto-list">
              <div className="auto-row">
                <div className="auto-icon auto-jade"><Wand2 size={17} /></div>
                <div className="auto-text">
                  <strong>本地识别使用知识库原文热词，翻译时参考标准译名</strong>
                </div>
                <Toggle checked={form.translation.kb_enabled} onChange={(v) => updateTranslation({ kb_enabled: v })} />
              </div>
            </div>

            <div className="form-grid" style={{ marginTop: 16 }}>
              <div className="field">
                <label>每条视频最多注入的知识库条目</label>
                <input
                  type="number"
                  className="input"
                  min={0}
                  max={120}
                  value={form.translation.kb_max_entries}
                  onChange={(e) => updateTranslation({ kb_max_entries: Number(e.target.value) })}
                />
              </div>
              <div className="field">
                <label>知识库</label>
                <div className="status-line">
                  <span className="meta-text">{system?.knowledge_bases ?? 0} 个 · {system?.kb_entries ?? 0} 条</span>
                  <Link to="/knowledge" className="btn btn-secondary btn-sm"><BookOpen size={14} /> 管理知识库</Link>
                </div>
              </div>
              <div className="field span-2">
                <label>知识库同步收录的语言 <span className="field-hint">重新搭建知识库时生效，各语言写法都会命中并统一译为简体中文</span></label>
                <div className="lang-picker">
                  {KB_LANG_OPTIONS.map(([code, label]) => {
                    const active = (form.translation.kb_langs || []).includes(code);
                    return (
                      <button
                        key={code}
                        type="button"
                        className={`lang-option ${active ? "active" : ""}`}
                        aria-pressed={active}
                        onClick={() => {
                          const cur = form.translation.kb_langs || [];
                          updateTranslation({ kb_langs: active ? cur.filter((c) => c !== code) : [...cur, code] });
                        }}
                      >
                        {label}
                      </button>
                    );
                  })}
                </div>
              </div>
              <div className="field span-2 field-toggle-line">
                <div>
                  <label className="no-margin">定期增量更新知识库</label>
                  <span className="field-hint">到期自动补充新条目（含梗与新语言写法），现有条目与手动修改会保留</span>
                </div>
                <div className="kb-auto">
                  <input
                    type="number"
                    className="input"
                    min={1}
                    max={365}
                    value={form.translation.kb_update_days}
                    onChange={(e) => updateTranslation({ kb_update_days: Number(e.target.value) })}
                    disabled={!form.translation.kb_auto_update}
                    aria-label="知识库更新间隔天数"
                  />
                  <span className="kb-auto-unit">天</span>
                  <Toggle checked={form.translation.kb_auto_update} onChange={(v) => updateTranslation({ kb_auto_update: v })} />
                </div>
              </div>
            </div>
          </section>

          {/* ------------------------------------------------------------ Extract (ASR / OCR) */}
          <section id="extract" className="card settings-card">
            <div className="settings-card-head">
              <h2><ScanText size={19} /> 字幕识别</h2>
              <button className="btn btn-primary" onClick={() => saveSection("extract", "字幕识别设置已保存")} disabled={!!saving}>
                {saving === "extract" ? <Spinner size={15} /> : <Save size={15} />} 保存
              </button>
            </div>

            <div className="auto-list">
              <div className="auto-row">
                <div className="auto-icon auto-accent"><ScanText size={17} /></div>
                <div className="auto-text">
                  <strong>没有字幕时自动识别</strong>
                </div>
                <Toggle checked={form.extract.auto_extract} onChange={(v) => updateExtract({ auto_extract: v })} />
              </div>
              <div className="auto-row">
                <div className="auto-icon auto-jade"><ShieldCheck size={17} /></div>
                <div className="auto-text">
                  <strong>下载到字幕后自动抽检音轨</strong>
                  <small>本地听写前中后片段，仅标记疑点。首次使用需下载语音模型。</small>
                </div>
                <Toggle checked={form.extract.audio_check} onChange={audio_check => updateExtract({ audio_check })} />
              </div>
              <div className="auto-row">
                <div className="auto-icon auto-blue"><Subtitles size={17} /></div>
                <div className="auto-text">
                  <strong>提取内嵌软字幕轨</strong>
                </div>
                <Toggle checked={form.extract.use_embedded} onChange={(v) => updateExtract({ use_embedded: v })} />
              </div>
              <div className="auto-row">
                <div className="auto-icon auto-gold"><ScanText size={17} /></div>
                <div className="auto-text">
                  <strong>识别画面硬字幕（OCR）{!system?.extract?.ocr && <span className="auto-tag">不可用</span>}</strong>
                </div>
                <Toggle checked={form.extract.use_ocr} onChange={(v) => updateExtract({ use_ocr: v })} disabled={!system?.extract?.ocr} />
              </div>
              <div className="auto-row">
                <div className="auto-icon auto-jade"><AudioLines size={17} /></div>
                <div className="auto-text">
                  <strong>语音识别（ASR）{!system?.extract?.asr && <span className="auto-tag">未配置</span>}</strong>
                </div>
                <Toggle checked={form.extract.use_asr} onChange={(v) => updateExtract({ use_asr: v })} disabled={!system?.extract?.asr} />
              </div>
            </div>

            <div className="divider" />
            <h3 className="settings-subtitle"><ScanText size={16} /> 画面字幕（OCR）</h3>
            <div className="form-grid">
              <div className="field">
                <label>识别顺序</label>
                <select className="input select" value={form.extract.prefer} onChange={(e) => updateExtract({ prefer: e.target.value as Settings["extract"]["prefer"] })}>
                  <option value="ocr_first">先 OCR，再语音识别</option>
                  <option value="asr_first">先语音识别，再 OCR</option>
                  <option value="fusion">画面 OCR + 语音融合（实验）</option>
                </select>
                <small>缺少可用字幕时生效。融合时相似字幕去重，疑似独立花字置顶。请同时启用两项识别，云端语音识别会上传音频。</small>
              </div>
              <div className="field">
                <label>中文译文位置</label>
                <div className="segmented segmented-wide">
                  {([["above", "原字幕上方"], ["cover", "覆盖原字幕"]] as ["above" | "cover", string][]).map(([val, label]) => (
                    <button key={val} type="button" className={form.extract.ocr_placement === val ? "active" : ""} onClick={() => updateExtract({ ocr_placement: val })}>
                      {label}
                    </button>
                  ))}
                </div>
              </div>
              <div className="field">
                <label>OCR 识别区域</label>
                <select className="input select" value={form.extract.ocr_region} onChange={(e) => updateExtract({ ocr_region: e.target.value as Settings["extract"]["ocr_region"] })}>
                  <option value="bottom">画面底部 42%</option>
                  <option value="lower_half">画面下半部分</option>
                  <option value="full">全画面（含特效字幕）</option>
                </select>
              </div>
              <div className="field">
                <label>OCR 语言</label>
                <select className="input select" value={form.extract.ocr_langs} onChange={(e) => updateExtract({ ocr_langs: e.target.value })}>
                  <option value="auto">自动</option>
                  <option value="ko,en">韩语 + 英语</option>
                  <option value="ko">仅韩语</option>
                  <option value="en">仅英语</option>
                  <option value="zh">仅中文</option>
                </select>
              </div>
              <div className="field">
                <label>采样间隔（秒）</label>
                <input type="number" className="input" min={0.2} max={3} step={0.1} value={form.extract.ocr_interval} onChange={(e) => updateExtract({ ocr_interval: Number(e.target.value) })} />
              </div>
              <div className="field">
                <label>最低置信度 <span className="field-value mono">{form.extract.ocr_min_confidence.toFixed(2)}</span></label>
                <input type="range" className="range" min={0.2} max={0.9} step={0.05} value={form.extract.ocr_min_confidence} onChange={(e) => updateExtract({ ocr_min_confidence: Number(e.target.value) })} />
              </div>
            </div>

            <div className="divider" />
            <h3 className="settings-subtitle"><AudioLines size={16} /> 语音识别（ASR）</h3>
            <div className="form-grid">
              <div className="field">
                <label>识别引擎</label>
                <div className="segmented segmented-wide">
                  {([["auto", "自动"], ["local", "本地 faster-whisper"], ["api", "兼容 API"]] as ["auto" | "local" | "api", string][]).map(([val, label]) => (
                    <button key={val} type="button" className={form.extract.asr_provider === val ? "active" : ""} onClick={() => updateExtract({ asr_provider: val })}>
                      {label}
                    </button>
                  ))}
                </div>
              </div>
              <div className="field">
                <label>本地模型</label>
                <select className="input select" value={form.extract.asr_model} onChange={(e) => updateExtract({ asr_model: e.target.value })}>
                  {ASR_MODELS.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
                </select>
              </div>
              <div className="field">
                <label>语音语言</label>
                <select className="input select" value={form.extract.asr_language} onChange={(e) => updateExtract({ asr_language: e.target.value })}>
                  <option value="auto">自动检测</option>
                  <option value="ko">韩语（ko）</option>
                  <option value="en">英语（en）</option>
                  <option value="ja">日语（ja）</option>
                  <option value="zh">中文（zh）</option>
                </select>
              </div>
              <div className="field">
                <label>本地引擎</label>
                <div className="status-line">
                  <Chip tone={system?.extract?.asr_local ? "jade" : "gold"}>{system?.extract?.asr_local ? "faster-whisper 已安装" : "faster-whisper 未安装"}</Chip>
                </div>
              </div>
              <div className="field span-2">
                <label>语音识别 API Base URL</label>
                <input className="input mono" value={form.extract.asr_api_base_url} onChange={(e) => updateExtract({ asr_api_base_url: e.target.value })} placeholder="https://api.openai.com/v1" />
              </div>
              <div className="field">
                <label>语音识别模型</label>
                <input className="input mono" value={form.extract.asr_api_model} onChange={(e) => updateExtract({ asr_api_model: e.target.value })} placeholder="whisper-1" />
              </div>
              <div className="field">
                <label>
                  API Key
                  {form.extract.asr_api_key_set && !clearAsrKey && <Chip tone="jade" className="label-chip"><CheckCircle2 size={11} /> 已保存</Chip>}
                  {clearAsrKey && <Chip tone="gold" className="label-chip">保存后清除</Chip>}
                </label>
                <div className="input-with-actions">
                  <input
                    className="input mono"
                    type={showAsrKey ? "text" : "password"}
                    value={asrKeyInput}
                    onChange={(e) => { setAsrKeyInput(e.target.value); setClearAsrKey(false); }}
                    placeholder={form.extract.asr_api_key_set ? "已保存 API Key（留空保持不变）" : "sk-… 语音识别服务的 Key"}
                    autoComplete="off"
                    disabled={clearAsrKey}
                  />
                  <button type="button" className="icon-btn" onClick={() => setShowAsrKey((v) => !v)} title={showAsrKey ? "隐藏" : "显示"} aria-label="切换 ASR API Key 可见性">
                    {showAsrKey ? <EyeOff size={16} /> : <Eye size={16} />}
                  </button>
                  {form.extract.asr_api_key_set && !clearAsrKey && (
                    <button type="button" className="btn btn-ghost btn-sm" onClick={() => { setClearAsrKey(true); setAsrKeyInput(""); }}>清除</button>
                  )}
                </div>
              </div>
            </div>
          </section>

          {/* ------------------------------------------------------------ Download */}
          <GoogleAccount />
          <section id="download" className="card settings-card">
            <div className="settings-card-head">
              <h2><Cookie size={19} /> 下载与 Cookies</h2>
              <button className="btn btn-primary" onClick={() => saveSection("download", "下载与 Cookies 设置已保存")} disabled={!!saving}>
                {saving === "download" ? <Spinner size={15} /> : <Save size={15} />} 保存
              </button>
            </div>

            <div className="cookie-panel">
              <div className={`cookie-status-bar ${cookieStatus?.configured ? "on" : ""}`}>
                <div className="cookie-status-left">
                  <i className={`dot ${cookieStatus?.configured ? "dot-ok" : "dot-off"}`} />
                  <div>
                    <div className="cookie-status-title">
                      {cookieStatus?.configured ? "Cookies 已启用" : "公开访问"}
                      {cookieStatus?.configured && cookieStatus.stats.exists && (
                        <Chip tone={cookieStatus.stats.has_login ? "jade" : "gold"}>
                          {cookieStatus.stats.has_login ? "含 YouTube 登录态" : "未检测到登录态"}
                        </Chip>
                      )}
                    </div>
                    <div className="cookie-status-desc">
                      {cookieStatus?.configured ? (
                        cookieStatus.mode === "browser" ? (
                          <>下载时从浏览器 <code>{cookieStatus.browser}</code> 读取 Cookies。</>
                        ) : cookieStatus.using_managed_file ? (
                          <>已保存 {cookieStatus.stats.total} 条（YouTube / Google {cookieStatus.stats.youtube} 条，登录态 {cookieStatus.stats.login} 项）</>
                        ) : (
                          <>使用外部文件：<code>{cookieStatus.stats.path || form.download.cookies_file}</code>{cookieStatus.stats.exists ? `（${cookieStatus.stats.total} 条）` : "（文件不存在）"}</>
                        )
                      ) : (
                        "公开内容可先直接尝试。遇到登录提示再配置。"
                      )}
                    </div>
                  </div>
                </div>
                <div className="cookie-status-actions">
                  <button className="btn btn-secondary btn-sm" onClick={cookiesCheck} disabled={!!cookieBusy}>
                    {cookieBusy === "check" ? <Spinner size={14} /> : <ShieldCheck size={14} />} 测试访问
                  </button>
                  {cookieStatus?.configured && (
                    <button className="btn btn-ghost btn-sm" onClick={cookiesClear} disabled={!!cookieBusy}>
                      {cookieBusy === "clear" ? <Spinner size={14} /> : <Eraser size={14} />} 清除
                    </button>
                  )}
                </div>
              </div>

              {cookieResult && (
                <div className={`test-result ${cookieResult.ok ? "ok" : "fail"}`} style={{ marginTop: 12 }}>
                  {cookieResult.ok ? <CheckCircle2 size={16} /> : <XCircle size={16} />}
                  <span>{cookieResult.text}</span>
                </div>
              )}

              <CookiesWizard status={cookieStatus} busy={cookieBusy} onBusy={setCookieBusy}
                onStatus={(st) => { setCookieStatus(st); setCookiePath(st.stats.path); setCookieResult(null); toast.push("已保存所选浏览器的登录信息", "success"); refreshStats(); refreshSystem(); }} />
              <div className="cookie-alt-row">
                {!isDesktop() && <label className="btn btn-secondary btn-sm"><FolderOpen size={14} />导入文件
                  <input hidden type="file" accept=".txt,.json" disabled={!!cookieBusy} onChange={e => {
                    const f = e.target.files?.[0]; e.target.value = ""; if (f) cookiesPickFile(f);
                  }} /></label>}
                {isDesktop() && (
                  <button type="button" className="btn btn-secondary btn-sm" onClick={() => cookiesPickFile()} disabled={!!cookieBusy}>
                    {cookieBusy === "file" ? <Spinner size={14} /> : <FolderOpen size={14} />} 导入 TXT 或 JSON
                  </button>
                )}
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => setPasteOpen((o) => !o)}>
                  <ClipboardPaste size={14} /> {pasteOpen ? "收起粘贴框" : "粘贴 Cookies"}
                </button>
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => setAdvancedOpen((o) => !o)}>
                  <FileKey2 size={14} /> {advancedOpen ? "收起" : "使用已有文件"}
                </button>
              </div>
              {pasteOpen && (
                <div className="cookie-paste">
                  <textarea
                    className="input textarea mono"
                    rows={5}
                    value={pasteText}
                    onChange={(e) => setPasteText(e.target.value)}
                    placeholder={"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\t...\n\n或直接粘贴浏览器的 Cookie 请求头：SID=...; HSID=...; LOGIN_INFO=..."}
                  />
                  <div className="cookie-paste-actions">
                    <span className="field-hint">支持 cookies.txt、JSON 导出、浏览器 Cookie 请求头</span>
                    <button className="btn btn-primary btn-sm" onClick={cookiesPaste} disabled={!!cookieBusy || !pasteText.trim()}>
                      {cookieBusy === "paste" ? <Spinner size={14} /> : <Save size={14} />} 保存粘贴的 Cookies
                    </button>
                  </div>
                </div>
              )}
              {advancedOpen && (
                <div className="cookie-paste">
                  <div className="cookie-paste-actions">
                    <input className="input mono" value={cookiePath} onChange={(e) => setCookiePath(e.target.value)} placeholder="/Users/you/cookies.txt" />
                    <button className="btn btn-secondary btn-sm" onClick={cookiesUsePath} disabled={!!cookieBusy || !cookiePath.trim()}>
                      {cookieBusy === "path" ? <Spinner size={14} /> : <FileKey2 size={14} />} 使用该文件
                    </button>
                  </div>
                </div>
              )}
            </div>

            <div className="form-grid" style={{ marginTop: 16 }}>
              <div className="field">
                <label>代理地址</label>
                <input
                  className="input mono"
                  value={form.download.proxy}
                  onChange={(e) => updateDownload({ proxy: e.target.value })}
                  placeholder="http://127.0.0.1:7890"
                />
              </div>
              <div className="field">
                <label>翻译源字幕语言偏好</label>
                <select className="input select" value={form.download.preferred_source_lang} onChange={(e) => updateDownload({ preferred_source_lang: e.target.value })}>
                  <option value="auto">自动：视频原语言优先，其次英语</option>
                  <option value="en">英语（en）</option>
                  <option value="ja">日语（ja）</option>
                  <option value="ko">韩语（ko）</option>
                  <option value="zh-Hans">简体中文（zh-Hans）</option>
                  <option value="zh-Hant">繁体中文（zh-Hant）</option>
                  <option value="es">西班牙语（es）</option>
                  <option value="fr">法语（fr）</option>
                  <option value="de">德语（de）</option>
                </select>
              </div>
              <div className="field span-2 field-toggle-line">
                <div>
                  <label className="no-margin">自动字幕作为翻译后备</label>
                </div>
                <Toggle checked={form.download.download_auto_captions} onChange={(v) => updateDownload({ download_auto_captions: v })} />
              </div>
              <div className="field">
                <label>下载重试次数</label>
                <input type="number" className="input" min={0} max={10} value={form.download.retries} onChange={(e) => updateDownload({ retries: Number(e.target.value) })} />
              </div>
              <div className="field">
                <label>并发下载连接数</label>
                <select className="input select" value={form.download.concurrent_fragments} onChange={(e) => updateDownload({ concurrent_fragments: Number(e.target.value) })}>
                  <option value={1}>1（单连接）</option>
                  <option value={2}>2 路</option>
                  <option value={4}>4 路</option>
                  <option value={8}>8 路（推荐）</option>
                  <option value={12}>12 路</option>
                  <option value={16}>16 路</option>
                </select>
              </div>
              <div className="field">
                <label>分片大小</label>
                <select className="input select" value={form.download.http_chunk_size_mb} onChange={(e) => updateDownload({ http_chunk_size_mb: Number(e.target.value) })}>
                  <option value={0}>关闭（标准 yt-dlp）</option>
                  <option value={2}>2 MB</option>
                  <option value={4}>4 MB（推荐）</option>
                  <option value={8}>8 MB</option>
                  <option value={16}>16 MB</option>
                </select>
              </div>
            </div>
          </section>

          {/* ------------------------------------------------------------ Pipeline */}
          <section id="pipeline" className="card settings-card">
            <div className="settings-card-head">
              <h2><Zap size={19} /> 自动化与成片</h2>
              <button className="btn btn-primary" onClick={() => saveSection("pipeline", "自动化与成片设置已保存")} disabled={!!saving}>
                {saving === "pipeline" ? <Spinner size={15} /> : <Save size={15} />} 保存
              </button>
            </div>

            <div className="auto-list">
              <div className="auto-row">
                <div className="auto-icon auto-accent"><Languages size={17} /></div>
                <div className="auto-text">
                  <strong>下载完成后自动翻译</strong>
                </div>
                <Toggle checked={form.pipeline.auto_translate} onChange={(v) => updatePipeline({ auto_translate: v })} />
              </div>
              <div className="auto-row">
                <div className="auto-icon auto-blue"><ShieldCheck size={17} /></div>
                <div className="auto-text">
                  <strong>翻译完成后自动审校并修订</strong>
                </div>
                <Toggle checked={form.pipeline.auto_review} onChange={(v) => updatePipeline({ auto_review: v })} />
              </div>
              <div className="auto-row">
                <div className="auto-icon auto-jade"><Film size={17} /></div>
                <div className="auto-text">
                  <strong>审校完成后自动生成内嵌成片</strong>
                </div>
                <Toggle checked={form.pipeline.auto_burn} onChange={(v) => updatePipeline({ auto_burn: v })} />
              </div>
              <div className="auto-row">
                <div className="auto-icon auto-gold"><Gauge size={17} /></div>
                <div className="auto-text">
                  <strong>后台自动扫描兴趣主题</strong>
                </div>
                <Toggle checked={form.discovery.scheduler_enabled} onChange={(v) => updateDiscovery({ scheduler_enabled: v })} />
              </div>
            </div>

            <div className="divider" />

            <h3 className="settings-subtitle"><Sparkles size={16} /> 内嵌成片</h3>
            <div className="form-grid">
              <div className="field">
                <label>输出分辨率</label>
                <div className="segmented segmented-wide">
                  {(
                    [
                      ["original", "原始"],
                      ["1080p", "1080p"],
                      ["720p", "720p"],
                    ] as ["original" | "1080p" | "720p", string][]
                  ).map(([val, label]) => (
                    <button key={val} type="button" className={form.pipeline.burn_quality === val ? "active" : ""} onClick={() => updatePipeline({ burn_quality: val })}>
                      {label}
                    </button>
                  ))}
                </div>
              </div>
              <div className="field">
                <label>编码预设</label>
                <select className="input select" value={form.pipeline.burn_preset} onChange={(e) => updatePipeline({ burn_preset: e.target.value as Settings["pipeline"]["burn_preset"] })}>
                  <option value="veryfast">极速</option>
                  <option value="fast">快速（推荐）</option>
                  <option value="medium">均衡</option>
                  <option value="slow">高质量</option>
                </select>
              </div>
              <div className="field">
                <label>视频编码器</label>
                <select className="input select" value={form.pipeline.burn_encoder} onChange={(e) => updatePipeline({ burn_encoder: e.target.value as Settings["pipeline"]["burn_encoder"] })}>
                  <option value="auto">自动（硬件优先）</option>
                  <option value="videotoolbox">硬件 VideoToolbox</option>
                  <option value="x264">软件 x264</option>
                </select>
              </div>
              <div className="field">
                <label>CRF 画质 <span className="field-value mono">{form.pipeline.burn_crf}</span></label>
                <input type="range" className="range" min={14} max={28} step={1} value={form.pipeline.burn_crf} onChange={(e) => updatePipeline({ burn_crf: Number(e.target.value) })} />
              </div>
              <div className="field">
                <label>扫描时补全元数据条数</label>
                <input
                  type="number"
                  className="input"
                  min={0}
                  max={20}
                  value={form.discovery.enrich_top_n}
                  onChange={(e) => updateDiscovery({ enrich_top_n: Number(e.target.value) })}
                />
              </div>
            </div>

            <div className="divider" />

            <h3 className="settings-subtitle"><Gauge size={16} /> 并行任务数</h3>
            <div className="form-grid">
              {(
                [
                  ["download", "下载并发"],
                  ["llm", "翻译 / 审校并发"],
                  ["burn", "内嵌压制并发"],
                  ["extract", "字幕识别并发"],
                ] as ["download" | "llm" | "burn" | "extract", string][]
              ).map(([lane, label]) => (
                <div className="field" key={lane}>
                  <label>{label}</label>
                  <input
                    type="number"
                    className="input"
                    min={1}
                    max={6}
                    value={form.pipeline.concurrency[lane]}
                    onChange={(e) =>
                      updatePipeline({
                        concurrency: {
                          ...form.pipeline.concurrency,
                          [lane]: Math.max(1, Math.min(6, Number(e.target.value) || 1)),
                        },
                      })
                    }
                  />
                </div>
              ))}
            </div>
          </section>

          {/* ------------------------------------------------------------ Subtitle */}
          <section id="subtitle" className="card settings-card">
            <div className="settings-card-head">
              <h2><Type size={19} /> 字幕规范</h2>
              <button className="btn btn-primary" onClick={() => saveSection("subtitle", "字幕规范已保存")} disabled={!!saving}>
                {saving === "subtitle" ? <Spinner size={15} /> : <Save size={15} />} 保存
              </button>
            </div>
            <div className="subtitle-settings-grid">
              <div className="form-grid">
                <div className="field">
                  <label>每行最大宽度（汉字）</label>
                  <input type="number" className="input" min={10} max={30} value={form.subtitle.max_chars_per_line} onChange={(e) => updateSubtitle({ max_chars_per_line: Number(e.target.value) })} />
                </div>
                <div className="field">
                  <label>最多行数</label>
                  <select className="input select" value={form.subtitle.max_lines} onChange={(e) => updateSubtitle({ max_lines: Number(e.target.value) })}>
                    <option value={1}>1 行</option>
                    <option value={2}>2 行（推荐）</option>
                    <option value={3}>3 行</option>
                  </select>
                </div>
                <div className="field">
                  <label>最大阅读速度（字 / 秒）</label>
                  <input type="number" className="input" min={4} max={20} step={0.5} value={form.subtitle.max_cps} onChange={(e) => updateSubtitle({ max_cps: Number(e.target.value) })} />
                </div>
                <div className="field">
                  <label>最短显示时长（秒）</label>
                  <input type="number" className="input" min={0.3} max={3} step={0.1} value={form.subtitle.min_duration} onChange={(e) => updateSubtitle({ min_duration: Number(e.target.value) })} />
                </div>
                <div className="field">
                  <label>烧录字号（1080p 基准） <span className="field-hint">按输出分辨率等比缩放：4K ×2，720p ×0.67，最低 30px</span></label>
                  <input type="number" className="input" min={28} max={96} value={form.subtitle.font_size} onChange={(e) => updateSubtitle({ font_size: Number(e.target.value) })} />
                </div>
                <div className="field">
                  <label>字幕字体</label>
                  <select className="input select" value={form.subtitle.font_family || ""} onChange={(e) => updateSubtitle({ font_family: e.target.value })}>
                    <option value="">自动（{system?.font?.family || "PingFang SC"}）</option>
                    {FONT_OPTIONS.map((f) => <option key={f} value={f}>{f}</option>)}
                  </select>
                </div>
                <div className="field span-2">
                  <label>自定义字体文件 <span className="field-hint">可选，.ttf / .otf / .ttc；填写后优先于上方字体</span></label>
                  <input className="input mono" value={form.subtitle.font_file || ""} onChange={(e) => updateSubtitle({ font_file: e.target.value })} placeholder="/Users/you/Fonts/MyFont.otf" />
                </div>
              </div>
              <div className="subtitle-preview-wrap">
                <div className="subtitle-preview-label">样式预览 <span>1920×1080 等比示意</span></div>
                <div className="subtitle-preview">
                  <div className="subtitle-preview-glow" />
                  <div className="subtitle-preview-title">DEEP OCEAN</div>
                  <div
                    className="subtitle-preview-text"
                    style={{
                      fontSize: `${Math.max(14, form.subtitle.font_size * 0.48)}px`,
                      maxWidth: `${form.subtitle.max_chars_per_line * Math.max(14, form.subtitle.font_size * 0.48)}px`,
                      fontFamily: `'${form.subtitle.font_family || system?.font?.family || "PingFang SC"}', 'PingFang SC', 'Noto Sans CJK SC', sans-serif`,
                      fontWeight: 600,
                    }}
                  >
                    {"在阳光永远照不到的深海里，\n超过 75% 的动物都能自己发光。"}
                  </div>
                </div>
              </div>
            </div>
          </section>

          {/* ------------------------------------------------------------ System */}
          <section id="system" className="card settings-card">
            <div className="settings-card-head">
              <h2><Server size={19} /> 运行环境</h2>
              <button className="btn btn-secondary" onClick={() => { refreshSystem(); toast.push("已刷新运行环境状态", "info"); }}>
                <RefreshCw size={15} /> 刷新
              </button>
            </div>
            <SystemPanel system={system} />
          </section>
        </div>
      </div>
    </div>
  );
}

function SystemPanel({ system }: { system: SystemInfo | null }) {
  if (!system) {
    return <div className="muted">正在读取运行环境…</div>;
  }
  const rows: { icon: any; name: string; value: string; ok: boolean; chip?: string }[] = [
    { icon: Terminal, name: "yt-dlp", value: system.yt_dlp.version, ok: system.yt_dlp.ok, chip: "就绪" },
    { icon: Film, name: "FFmpeg（含 libass）", value: `v${system.ffmpeg.version}`, ok: system.ffmpeg.libass, chip: system.ffmpeg.libass ? "可内嵌" : "缺少 libass" },
    { icon: SlidersHorizontal, name: "FFprobe", value: system.ffprobe.ok ? "可用" : "未找到", ok: system.ffprobe.ok, chip: system.ffprobe.ok ? "就绪" : "缺失" },
    {
      icon: Type,
      name: "中文字体",
      value: system.font.is_pingfang ? `苹方 ${system.font.family}` : system.font.family,
      ok: !!system.font.path,
      chip: system.font.is_pingfang ? "系统苹方" : system.font.bundled ? "内置 Noto" : "系统字体",
    },
    { icon: ScanText, name: "画面字幕 OCR", value: system.extract?.ocr ? system.extract.ocr_engine : "不可用", ok: !!system.extract?.ocr, chip: system.extract?.ocr ? "就绪" : "不可用" },
    {
      icon: AudioLines,
      name: "语音识别 ASR",
      value: system.extract?.asr_local ? "本地 faster-whisper" : system.extract?.asr_api ? "兼容 API" : "未配置",
      ok: !!system.extract?.asr,
      chip: system.extract?.asr ? "就绪" : "待配置",
    },
    { icon: Bot, name: "翻译模型", value: system.llm_configured ? "已配置" : "未配置", ok: system.llm_configured, chip: system.llm_configured ? "可用" : "待配置" },
    { icon: Cookie, name: "YouTube Cookies", value: system.cookies_configured ? "已配置" : "未配置", ok: true, chip: system.cookies_configured ? "已启用" : "未启用" },
  ];
  return (
    <>
      <div className="sys-grid">
        {rows.map((r) => {
          const Icon = r.icon;
          return (
            <div className={`sys-card ${r.ok ? "sys-ok" : "sys-warn"}`} key={r.name}>
              <div className="sys-card-top">
                <div className="sys-icon"><Icon size={17} /></div>
                {r.chip && <Chip tone={r.ok ? "jade" : "gold"}>{r.chip}</Chip>}
              </div>
              <div className="sys-name">{r.name}</div>
              <div className="sys-value">{r.value}</div>
            </div>
          );
        })}
      </div>
      <div className="sys-paths">
        <div><HardDrive size={15} /><span>数据目录</span><code>{system.data_dir}</code></div>
        <div><Cpu size={15} /><span>运行环境</span><code>Python {system.python} · {system.platform}</code></div>
      </div>
    </>
  );
}
