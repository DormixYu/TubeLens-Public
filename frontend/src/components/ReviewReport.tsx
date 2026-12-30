import { useMemo, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  CircleAlert,
  Clock3,
  FileText,
  Gauge,
  Info,
  Languages,
  ListFilter,
  Quote,
  ShieldCheck,
  Sparkles,
  Type,
} from "lucide-react";
import type { Issue, Review } from "../types";
import { CATEGORY_LABELS, SEVERITY_LABELS, sourceKindLabel } from "../utils";
import { Chip, ScoreRing } from "./ui";

const DIMENSIONS: { key: "timeline" | "accuracy" | "readability" | "chinese"; label: string; icon: any; desc: string }[] = [
  { key: "timeline", label: "时间轴", icon: Clock3, desc: "逐条比对时间码，检测重叠、过短与阅读节奏" },
  { key: "accuracy", label: "准确性", icon: ShieldCheck, desc: "结合全片提要与上下文，检查漏译、错译与数字" },
  { key: "readability", label: "易读性", icon: Gauge, desc: "行宽、行数、阅读速度（CPS）与断句" },
  { key: "chinese", label: "中文表达", icon: Languages, desc: "简体规范、语法、翻译腔与港台用语" },
];

function ScoreBar({ value, tone }: { value: number; tone: string }) {
  return (
    <div className="score-bar">
      <div className="score-bar-track">
        <div className={`score-bar-fill score-bar-${tone}`} style={{ width: `${Math.max(0, Math.min(100, value))}%` }} />
      </div>
    </div>
  );
}

function IssueCard({ issue }: { issue: Issue }) {
  const [expanded, setExpanded] = useState(false);
  const cat = issue.category;
  const longText = (issue.before || "").length + (issue.after || "").length > 120;
  return (
    <article className={`issue-card issue-${issue.status} issue-cat-${cat}`}>
      <div className="issue-head">
        <div className="issue-id">
          {issue.cue_id ? (
            <>
              <span className="issue-cue">#{issue.cue_id}</span>
              {issue.start && <span className="mono issue-time">{issue.start.replace(",", ".")}</span>}
            </>
          ) : (
            <span className="issue-cue">全片</span>
          )}
        </div>
        <div className="issue-tags">
          <Chip tone={cat === "accuracy" ? "accent" : cat === "terminology" ? "danger" : cat === "timeline" ? "info" : cat === "readability" ? "gold" : "jade"}>
            {CATEGORY_LABELS[cat] || cat}
          </Chip>
          <Chip tone={issue.severity === "minor" ? "neutral" : issue.severity === "major" ? "gold" : "danger"}>
            {SEVERITY_LABELS[issue.severity] || issue.severity}
          </Chip>
          <Chip tone={issue.status === "fixed" ? "jade" : "gold"}>
            {issue.status === "fixed" ? "已自动修正" : "待人工留意"}
          </Chip>
          <span className="issue-origin">{issue.origin === "llm" ? "语言模型审校" : "程序规则校验"}</span>
        </div>
      </div>
      <div className="issue-problem">
        <CircleAlert size={15} />
        <span>{issue.problem}</span>
      </div>
      {issue.origin === "llm" && (
        <div className="issue-diff">
          {issue.source && (
            <div className="diff-block diff-source">
              <div className="diff-label">原文</div>
              <div className="diff-text">{issue.source}</div>
            </div>
          )}
          {issue.before && (
            <div className="diff-block diff-before">
              <div className="diff-label">{issue.status === "fixed" ? "翻译初稿" : "当前译文"}</div>
              <div className={`diff-text ${expanded ? "" : "clamp-2"}`}>{issue.before}</div>
            </div>
          )}
          {issue.status === "fixed" && issue.after && (
            <div className="diff-block diff-after">
              <div className="diff-label">审校修订</div>
              <div className={`diff-text ${expanded ? "" : "clamp-2"}`}>{issue.after}</div>
            </div>
          )}
        </div>
      )}
      {issue.origin === "programmatic" && issue.status === "fixed" && issue.after && (
        <div className="issue-diff">
          {issue.before && (
            <div className="diff-block diff-before">
              <div className="diff-label">修正前</div>
              <div className="diff-text">{issue.before}</div>
            </div>
          )}
          <div className="diff-block diff-after">
            <div className="diff-label">修正后</div>
            <div className="diff-text">{issue.after}</div>
          </div>
        </div>
      )}
      {issue.origin === "programmatic" && issue.status === "open" && issue.suggestion && (
        <div className="issue-diff">
          <div className="diff-block diff-after">
            <div className="diff-label">建议改为</div>
            <div className="diff-text">{issue.suggestion}</div>
          </div>
        </div>
      )}
      {longText && (
        <button className="text-btn issue-expand" onClick={() => setExpanded((v) => !v)}>
          {expanded ? "收起内容" : "展开完整对照"}
        </button>
      )}
    </article>
  );
}

