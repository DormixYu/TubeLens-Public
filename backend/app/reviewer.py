"""Content-aware subtitle review, revision and scoring."""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any

from .llm import LLMClient, LLMError, chat_json
from .subtitle import (
    Cue,
    check_programmatic,
    cues_to_ass,
    cues_to_srt,
    format_srt_time,
    reflow_text,
    to_simplified,
)
from .translator import _analysis_block, _metadata_block, chunk_cues, kb_prompt_block
from .utils import gather_workers, format_duration, now_iso

CATEGORY_LABELS = {
    "timeline": "时间轴",
    "accuracy": "准确性",
    "readability": "易读性",
    "chinese": "中文表达",
    "terminology": "术语",
}
SEVERITY_LABELS = {"critical": "严重", "major": "重要", "minor": "提示"}


_CJK_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")


_NOTE_NAME_RE = re.compile(r"[「『“\"'（(]([^」』”\"'）)]{2,30})[」』”\"'）)]")


def _kb_targets(entry: dict[str, Any]) -> list[str]:
    """Standard translation plus any official name written inside the note."""
    out: list[str] = []
    target = str(entry.get("target") or "").strip()
    if target:
        out.append(target)
    note = str(entry.get("note") or "")
    for m in _NOTE_NAME_RE.finditer(note):
        cand = m.group(1).strip()
        if cand and cand not in out:
            out.append(cand)
    return out


def _normalise(text: str) -> str:
    return re.sub(r"[\s\-_·•.]+", "", text).lower()


def _similar(a: str, b: str) -> float:
    from difflib import SequenceMatcher

    return SequenceMatcher(None, _normalise(a), _normalise(b)).ratio()


def correct_source_with_kb(
    source_cues: list[Cue],
    kb_entries: list[dict[str, Any]] | None,
) -> tuple[list[Cue], list[dict[str, Any]]]:
    """Repair speech-recognition / OCR slips in the source using the knowledge base.

    A word that is only *almost* a knowledge-base term is treated as a recognition
    error and rewritten to the standard spelling.
    """
    names: list[str] = []
    for e in kb_entries or []:
        for n in _kb_names(e):
            if len(n) >= 4 and n not in names:
                names.append(n)
    names.sort(key=len, reverse=True)
    fixes: list[dict[str, Any]] = []
    if not names:
        return source_cues, fixes

    for cue in source_cues:
        text = cue.text or ""
        if not text:
            continue
        for name in names:
            if _text_has(text, name):
                continue
            if _CJK_RE.search(name):
                # CJK terms: slide a window of the same length and repair near-misses.
                width = len(name)
                replaced = False
                for i in range(0, max(0, len(text) - width + 1)):
                    cand = text[i : i + width]
                    if cand != name and _similar(cand, name) >= 0.8:
                        before = cue.text
                        cue.text = text[:i] + name + text[i + width :]
                        fixes.append({
                            "cue_id": cue.index,
                            "category": "terminology",
                            "severity": "major",
                            "problem": f"源字幕疑似识别错误「{cand}」，已按知识库纠正为「{name}」",
                            "suggestion": name,
                            "before": before,
                            "after": cue.text,
                            "status": "fixed",
                            "origin": "programmatic",
                        })
                        replaced = True
                        break
                if replaced:
                    break
                continue
            for token in re.findall(r"[A-Za-z][A-Za-z0-9\-_']{3,}", text):
                if token.lower() == name.lower():
                    continue
                if _similar(token, name) >= 0.84:
                    before = cue.text
                    cue.text = _text_replace(text, token, name)
                    fixes.append({
                        "cue_id": cue.index,
                        "category": "terminology",
                        "severity": "major",
                        "problem": f"源字幕疑似识别错误「{token}」，已按知识库纠正为「{name}」",
                        "suggestion": name,
                        "before": before,
                        "after": cue.text,
                        "status": "fixed",
                        "origin": "programmatic",
                    })
                    text = cue.text
                    break
    return source_cues, fixes


def _kb_names(entry: dict[str, Any]) -> list[str]:
    names = [entry.get("source"), *(entry.get("aliases") or []), *((entry.get("langs") or {}).values())]
    out = []
    for n in names:
        t = str(n or "").strip()
        if len(t) >= 2 and t not in out:
            out.append(t)
    return out


def _text_has(text: str, needle: str) -> bool:
    if not text or not needle:
        return False
    if _CJK_RE.search(needle):
        return needle in text
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(needle)}(?![A-Za-z0-9])", text, flags=re.IGNORECASE) is not None


