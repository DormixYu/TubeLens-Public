import { useEffect, useState, type ReactNode } from "react";
import { Film, Loader2, X } from "lucide-react";

/** Page title row. Titles only — no eyebrow labels, no explanatory subtitles. */
export function PageHeader({
  title,
  actions,
}: {
  eyebrow?: string;
  title: string;
  subtitle?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="page-header">
      <h1 className="page-title">{title}</h1>
      {actions && <div className="page-actions">{actions}</div>}
    </header>
  );
}

export function Spinner({ size = 16, className = "" }: { size?: number; className?: string }) {
  return <Loader2 size={size} className={`spin ${className}`} />;
}

export function Chip({
  children,
  tone = "neutral",
  className = "",
  title,
}: {
  children: ReactNode;
  tone?: "neutral" | "accent" | "jade" | "gold" | "danger" | "info" | "dark";
  className?: string;
  title?: string;
}) {
  return (
    <span className={`chip chip-${tone} ${className}`} title={title}>
      {children}
    </span>
  );
}

export function ProgressBar({
  value,
  tone = "accent",
  thin = false,
  animated = false,
  indeterminate = false,
}: {
  value: number;
  tone?: "accent" | "jade" | "info" | "gold";
  thin?: boolean;
  animated?: boolean;
  indeterminate?: boolean;
}) {
  return (
    <div
      className={`progress ${thin ? "progress-thin" : ""} ${indeterminate ? "progress-indeterminate" : ""}`}
      role="progressbar"
      aria-valuenow={indeterminate ? undefined : Math.round(value)}
      aria-valuemin={0}
      aria-valuemax={100}
    >
      {indeterminate ? (
        <div className={`progress-fill progress-${tone} progress-sweep`} />
      ) : (
        <div
          className={`progress-fill progress-${tone} ${animated ? "progress-live" : ""}`}
          style={{ width: `${Math.max(0, Math.min(100, value))}%` }}
        />
      )}
    </div>
  );
}

export function Thumb({
  src,
  alt,
  ratio = "16/9",
  className = "",
  duration,
  badge,
}: {
  src?: string | null;
  alt: string;
  ratio?: string;
  className?: string;
  duration?: string | null;
  badge?: ReactNode;
}) {
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    setFailed(false);
  }, [src]);
  return (
    <div className={`thumb ${className}`} style={{ aspectRatio: ratio }}>
      {src && !failed ? (
        <img src={src} alt={alt} loading="lazy" onError={() => setFailed(true)} />
      ) : (
        <div className="thumb-fallback">
          <Film size={24} />
        </div>
      )}
      {badge && <div className="thumb-badge">{badge}</div>}
      {duration && <span className="thumb-duration">{duration}</span>}
    </div>
  );
}

export function Modal({
  open,
  onClose,
  title,
  children,
  footer,
  size = "md",
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  children: ReactNode;
  footer?: ReactNode;
  size?: "sm" | "md" | "lg";
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = prev;
    };
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={`modal modal-${size}`} role="dialog" aria-modal="true" aria-label={title}>
        <div className="modal-head">
          <h2 className="modal-title">{title}</h2>
          <button className="icon-btn" onClick={onClose} aria-label="关闭">
            <X size={17} />
          </button>
        </div>
        <div className="modal-body">{children}</div>
        {footer && <div className="modal-foot">{footer}</div>}
      </div>
    </div>
  );
}

export function EmptyState({
  icon,
  title,
  description,
  actions,
  tone = "paper",
}: {
  icon?: ReactNode;
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
  tone?: "paper" | "jade" | "accent";
}) {
  return (
    <div className={`empty-state empty-${tone}`}>
      <div className="empty-icon">{icon || <Film size={24} />}</div>
      <h3>{title}</h3>
      {description && <div className="empty-desc">{description}</div>}
      {actions && <div className="empty-actions">{actions}</div>}
    </div>
  );
}

export function ScoreRing({ score, size = 120, label = "综合评分" }: { score: number; size?: number; label?: string }) {
  const stroke = size >= 110 ? 8 : 6;
  const radius = (size - stroke) / 2;
  const circ = 2 * Math.PI * radius;
  const offset = circ * (1 - Math.max(0, Math.min(100, score)) / 100);
  const color = score >= 85 ? "var(--jade)" : score >= 70 ? "var(--gold)" : "var(--danger)";
  return (
    <div className="score-ring" style={{ width: size, height: size }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`}>
        <circle cx={size / 2} cy={size / 2} r={radius} fill="none" stroke="rgba(60,60,67,.10)" strokeWidth={stroke} />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={radius}
          fill="none"
          stroke={color}
          strokeWidth={stroke}
          strokeLinecap="round"
          strokeDasharray={circ}
          strokeDashoffset={offset}
          transform={`rotate(-90 ${size / 2} ${size / 2})`}
          style={{ transition: "stroke-dashoffset .8s cubic-bezier(.22,1,.36,1)" }}
        />
      </svg>
      <div className="score-ring-inner">
        <div className="score-num" style={{ color }}>{score}</div>
        <div className="score-label">{label}</div>
      </div>
    </div>
  );
}

export function Toggle({
  checked,
  onChange,
  label,
  ariaLabel,
  disabled = false,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label?: string;
  ariaLabel?: string;
  disabled?: boolean;
}) {
  return (
    <label className={`toggle-wrap ${disabled ? "disabled" : ""}`}>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-label={ariaLabel || label || "切换"}
        className={`toggle ${checked ? "on" : ""}`}
        onClick={() => !disabled && onChange(!checked)}
        disabled={disabled}
      >
        <span className="toggle-knob" />
      </button>
      {label && <span className="toggle-label">{label}</span>}
    </label>
  );
}

export function TagInput({
  value,
  onChange,
  placeholder,
  tone = "neutral",
}: {
  value: string[];
  onChange: (v: string[]) => void;
  placeholder?: string;
  tone?: "neutral" | "accent";
}) {
  const [draft, setDraft] = useState("");
  const add = () => {
    const parts = draft.split(/[,，\n]/).map((s) => s.trim()).filter(Boolean);
    if (!parts.length) return;
    const next = [...value];
    for (const p of parts) if (!next.includes(p)) next.push(p);
    onChange(next.slice(0, 12));
    setDraft("");
  };
  return (
    <div className={`tag-input ${tone === "accent" ? "tag-input-accent" : ""}`}>
      {value.map((tag) => (
        <span key={tag} className="tag-pill">
          {tag}
          <button type="button" onClick={() => onChange(value.filter((v) => v !== tag))} aria-label={`移除 ${tag}`}>
            <X size={12} />
          </button>
        </span>
      ))}
      <input
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === ",") {
            e.preventDefault();
            add();
          } else if (e.key === "Backspace" && !draft && value.length) {
            onChange(value.slice(0, -1));
          }
        }}
        onBlur={add}
        placeholder={value.length ? "继续添加…" : placeholder || "输入后按回车添加"}
      />
    </div>
  );
}