export function ReviewReport({ review }: { review: Review }) {
  const [statusFilter, setStatusFilter] = useState<"all" | "fixed" | "open">("all");
  const [catFilter, setCatFilter] = useState<string>("all");
  const issues = review.issues || [];
  const fixedCount = issues.filter((i) => i.status === "fixed").length;
  const openCount = issues.filter((i) => i.status === "open").length;

  const filtered = useMemo(() => {
    return issues.filter((i) => {
      if (statusFilter !== "all" && i.status !== statusFilter) return false;
      if (catFilter !== "all" && i.category !== catFilter) return false;
      return true;
    });
  }, [issues, statusFilter, catFilter]);

  const chk = review.checks;
  const brief = review.content_brief || ({} as Review["content_brief"]);
  const scoreTone = review.overall_score >= 85 ? "jade" : review.overall_score >= 70 ? "gold" : "accent";

  return (
    <div className="review-report">
      <section className={`review-hero card review-hero-${scoreTone}`}>
        <div className="review-hero-score">
          <ScoreRing score={review.overall_score} size={148} />
          <div className="review-verdict">
            {review.passed ? (
              <Chip tone="jade"><CheckCircle2 size={13} /> 达到交付标准</Chip>
            ) : (
              <Chip tone="gold"><AlertTriangle size={13} /> 建议人工复核</Chip>
            )}
            <div className="review-meta-line">
              <span>模型 {review.model}</span>
              <span>·</span>
              <span>{review.stats.cues} 条字幕</span>
            </div>
          </div>
        </div>
        <div className="review-hero-main">
          <div className="review-summary-label"><Sparkles size={14} /> 审校结论</div>
          <p className="review-summary">{review.summary}</p>
          <div className="review-dims">
            {DIMENSIONS.map((d) => {
              const Icon = d.icon;
              const val = review.scores[d.key];
              const tone = val >= 90 ? "jade" : val >= 75 ? "gold" : "accent";
              return (
                <div className="dim-card" key={d.key} title={d.desc}>
                  <div className="dim-top">
                    <span className="dim-name"><Icon size={15} /> {d.label}</span>
                    <span className={`dim-score dim-${tone}`}>{val}</span>
                  </div>
                  <ScoreBar value={val} tone={tone} />
                </div>
              );
            })}
          </div>
        </div>
      </section>

      <section className="stat-line">
        <div className="stat-item stat-item-primary">
          <span className="stat-item-label">待人工留意</span>
          <strong className={review.stats.issues_open ? "txt-gold" : ""}>{review.stats.issues_open}<small> 处</small></strong>
        </div>
        <div className="stat-item">
          <span className="stat-item-label">已自动修订</span>
          <strong className="txt-jade">{review.stats.issues_fixed}<small> 处</small></strong>
        </div>
        <div className="stat-item">
          <span className="stat-item-label">发现可优化</span>
          <strong>{review.stats.llm_issues_found}<small> 处</small></strong>
        </div>
        <div className="stat-item">
          <span className="stat-item-label">审校字幕</span>
          <strong>{review.stats.cues}<small> 条</small></strong>
        </div>
        <div className="stat-item">
          <span className="stat-item-label">审校批次</span>
          <strong>{review.stats.review_batches}<small> 批</small></strong>
        </div>
      </section>

      <div className="review-grid">
        <section className="card review-card">
          <div className="card-head">
            <div className="card-title"><BookOpen size={17} /> 全片内容提要 <span className="card-title-sub">审校依据</span></div>
          </div>
          <div className="brief-body">
            <p className="brief-summary">{brief.summary}</p>
            <div className="brief-tags">
              {(brief.topics || []).map((t) => <span key={t} className="meta-text">{t}</span>)}
            </div>
            <dl className="brief-meta">
              {brief.tone && (
                <div><dt>语气与风格</dt><dd>{brief.tone}</dd></div>
              )}
              {brief.domain && (
                <div><dt>所属领域</dt><dd>{brief.domain}</dd></div>
              )}
              {brief.translation_notes && (
                <div><dt>翻译注意事项</dt><dd>{brief.translation_notes}</dd></div>
              )}
              {brief.speaker_notes && (
                <div><dt>说话人 / 视角</dt><dd>{brief.speaker_notes}</dd></div>
              )}
            </dl>
          </div>
          {brief.glossary && brief.glossary.length > 0 && (
            <div className="glossary">
              <div className="glossary-title"><Quote size={14} /> 术语表</div>
              <div className="glossary-list">
                {brief.glossary.map((g) => (
                  <div className="glossary-row" key={g.source}>
                    <span className="glossary-src">{g.source}</span>
                    <span className="glossary-arrow">→</span>
                    <span className="glossary-tgt">{g.target}</span>
                    {g.note && <span className="glossary-note">{g.note}</span>}
                  </div>
                ))}
              </div>
            </div>
          )}
        </section>

        <section className="card review-card">
          <div className="card-head">
            <div className="card-title"><ListFilter size={17} /> 程序校验明细</div>
          </div>
          <div className="checks-grid">
            <div className={`check-tile ${chk.timeline.overlaps || chk.timeline.timing_mismatch || chk.timeline.short_cues ? "check-warn" : "check-ok"}`}>
              <div className="check-head"><Clock3 size={15} /> 时间轴</div>
              <div className="check-main">
                {chk.timeline.overlaps || chk.timeline.timing_mismatch || chk.timeline.short_cues ? (
                  <><AlertTriangle size={15} /> 有 {chk.timeline.overlaps + chk.timeline.timing_mismatch + chk.timeline.short_cues} 项提示</>
                ) : (
                  <><CheckCircle2 size={15} /> 全部对齐</>
                )}
              </div>
              <ul className="check-list">
                <li>时间码与源字幕一致：<b>{chk.timeline.cues - chk.timeline.timing_mismatch}/{chk.timeline.cues}</b></li>
                <li>时间重叠：<b>{chk.timeline.overlaps}</b> 处 · 过短：<b>{chk.timeline.short_cues}</b> 条</li>
                <li>最短显示时长阈值：<b>{chk.timeline.min_duration_s}s</b></li>
              </ul>
            </div>
            <div className={`check-tile ${chk.readability.long_lines || chk.readability.too_many_lines || chk.readability.max_cps > chk.readability.cps_limit ? "check-warn" : "check-ok"}`}>
              <div className="check-head"><Gauge size={15} /> 易读性</div>
              <div className="check-main">
                {chk.readability.long_lines || chk.readability.too_many_lines || chk.readability.max_cps > chk.readability.cps_limit ? (
                  <><AlertTriangle size={15} /> 有超限项</>
                ) : (
                  <><CheckCircle2 size={15} /> 全部达标</>
                )}
              </div>
              <ul className="check-list">
                <li>最长行：<b>{chk.readability.max_line_chars}</b> 字宽（上限 {chk.readability.line_limit}）</li>
                <li>最大阅读速度：<b>{chk.readability.max_cps}</b> 字/秒（上限 {chk.readability.cps_limit}）</li>
                <li>超长行 <b>{chk.readability.long_lines}</b> · 超行数 <b>{chk.readability.too_many_lines}</b></li>
              </ul>
            </div>
            <div className={`check-tile ${chk.simplified.traditional_cues ? "check-warn" : "check-ok"}`}>
              <div className="check-head"><Type size={15} /> 简体规范</div>
              <div className="check-main">
                {chk.simplified.traditional_cues ? (
                  <><AlertTriangle size={15} /> 含非简体字形</>
                ) : (
                  <><CheckCircle2 size={15} /> 全部为简体</>
                )}
              </div>
              <ul className="check-list">
                <li>含繁体 / 异体字形字幕：<b>{chk.simplified.traditional_cues}</b> 条</li>
                <li>行宽配置：<b>{chk.readability.line_limit}</b> 字 / 最多 <b>{chk.readability.max_lines}</b> 行</li>
                <li>平均行长：<b>{chk.readability.avg_chars_per_line}</b> 字</li>
              </ul>
            </div>
            <div className={`check-tile ${chk.numbers.missing_numbers ? "check-warn" : "check-ok"}`}>
              <div className="check-head"><FileText size={15} /> 数字核对</div>
              <div className="check-main">
                {chk.numbers.missing_numbers ? (
                  <><AlertTriangle size={15} /> {chk.numbers.missing_numbers} 条待确认</>
                ) : (
                  <><CheckCircle2 size={15} /> 未发现遗漏</>
                )}
              </div>
              <ul className="check-list">
                <li>源文数字疑似未保留：<b>{chk.numbers.missing_numbers}</b> 条</li>
                <li>提示项可能存在合理改写（如 1990s → 20 世纪 90 年代）</li>
                <li>源字幕：{review.source.language} · {sourceKindLabel(review.source.kind)}</li>
              </ul>
            </div>
          </div>
        </section>
      </div>

      <section className="issues-section">
        <div className="issues-head">
          <div>
            <h3 className="section-heading"><ShieldCheck size={18} /> 问题清单</h3>

          </div>
          <div className="issues-filters">
            <div className="segmented">
              {(
                [
                  ["all", `全部 ${issues.length}`],
                  ["fixed", `已修正 ${fixedCount}`],
                  ["open", `待留意 ${openCount}`],
                ] as ["all" | "fixed" | "open", string][]
              ).map(([k, label]) => (
                <button key={k} className={statusFilter === k ? "active" : ""} onClick={() => setStatusFilter(k)}>
                  {label}
                </button>
              ))}
            </div>
            <select className="select select-sm" value={catFilter} onChange={(e) => setCatFilter(e.target.value)} aria-label="按维度筛选">
              <option value="all">全部维度</option>
              <option value="accuracy">准确性</option>
              <option value="chinese">中文表达</option>
              <option value="readability">易读性</option>
              <option value="timeline">时间轴</option>
              <option value="terminology">术语</option>
            </select>
          </div>
        </div>

        {issues.length === 0 ? (
          <div className="issues-empty">
            <CheckCircle2 size={26} />
            <div>
              <strong>未发现需要修订的问题</strong>
              <span>全片 {review.stats.cues} 条字幕通过语言模型审校与程序规则校验。</span>
            </div>
          </div>
        ) : filtered.length === 0 ? (
          <div className="issues-empty issues-empty-soft">
            <Info size={22} />
            <div><strong>当前筛选下没有问题</strong><span>切换状态或维度查看其他条目。</span></div>
          </div>
        ) : (
          <div className="issues-list">
            {filtered.map((issue) => <IssueCard key={issue.id} issue={issue} />)}
          </div>
        )}
      </section>

      <div className="review-limitation">
        <Info size={15} />
        <div>
          <strong>方法与边界：</strong>{review.limitations}
        </div>
      </div>
    </div>
  );
}