def _text_replace(text: str, needle: str, replacement: str) -> str:
    if _CJK_RE.search(needle):
        return text.replace(needle, replacement)
    return re.sub(rf"(?<![A-Za-z0-9]){re.escape(needle)}(?![A-Za-z0-9])", replacement, text, flags=re.IGNORECASE)


def check_terminology(
    source_cues: list[Cue],
    final_cues: list[Cue],
    kb_entries: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Verify that every knowledge-base term in the source uses its standard translation.

    Terms left untranslated are replaced automatically; other deviations are reported
    so the reviewer (or the user) can fix them.
    """
    index: list[tuple[str, tuple[str, ...]]] = []
    for e in kb_entries or []:
        targets = tuple(_kb_targets(e))
        if not targets:
            continue
        for name in _kb_names(e):
            index.append((name, targets))
    index.sort(key=lambda x: -len(x[0]))

    issues: list[dict[str, Any]] = []
    hits = 0
    fixed = 0
    for sc, zc in zip(source_cues, final_cues):
        src = sc.text or ""
        zh = zc.text or ""
        seen: set[tuple[str, tuple[str, ...]]] = set()
        for name, targets in index:
            if (name, targets) in seen or not _text_has(src, name):
                continue
            seen.add((name, targets))
            hits += 1
            if any(_text_has(zh, t) for t in targets):
                continue
            target = targets[0]
            problem = f"原文「{name}」应使用知识库标准译名「{target}」"
            if _text_has(zh, name):
                after = _text_replace(zh, name, target)
                if after != zh:
                    before = zc.text
                    zc.text = after
                    fixed += 1
                    issues.append({
                        "cue_id": zc.index,
                        "category": "terminology",
                        "severity": "major",
                        "problem": problem + "（原文未翻译，已自动替换）",
                        "suggestion": target,
                        "before": before,
                        "after": after,
                        "status": "fixed",
                        "origin": "programmatic",
                    })
                    zh = after
                    continue
            issues.append({
                "cue_id": zc.index,
                "category": "terminology",
                "severity": "major",
                "problem": problem,
                "suggestion": target,
                "before": zh,
                "after": None,
                "status": "open",
                "origin": "programmatic",
            })
    stats = {"hits": hits, "issues": len(issues), "fixed": fixed, "open": len(issues) - fixed}
    return issues, stats


@dataclass
class ReviewResult:
    cues: list[Cue]
    review: dict[str, Any]
    report_md: str


def _normalize_category(value: Any) -> str:
    v = str(value or "").strip().lower()
    if v in CATEGORY_LABELS:
        return v
    if "准确" in v or "accura" in v:
        return "accuracy"
    if "易读" in v or "readab" in v:
        return "readability"
    if "时间" in v or "timeline" in v:
        return "timeline"
    if "术语" in v or "term" in v or "知识库" in v:
        return "terminology"
    return "chinese"


def _normalize_severity(value: Any) -> str:
    v = str(value or "").strip().lower()
    if v in SEVERITY_LABELS:
        return v
    if v in ("high", "fatal", "blocker", "高", "严重"):
        return "critical"
    if v in ("medium", "warning", "中", "重要"):
        return "major"
    return "minor"


def _validate_review(data: Any, ids: list[int]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("审校结果必须为 JSON 对象")
    issues_raw = data.get("issues")
    if issues_raw is None:
        issues_raw = []
    if not isinstance(issues_raw, list):
        raise ValueError("issues 字段必须为数组")
    corrected_raw = data.get("corrected")
    if corrected_raw is None:
        corrected_raw = []
    if not isinstance(corrected_raw, list):
        raise ValueError("corrected 字段必须为数组")
    id_set = set(ids)
    corrected: dict[int, str] = {}
    for item in corrected_raw:
        if not isinstance(item, dict):
            continue
        try:
            cid = int(item.get("id"))
        except Exception:
            continue
        text = str(item.get("text") or "").strip()
        if cid in id_set and text:
            corrected[cid] = text

    issues: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in issues_raw:
        if not isinstance(item, dict):
            continue
        try:
            cid = int(item.get("id"))
        except Exception:
            continue
        if cid not in id_set or cid in seen:
            continue
        problem = str(item.get("problem") or "").strip()
        suggestion = str(item.get("suggestion") or item.get("text") or "").strip()
        final_text = corrected.get(cid) or suggestion
        if not problem:
            raise ValueError(f"id {cid} 的 issue 缺少 problem 说明")
        if not final_text:
            raise ValueError(f"id {cid} 的 issue 缺少修订后的 suggestion/corrected 文本")
        corrected[cid] = final_text
        seen.add(cid)
        issues.append({
            "id": cid,
            "category": _normalize_category(item.get("category")),
            "severity": _normalize_severity(item.get("severity")),
            "problem": problem[:400],
            "suggestion": final_text,
        })
    # Only apply corrections for cues that have an issue attached.
    return {
        "issues": issues,
        "corrected": {i["id"]: corrected[i["id"]] for i in issues},
        "batch_summary": str(data.get("review_summary") or "").strip()[:300],
    }


def _review_messages(
    meta: str,
    analysis: dict[str, Any],
    chunk: list[Cue],
    zh_map: dict[int, str],
    prev_cues: list[Cue],
    next_cues: list[Cue],
    sub_cfg: dict[str, Any],
    kb_block: str = "",
) -> list[dict[str, str]]:
    max_chars = int(sub_cfg.get("max_chars_per_line", 18))
    max_lines = int(sub_cfg.get("max_lines", 2))
    system = f"""你是一位严谨的简体中文字幕审校专家。翻译初稿已经完成，请结合全片内容与上下文逐条审校，并给出最终修订。

审校维度：
A. 准确性（accuracy）：漏译、错译、增译、指代/逻辑/因果错误、专有名词或数字错误、术语前后不一致。必须结合全片提要与前后语境判断，不能只看单句。
B. 中文表达（chinese）：翻译腔、英文语序、搭配不当、错别字、标点误用、港台用语或非简体字、语气不自然。应像母语者写的自然、地道的简体中文。
C. 易读性（readability）：单行过长、断句生硬、信息过密或阅读速度过快。可在不损失关键信息的前提下精简措辞、调整断行。
D. 知识库标准译名：若用户消息给出了【知识库标准译名】，译文中的名称、团体名、人名、节目名与术语必须与该标准 target 一致（含官方写法大小写）；不一致的按 accuracy 问题修订。

要求：
- 时间轴由程序单独校验，你不需要也不能修改时间码，只给出文本修订。
- 只对确有问题的条目提出 issue 并修订；没有问题的条目不要为了改而改，不要重写风格，不要改变原意，不要新增原文没有的信息。
- 每条 issue 包含：id（整数）、category（accuracy|chinese|readability）、severity（critical|major|minor）、problem（简短具体的中文说明）、suggestion（修订后的完整译文）。
- corrected 数组必须覆盖 issues 中的所有 id，格式 {{"id":1,"text":"最终修订译文"}}；同一 id 最多一条 issue。
- 修订后的译文仍需遵守字幕规范：简体中文，每条尽量不超过 {max_chars} 个汉字宽、最多 {max_lines} 行，需要分行时用 \\n，避免行首标点，数字保留阿拉伯数字，不加解释或注释。
- 输出 JSON 对象：{{"issues":[...],"corrected":[...],"review_summary":"本批次审校的一句话总结"}}。无需修订时返回 {{"issues":[],"corrected":[],"review_summary":"本批次未发现需要修订的问题"}}。
- 不要输出解释或 Markdown 代码块。"""
    ids = [c.index for c in chunk]
    items = [
        {
            "id": c.index,
            "start": format_srt_time(c.start_ms),
            "end": format_srt_time(c.end_ms),
            "source": c.text,
            "translation": zh_map.get(c.index, ""),
        }
        for c in chunk
    ]
    prev_txt = "\n".join(f"[{c.index}] {c.text} → {zh_map.get(c.index, '')}" for c in prev_cues) or "（无）"
    next_txt = "\n".join(f"[{c.index}] {c.text} → {zh_map.get(c.index, '')}" for c in next_cues) or "（无）"
    kb_section = f"【知识库标准译名（审校依据，必须一致）】\n{kb_block}\n\n" if kb_block else ""
    user = f"""【视频资料】
{meta}

【全片内容提要】
{_analysis_block(analysis)}

{kb_section}【前文语境（仅供理解，不要审校或修改）】
{prev_txt}

【待审校字幕】（id {ids[0]}–{ids[-1]}，共 {len(ids)} 条）
{json.dumps(items, ensure_ascii=False)}

【后文语境（仅供理解，不要审校或修改）】
{next_txt}

请逐条审校这 {len(ids)} 条字幕，输出审校结果 JSON。"""
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


async def _review_chunk_resilient(
    client: LLMClient,
    meta: str,
    analysis: dict[str, Any],
    chunk: list[Cue],
    zh_map: dict[int, str],
    prev_cues: list[Cue],
    next_cues: list[Cue],
    sub_cfg: dict[str, Any],
    depth: int = 0,
    kb_block: str = "",
) -> dict[str, Any]:
    ids = [c.index for c in chunk]
    messages = _review_messages(meta, analysis, chunk, zh_map, prev_cues, next_cues, sub_cfg, kb_block=kb_block)
    try:
        return await chat_json(
            client,
            messages,
            validator=lambda d: _validate_review(d, ids),
            temperature=min(client.temperature, 0.2),
            max_tokens=min(8000, max(1400, 260 + len(chunk) * 170)),
            attempts=3,
            label=f"字幕审校（id {ids[0]}–{ids[-1]}）",
        )
    except LLMError as exc:
        if len(chunk) > 1 and depth < 2 and "不符合要求" in exc.message:
            mid = len(chunk) // 2
            left, right = chunk[:mid], chunk[mid:]
            res_l = await _review_chunk_resilient(
                client, meta, analysis, left, zh_map, prev_cues, right[:2], sub_cfg, depth + 1, kb_block=kb_block
            )
            res_r = await _review_chunk_resilient(
                client, meta, analysis, right, zh_map, left[-3:], next_cues, sub_cfg, depth + 1, kb_block=kb_block
            )
            merged_issues = res_l["issues"] + res_r["issues"]
            merged_corr = {**res_l["corrected"], **res_r["corrected"]}
            return {"issues": merged_issues, "corrected": merged_corr, "batch_summary": ""}
        raise


def _clamp_score(v: float) -> int:
    return int(round(max(0.0, min(100.0, v))))


def _summary_text(total_cues: int, issues: list[dict], overall: int, passed: bool) -> str:
    fixed = [i for i in issues if i["status"] == "fixed"]
    open_ = [i for i in issues if i["status"] == "open"]
    if not issues:
        return (
            f"已结合全片内容逐条审校 {total_cues} 条字幕，未发现需要修订的问题；"
            "时间轴、阅读速度、行宽与简体中文规范检查全部通过。"
        )
    by_cat = {c: 0 for c in ("accuracy", "chinese", "readability")}
    for i in fixed:
        if i["category"] in by_cat:
            by_cat[i["category"]] += 1
    fixed_bits = "、".join(
        f"{CATEGORY_LABELS[c]} {n} 处" for c, n in by_cat.items() if n
    ) or "无"
    verdict = "达到交付标准" if passed else "建议人工复核后再交付"
    tail = (
        f"终稿综合得分 {overall} 分，{verdict}。"
        if not open_
        else f"终稿综合得分 {overall} 分，另有 {len(open_)} 处提示需人工留意，{verdict}。"
    )
    return (
        f"已基于全片内容审校 {total_cues} 条字幕：发现并自动修订 {len(fixed)} 处问题（{fixed_bits}），"
        f"保留 {len(open_)} 处提示。{tail}"
    )


def _build_report_markdown(review: dict[str, Any]) -> str:
    v = review["video"]
    scores = review["scores"]
    stats = review["stats"]
    brief = review.get("content_brief") or {}
    issues = review.get("issues") or []
    lines: list[str] = []
    lines.append(f"# 字幕审校报告 · {v.get('title', '')}")
    lines.append("")
    lines.append(f"- 视频：{v.get('title', '')}（{v.get('channel') or '未知频道'}）")
    lines.append(f"- 链接：{v.get('url', '')}")
    lines.append(f"- 源字幕：{review.get('source', {}).get('language', '未知')} · {review.get('source', {}).get('kind', '未知')}")
    lines.append(f"- 审校模型：{review.get('model', '')}")
    lines.append(f"- 审校时间：{review.get('reviewed_at', '')}")
    lines.append(f"- 综合评分：**{review['overall_score']} / 100**（{'通过' if review['passed'] else '建议人工复核'}）")
    lines.append("")
    lines.append("## 一、审校结论")
    lines.append("")
    lines.append(review["summary"])
    lines.append("")
    lines.append("| 维度 | 得分 | 说明 |")
    lines.append("| --- | ---: | --- |")
    notes = {
        "timeline": f"{stats['cues']} 条字幕，时间重叠 {review['checks']['timeline']['overlaps']} 处，过短 {review['checks']['timeline']['short_cues']} 条",
        "accuracy": f"共发现 {stats['llm_issues_found']} 处可优化译文，已修订 {stats['llm_issues_fixed']} 处",
        "readability": f"最大阅读速度 {review['checks']['readability']['max_cps']} 字/秒，最长行 {review['checks']['readability']['max_line_chars']} 字",
        "chinese": f"简体规范检查 {'通过' if review['checks']['simplified']['traditional_cues'] == 0 else '发现繁体字形'}",
    }
    for key in ("timeline", "accuracy", "readability", "chinese"):
        lines.append(f"| {CATEGORY_LABELS[key]} | {scores[key]} | {notes[key]} |")
    lines.append("")
    lines.append("## 二、全片内容提要（审校依据）")
    lines.append("")
    lines.append(brief.get("summary", "（无）"))
    lines.append("")
    if brief.get("tone") or brief.get("domain"):
        lines.append(f"- 语气与风格：{brief.get('tone', '') or '—'}")
        lines.append(f"- 领域：{brief.get('domain', '') or '—'}")
    if brief.get("translation_notes"):
        lines.append(f"- 翻译注意事项：{brief.get('translation_notes')}")
    glossary = brief.get("glossary") or []
    if glossary:
        lines.append("")
        lines.append("### 术语表")
        lines.append("")
        lines.append("| 原文 | 译法 | 说明 |")
        lines.append("| --- | --- | --- |")
        for g in glossary:
            lines.append(f"| {g.get('source', '')} | {g.get('target', '')} | {g.get('note', '')} |")
    lines.append("")
    lines.append("## 三、已自动修订的问题")
    lines.append("")
    fixed = [i for i in issues if i["status"] == "fixed"]
    if not fixed:
        lines.append("无。")
    else:
        for i in fixed:
            cat = CATEGORY_LABELS.get(i["category"], i["category"])
            lines.append(f"### #{i['cue_id']} · {cat} · {SEVERITY_LABELS.get(i['severity'], i['severity'])}")
            lines.append("")
            if i.get("source"):
                lines.append(f"- 原文：{i['source']}")
            if i.get("before"):
                lines.append(f"- 初稿：{i['before']}")
            if i.get("after"):
                lines.append(f"- 修订：{i['after']}")
            lines.append(f"- 说明：{i['problem']}")
            lines.append("")
    lines.append("## 四、需人工留意的提示")
    lines.append("")
    open_issues = [i for i in issues if i["status"] == "open"]
    if not open_issues:
        lines.append("无。")
    else:
        for i in open_issues:
            cat = CATEGORY_LABELS.get(i["category"], i["category"])
            cid = f"#{i['cue_id']}" if i.get("cue_id") else "全片"
            lines.append(f"- **{cid} · {cat} · {SEVERITY_LABELS.get(i['severity'], i['severity'])}**：{i['problem']}")
    lines.append("")
    lines.append("## 五、程序校验明细")
    lines.append("")
    chk = review["checks"]
    lines.append(f"- 时间轴：共 {chk['timeline']['cues']} 条；时间码不一致 {chk['timeline']['timing_mismatch']} 条；重叠 {chk['timeline']['overlaps']} 处；过短 {chk['timeline']['short_cues']} 条。")
    lines.append(f"- 易读性：最大阅读速度 {chk['readability']['max_cps']} 字/秒（上限 {chk['readability']['cps_limit']}）；最长行 {chk['readability']['max_line_chars']} 字（上限 {chk['readability']['line_limit']}）；超长行 {chk['readability']['long_lines']} 条；超行数 {chk['readability']['too_many_lines']} 条。")
    lines.append(f"- 简体规范：含非简体字形字幕 {chk['simplified']['traditional_cues']} 条。")
    lines.append(f"- 数字核对：源文数字疑似未保留 {chk['numbers']['missing_numbers']} 条（提示项，可能存在合理改写）。")
    lines.append("")
    lines.append("## 六、方法与边界")
    lines.append("")
    lines.append(review.get("limitations", ""))
    lines.append("")
    lines.append("> 本报告由 TubeLens 自动生成，仅作为字幕交付前的质量参考；涉及专有名词、文化语境或时间轴异常的内容，建议结合原片人工复核。")
    lines.append("")
    return "\n".join(lines)


async def review_subtitles(
    client: LLMClient,
    video: dict[str, Any],
    topic_brief: str,
    analysis: dict[str, Any],
    source_cues: list[Cue],
    translated_cues: list[Cue],
    subtitle_settings: dict[str, Any],
    *,
    source_language: str = "",
    source_kind: str = "",
    source_file: str = "",
    progress_cb=None,
    hints: list[str] | None = None,
    kb_entries: list[dict[str, Any]] | None = None,
) -> ReviewResult:
    if len(source_cues) != len(translated_cues):
        raise ValueError("源字幕与译文字幕条数不一致，无法审校。")
    max_chars = int(subtitle_settings.get("max_chars_per_line", 18))
    max_lines = int(subtitle_settings.get("max_lines", 2))
    meta = _metadata_block(video, topic_brief, hints)
    kb_block = kb_prompt_block(kb_entries)
    if source_kind == "fusion":
        extraction = (video.get("manifest") or {}).get("extraction") or {}
        subtitle_settings = {**subtitle_settings, "graphics": extraction.get("graphics", [])}
    zh_map = {c.index: c.text for c in translated_cues}
    before_map = dict(zh_map)

    async def report(pct: float, msg: str) -> None:
        if progress_cb:
            res = progress_cb(pct, msg)
            if asyncio.iscoroutine(res):
                await res

    await report(4, "按全片语境分批审校译文…")
    chunks = chunk_cues(source_cues, max_cues=22, max_chars=1500)
    sem = asyncio.Semaphore(3)
    done = 0
    lock = asyncio.Lock()
    batch_results: list[dict[str, Any]] = []

    async def run_chunk(idx: int) -> None:
        nonlocal done
        chunk = chunks[idx]
        start = chunk[0].index - 1
        prev_cues = source_cues[max(0, start - 2):start]
        end = chunk[-1].index
        next_cues = source_cues[end:end + 2]
        async with sem:
            part = await _review_chunk_resilient(
                client, meta, analysis, chunk, zh_map, prev_cues, next_cues, subtitle_settings, kb_block=kb_block
            )
        async with lock:
            batch_results.append(part)
            done += 1
            await report(4 + 76 * done / max(1, len(chunks)), f"审校并修订 {done}/{len(chunks)} 批…")

    await gather_workers(*(run_chunk(i) for i in range(len(chunks))))

    llm_issues: list[dict[str, Any]] = []
    final_texts: dict[int, str] = dict(zh_map)
    for part in batch_results:
        for it in part["issues"]:
            cid = it["id"]
            before = before_map.get(cid, "")
            after = reflow_text(to_simplified(part["corrected"][cid]), max_chars=max_chars, max_lines=max_lines)
            status = "fixed" if after.strip() != before.strip() else "open"
            if status == "fixed":
                final_texts[cid] = after
            llm_issues.append({
                "cue_id": cid,
                "category": it["category"],
                "severity": it["severity"],
                "problem": it["problem"],
                "before": before,
                "after": after if status == "fixed" else None,
                "suggestion": after,
                "status": status,
                "origin": "llm",
            })

    final_cues = [
        Cue(index=c.index, start_ms=c.start_ms, end_ms=c.end_ms, text=final_texts[c.index])
        for c in translated_cues
    ]

    await report(86, "程序校验时间轴、行宽、阅读速度与简体规范…")
    prog_issues, prog_stats = check_programmatic(source_cues, final_cues, subtitle_settings, source_kind=source_kind)

    # Apply safe programmatic auto-fixes (simplified conversion) and record them.
    before_final = {c.index: c.text for c in final_cues}
    for c in final_cues:
        fixed_text = reflow_text(to_simplified(c.text), max_chars=max_chars, max_lines=max_lines)
        if fixed_text != c.text:
            c.text = fixed_text
    prog_issues_final: list[dict[str, Any]] = []
    auto_fixed_prog = 0
    for pi in prog_issues:
        cid = pi.get("cue_id")
        if cid and pi["category"] == "chinese" and pi.get("suggestion"):
            idx = cid - 1
            if 0 <= idx < len(final_cues):
                after = final_cues[idx].text
                before = before_final.get(cid, "")
                if after != before:
                    auto_fixed_prog += 1
                    prog_issues_final.append({
                        **pi,
                        "before": before,
                        "after": after,
                        "status": "fixed",
                        "origin": "programmatic",
                    })
                    continue
        prog_issues_final.append({
            **pi,
            "before": final_texts.get(cid, "") if cid else None,
            "after": None,
            "suggestion": pi.get("suggestion"),
            "status": "open",
            "origin": "programmatic",
        })

    # Recompute programmatic checks on the true final text.
    prog_issues_check, prog_stats = check_programmatic(source_cues, final_cues, subtitle_settings, source_kind=source_kind)

    # Repair recognition slips in the source, then verify the standard translations.
    source_cues, src_fixes = correct_source_with_kb(source_cues, kb_entries)
    prog_issues_final.extend(src_fixes)
    term_issues, term_stats = check_terminology(source_cues, final_cues, kb_entries)
    term_stats["source_fixed"] = len(src_fixes)
    prog_issues_final.extend(term_issues)

    # Deduplicate: skip open programmatic duplicates of open LLM issues on the same cue/category.
    open_llm_pairs = {(i["cue_id"], i["category"]) for i in llm_issues if i["status"] == "open"}
    for pi in prog_issues_final:
        if pi["status"] == "open" and (pi.get("cue_id"), pi["category"]) in open_llm_pairs:
            continue
        llm_issues.append(pi)

    # Sort and assign ids; build per-cue issue references.
    llm_issues.sort(key=lambda i: (i.get("cue_id") is None, i.get("cue_id") or 0, 0 if i["status"] == "fixed" else 1))
    issues: list[dict[str, Any]] = []
    cue_issue_ids: dict[int, list[int]] = {}
    for n, it in enumerate(llm_issues, start=1):
        cid = it.get("cue_id")
        src_text = source_cues[cid - 1].text if cid and 0 < cid <= len(source_cues) else None
        start = format_srt_time(source_cues[cid - 1].start_ms) if cid and 0 < cid <= len(source_cues) else None
        end = format_srt_time(source_cues[cid - 1].end_ms) if cid and 0 < cid <= len(source_cues) else None
        issue = {
            "id": n,
            "cue_id": cid,
            "start": start,
            "end": end,
            "category": it["category"],
            "severity": it["severity"],
            "problem": it["problem"],
            "source": src_text,
            "before": it.get("before"),
            "after": it.get("after"),
            "suggestion": it.get("suggestion"),
            "status": it["status"],
            "origin": it["origin"],
        }
        issues.append(issue)
        if cid:
            cue_issue_ids.setdefault(cid, []).append(n)

    # ------------------------------------------------------------------
    # Scores
    # ------------------------------------------------------------------
    fixed_llm = [i for i in issues if i["origin"] == "llm" and i["status"] == "fixed"]
    open_llm = [i for i in issues if i["origin"] == "llm" and i["status"] == "open"]
    open_prog = [i for i in issues if i["origin"] == "programmatic" and i["status"] == "open"]
    fixed_prog = [i for i in issues if i["origin"] == "programmatic" and i["status"] == "fixed"]

    def count(items, category, severity=None):
        return sum(
            1 for i in items
            if i["category"] == category and (severity is None or i["severity"] == severity)
        )

    timeline_penalty = (
        15 * prog_stats["timing_mismatch"]
        + 8 * prog_stats["overlaps"]
        + 4 * prog_stats["short_cues"]
        + 30 * count(open_llm + open_prog, "timeline", "critical")
    )
    timeline_score = _clamp_score(100 - timeline_penalty)

    # Auto-fixed issues cost far less than open ones: the score measures the
    # quality of the delivered subtitle, and a problem the reviewer already
    # corrected is residual risk, not a defect left in the final text.
    acc_penalty = (
        0.6 * count(fixed_llm, "accuracy")
        + 1.2 * count(fixed_llm, "accuracy", "major")
        + 2.5 * count(fixed_llm, "accuracy", "critical")
        + 1.0 * count(fixed_prog, "accuracy")
        + 9.0 * count(open_llm, "accuracy")
        + 6.0 * count(open_prog, "accuracy")
    )
    acc_penalty = min(acc_penalty, 40.0)
    accuracy_score = _clamp_score(100 - acc_penalty)

    read_penalty = (
        0.5 * count(fixed_llm, "readability")
        + 5.0 * count(open_llm, "readability")
        + 4.5 * prog_stats["long_lines"]
        + 4.5 * prog_stats["too_many_lines"]
        + 3.0 * prog_stats["fast_cues"]
        + 2.0 * count(fixed_prog, "readability")
    )
    read_penalty = min(read_penalty, 40.0)
    readability_score = _clamp_score(100 - read_penalty)

    chinese_penalty = (
        0.5 * count(fixed_llm, "chinese")
        + 1.0 * count(fixed_llm, "chinese", "major")
        + 2.0 * count(fixed_llm, "chinese", "critical")
        + 8.0 * count(open_llm, "chinese")
        + 1.0 * count(fixed_prog, "chinese")
        + 5.0 * count(open_prog, "chinese")
    )
    chinese_penalty = min(chinese_penalty, 40.0)
    chinese_score = _clamp_score(100 - chinese_penalty)

    overall = _clamp_score(
        timeline_score * 0.25 + accuracy_score * 0.35 + readability_score * 0.20 + chinese_score * 0.20
    )
    blocking_open = any(
        i["status"] == "open" and i["severity"] in ("critical", "major") for i in issues
    )
    passed = overall >= 85 and not blocking_open and prog_stats["timing_mismatch"] == 0

    # Recompute final programmatic stats after any auto-fixes for checks section.
    _, prog_stats = check_programmatic(source_cues, final_cues, subtitle_settings, source_kind=source_kind)
    total_cues = len(final_cues)
    summary = _summary_text(total_cues, issues, overall, passed)

    review: dict[str, Any] = {
        "version": 1,
        "reviewed_at": now_iso(),
        "video": {
            "video_id": video.get("video_id"),
            "title": video.get("title"),
            "channel": video.get("channel"),
            "duration": video.get("duration"),
            "duration_label": format_duration(video.get("duration")),
            "url": video.get("url"),
            "topic_name": video.get("topic_name"),
        },
        "source": {
            "language": source_language or video.get("source_lang") or "未知",
            "kind": source_kind or video.get("source_subtitle_kind") or "未知",
            "file": source_file or video.get("source_subtitle") or "",
        },
        "model": client.model,
        "content_brief": analysis,
        "summary": summary,
        "overall_score": overall,
        "passed": passed,
        "scores": {
            "timeline": timeline_score,
            "accuracy": accuracy_score,
            "readability": readability_score,
            "chinese": chinese_score,
        },
        "stats": {
            "cues": total_cues,
            "llm_issues_found": len(fixed_llm) + len(open_llm),
            "llm_issues_fixed": len(fixed_llm),
            "llm_issues_open": len(open_llm),
            "programmatic_open": len(open_prog),
            "programmatic_fixed": len(fixed_prog),
            "issues_total": len(issues),
            "issues_fixed": len(fixed_llm) + len(fixed_prog),
            "issues_open": len(open_llm) + len(open_prog),
            "review_batches": len(chunks),
        },
        "issues": issues,
        "checks": {
            "timeline": {
                "cues": total_cues,
                "timing_mismatch": prog_stats["timing_mismatch"],
                "overlaps": prog_stats["overlaps"],
                "short_cues": prog_stats["short_cues"],
                "min_duration_s": float(subtitle_settings.get("min_duration", 0.8)),
            },
            "readability": {
                "max_cps": prog_stats["max_cps_actual"],
                "cps_limit": float(subtitle_settings.get("max_cps", 9.0)),
                "long_lines": prog_stats["long_lines"],
                "too_many_lines": prog_stats["too_many_lines"],
                "max_line_chars": prog_stats["max_line_chars"],
                "line_limit": max_chars,
                "max_lines": max_lines,
                "avg_chars_per_line": prog_stats["avg_chars_per_line"],
            },
            "simplified": {"traditional_cues": prog_stats["traditional_cues"]},
            "numbers": {"missing_numbers": prog_stats["missing_numbers"]},
            "terminology": term_stats,
        },
        "cues": [
            {
                "id": c.index,
                "start_ms": c.start_ms,
                "end_ms": c.end_ms,
                "start": format_srt_time(c.start_ms),
                "end": format_srt_time(c.end_ms),
                "source": source_cues[i].text,
                "translation": c.text,
                "issue_ids": cue_issue_ids.get(c.index, []),
            }
            for i, c in enumerate(final_cues)
        ],
        "limitations": (
            "审校基于源字幕文本（上传者字幕、YouTube 自动字幕、内嵌软字幕、画面 OCR 或语音识别结果）、视频标题与简介以及全片上下文，"
            "由语言模型逐条比对修订；时间轴、行宽、阅读速度（CPS）、简体字形与数字保留由程序规则校验。"
            "若源字幕来自画面 OCR 或语音识别，可能有个别识别错字或时间轴偏差；审校未对音轨做二次听写复核，专有名词与时间轴异常仍建议结合原片人工确认。"
        ),
    }
    report_md = _build_report_markdown(review)
    await report(96, "生成审校报告…")
    return ReviewResult(cues=final_cues, review=review, report_md=report_md)


def render_srt_and_ass(
    cues: list[Cue],
    subtitle_settings: dict[str, Any],
    font_name: str,
    video_width: int | None = None,
    video_height: int | None = None,
    layout: dict[str, Any] | None = None,
    positions: dict[int, dict[str, float]] | None = None,
) -> tuple[str, str]:
    srt = cues_to_srt(cues)
    ass = cues_to_ass(
        cues,
        font_name=font_name,
        font_size=int(subtitle_settings.get("font_size", 52)),
        video_width=video_width,
        video_height=video_height,
        layout=layout,
        positions=positions,
    )
    return srt, ass
