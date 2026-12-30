"""Content-aware subtitle translation powered by an OpenAI-compatible LLM."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

from .llm import LLMClient, LLMError, chat_json
from .subtitle import Cue, reflow_text, to_simplified
from .utils import gather_workers, format_duration

MAX_ANALYSIS_CHARS = 18000
CHUNK_MAX_CUES = 20
CHUNK_MAX_CHARS = 1300


@dataclass
class TranslationResult:
    cues: list[Cue]
    analysis: dict[str, Any]
    raw_translations: dict[int, str]
    model: str
    chunk_count: int


def _metadata_block(video: dict[str, Any], topic_brief: str = "", hints: list[str] | None = None) -> str:
    desc = (video.get("description") or "").strip()
    if len(desc) > 2200:
        desc = desc[:2200] + "…"
    lines = [
        f"标题：{video.get('title') or ''}",
        f"频道：{video.get('channel') or '未知'}",
        f"时长：{format_duration(video.get('duration'))}",
        f"上传日期：{video.get('upload_date') or '未知'}",
    ]
    if video.get("topic_name"):
        lines.append(f"所属兴趣主题：{video['topic_name']}")
    if topic_brief:
        lines.append(f"兴趣说明：{topic_brief}")
    if hints:
        lines.append(
            "观众指定的翻译方向关键词：" + "、".join(hints)
            + "（请让术语选择、专有名词写法与整体语气向这些方向靠拢；但不得添加原文没有的信息，也不要生硬塞入关键词）"
        )
    if desc:
        lines.append(f"视频简介：\n{desc}")
    return "\n".join(lines)


def kb_prompt_block(kb_entries: list[dict[str, Any]] | None) -> str:
    if not kb_entries:
        return ""
    from .knowledge import kb_prompt_block as _kb

    return _kb(kb_entries)


def _normalize_analysis(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("内容分析结果应为 JSON 对象")
    summary = str(data.get("summary") or "").strip()
    if not summary:
        raise ValueError("内容分析缺少 summary")
    topics = data.get("topics") if isinstance(data.get("topics"), list) else []
    glossary_raw = data.get("glossary") if isinstance(data.get("glossary"), list) else []
    glossary: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in glossary_raw:
        if not isinstance(item, dict):
            continue
        src = str(item.get("source") or "").strip()
        tgt = str(item.get("target") or "").strip()
        if not src or not tgt or src.lower() in seen:
            continue
        seen.add(src.lower())
        glossary.append({"source": src, "target": tgt, "note": str(item.get("note") or "").strip()})
        if len(glossary) >= 24:
            break
    return {
        "summary": summary,
        "topics": [str(t) for t in topics if str(t).strip()][:8],
        "tone": str(data.get("tone") or "").strip(),
        "domain": str(data.get("domain") or "").strip(),
        "glossary": glossary,
        "translation_notes": str(data.get("translation_notes") or "").strip(),
        "speaker_notes": str(data.get("speaker_notes") or "").strip(),
    }


def _transcript(cues: list[Cue]) -> str:
    return "\n".join(f"[{c.index}] {c.text.replace(chr(10), ' ')}" for c in cues)


def _split_transcript_groups(cues: list[Cue], group_chars: int = 12000, max_groups: int = 8) -> list[list[Cue]]:
    total_chars = sum(len(c.text) + 8 for c in cues)
    if total_chars <= group_chars:
        return [cues]
    target = min(group_chars, max(2000, total_chars // max_groups + 1))
    groups: list[list[Cue]] = []
    cur: list[Cue] = []
    size = 0
    for c in cues:
        c_len = len(c.text) + 8
        if cur and size + c_len > target and len(groups) < max_groups - 1:
            groups.append(cur)
            cur, size = [], 0
        cur.append(c)
        size += c_len
    if cur:
        groups.append(cur)
    return groups


async def _analyze_once(
    client: LLMClient,
    meta: str,
    transcript: str,
    *,
    partial: bool = False,
    kb_block: str = "",
) -> dict[str, Any]:
    kb_section = f"\n\n【知识库标准译名（已命中本片，请优先采用这些官方/通行译名）】\n{kb_block}" if kb_block else ""
    if partial:
        system = (
            "你是资深字幕译前分析编辑。请阅读视频资料与一部分字幕，提炼这部分的内容要点、关键术语和翻译注意事项，"
            "供后续整片翻译使用。只输出合法 JSON 对象。"
        )
        user = f"""【视频资料】
{meta}{kb_section}

【字幕片段（含 id）】
{transcript}

请输出 JSON 对象：
{{"summary":"这部分讲了什么（2-4 句简体中文）","glossary":[{{"source":"原文术语/人名/品牌","target":"推荐简体中文译法","note":"简短说明"}}],"translation_notes":"这部分翻译需注意的背景、双关、数字、称谓等","tone":"这部分体现的语气/风格"}}
只收录真正重要的术语，最多 12 个；没有则给空数组。先核对身份和语境，同一含义沿用知识库译名。只输出合法 JSON。"""
    else:
        system = (
            "你是资深字幕译前分析编辑，擅长在翻译前通读全片字幕，提炼内容脉络、语气、关键术语和翻译难点。"
            "你的分析会直接指导后续字幕翻译与审校，请务必基于字幕实际内容，不要编造。只输出合法 JSON 对象。"
        )
        user = f"""【视频资料】
{meta}{kb_section}

【完整字幕（含 id）】
{transcript}

请通读后输出 JSON 对象，字段如下：
- summary：3-6 句简体中文内容梗概，说明视频讲了什么、核心观点与推进脉络、结论或落点。
- topics：3-6 个简体中文主题标签。
- tone：讲解风格与语气（例如：冷静克制的科普讲解、轻松犀利的访谈、第一人称实操分享）。
- domain：所属领域。
- glossary：8-20 个关键术语/人名/品牌/缩略语，每项 {{"source":"原文","target":"推荐简体中文译法","note":"简短说明或首现处理"}}。只收录真正影响理解或需要前后统一的词；无通行译法的人名/品牌可保留原文。若上面给出了知识库标准译名，仅在语境与释义匹配时沿用其 target，不得另造译名。
- translation_notes：2-5 句翻译注意事项（背景知识、双关/文化梗、数字单位、称谓、易错点等）。
- speaker_notes：说话人/叙述视角说明（简短，可为空字符串）。
只输出合法 JSON。"""
    data = await chat_json(
        client,
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        temperature=0.2,
        max_tokens=2200,
        label="内容分析",
    )
    return _normalize_analysis(data)


async def analyze_content(
    client: LLMClient,
    video: dict[str, Any],
    topic_brief: str,
    source_cues: list[Cue],
    *,
    hints: list[str] | None = None,
    kb_entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a whole-video content brief; map-reduce for long transcripts."""
    meta = _metadata_block(video, topic_brief, hints)
    kb_block = kb_prompt_block(kb_entries)
    kb_section = f"\n\n【知识库标准译名（已命中本片，请优先采用）】\n{kb_block}" if kb_block else ""
    transcript = _transcript(source_cues)
    if len(transcript) <= MAX_ANALYSIS_CHARS:
        return await _analyze_once(client, meta, transcript, kb_block=kb_block)

    groups = _split_transcript_groups(source_cues)
    sem = asyncio.Semaphore(3)

    async def analyze_group(g: list[Cue]) -> dict[str, Any]:
        async with sem:
            raw = await chat_json(
                client,
                [
                    {
                        "role": "system",
                        "content": "你是资深字幕译前分析编辑。请阅读视频资料与一部分字幕，提炼这部分的内容要点、关键术语和翻译注意事项，供后续整片翻译使用。只输出合法 JSON 对象。",
                    },
                    {
                        "role": "user",
                        "content": f"""【视频资料】
{meta}{kb_section}

【字幕片段（含 id）】
{_transcript(g)}

请输出 JSON 对象：
{{"summary":"这部分讲了什么（2-4 句简体中文）","glossary":[{{"source":"原文术语/人名/品牌","target":"推荐简体中文译法","note":"简短说明"}}],"translation_notes":"这部分翻译需注意的背景、双关、数字、称谓等","tone":"这部分体现的语气/风格"}}
概要限制 180 字，术语最多 6 个，无则留空。字符串内部引用用「」，不要使用未转义的双引号。只输出合法 JSON。""",
                    },
                ],
                temperature=0.2,
                max_tokens=2400, attempts=2, validator=_normalize_analysis,
                label="分段内容分析",
            )
            if not isinstance(raw, dict):
                raise ValueError("分段分析结果应为 JSON 对象")
            return raw

    async def run_group(g: list[Cue]) -> list[dict[str, Any]]:
        try:
            return [await analyze_group(g)]
        except LLMError as exc:
            if len(g) < 2 or exc.status_code or not (exc.truncated or "JSON" in exc.message or "缺少 summary" in exc.message):
                raise
            # Split only the malformed part, once. Never replay successful groups.
            mid = len(g) // 2
            return [await analyze_group(g[:mid]), await analyze_group(g[mid:])]

    batches = await gather_workers(*(run_group(g) for g in groups))
    partials = [part for batch in batches for part in batch]
    parts_text = []
    for i, p in enumerate(partials, start=1):
        glossary = p.get("glossary") if isinstance(p.get("glossary"), list) else []
        gl = "；".join(
            f"{g.get('source')}→{g.get('target')}" for g in glossary[:12] if isinstance(g, dict)
        )
        parts_text.append(
            f"第 {i} 部分：\n概要：{p.get('summary', '')}\n语气：{p.get('tone', '')}\n"
            f"术语：{gl}\n注意：{p.get('translation_notes', '')}"
        )
    merged = "\n\n".join(parts_text)
    system = (
        "你是资深字幕译前分析编辑。下面是一部较长视频各部分的分段分析，请合并为一份全片内容提要，"
        "去除重复、保留关键术语与翻译注意事项。只输出合法 JSON 对象。"
    )
    user = f"""【视频资料】
{meta}

【分段分析】
{merged[:14000]}

请输出与全片分析相同结构的 JSON：
{{"summary":"3-6 句全片内容梗概","topics":["主题标签"],"tone":"全片语气与风格","domain":"所属领域","glossary":[{{"source":"原文","target":"简体中文译法","note":"说明"}}],"translation_notes":"全片翻译注意事项","speaker_notes":"说话人说明"}}
glossary 合并去重后保留 8-20 个最重要的词。只输出合法 JSON。"""
    data = await chat_json(
        client,
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        temperature=0.2,
        max_tokens=2200,
        label="全片内容分析",
    )
    return _normalize_analysis(data)


def chunk_cues(cues: list[Cue], max_cues: int = CHUNK_MAX_CUES, max_chars: int = CHUNK_MAX_CHARS) -> list[list[Cue]]:
    chunks: list[list[Cue]] = []
    cur: list[Cue] = []
    size = 0
    for c in cues:
        c_len = len(c.text) + 40
        if cur and (len(cur) >= max_cues or size + c_len > max_chars):
            chunks.append(cur)
            cur, size = [], 0
        cur.append(c)
        size += c_len
    if cur:
        chunks.append(cur)
    return chunks


def _analysis_block(analysis: dict[str, Any]) -> str:
    gl = analysis.get("glossary") or []
    gl_lines = "\n".join(
        f"- {g.get('source')} → {g.get('target')}" + (f"（{g.get('note')}）" if g.get("note") else "")
        for g in gl
    ) or "（无）"
    return (
        f"梗概：{analysis.get('summary', '')}\n"
        f"语气与风格：{analysis.get('tone', '') or '未注明'}\n"
        f"领域：{analysis.get('domain', '') or '未注明'}\n"
        f"主题标签：{'、'.join(analysis.get('topics') or []) or '未注明'}\n"
        f"关键术语表：\n{gl_lines}\n"
        f"翻译注意事项：{analysis.get('translation_notes', '') or '无'}"
    )


def _validate_translations(data: Any, expected_ids: list[int]) -> dict[int, str]:
    items: Any = data.get("translations") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError('输出必须包含 "translations" 数组')
    expected = set(expected_ids)
    out: dict[int, str] = {}
    extra: list[int] = []
    duplicate: list[int] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            cid = int(item.get("id"))
        except Exception:
            continue
        if cid not in expected:
            extra.append(cid)
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        if cid in out:
            duplicate.append(cid)
            continue
        out[cid] = text
    missing = [i for i in expected_ids if i not in out]
    if missing:
        raise ValueError(f"缺少或为空的字幕 id：{missing[:12]}（共 {len(missing)} 条）")
    if extra:
        raise ValueError(f"出现了不属于本批次的 id：{sorted(set(extra))[:8]}")
    if duplicate:
        raise ValueError(f"出现了重复的字幕 id：{sorted(set(duplicate))[:8]}")
    return out


def _translation_messages(
    meta: str,
    analysis: dict[str, Any],
    chunk: list[Cue],
    prev_cues: list[Cue],
    next_cues: list[Cue],
    sub_cfg: dict[str, Any],
    kb_block: str = "",
) -> list[dict[str, str]]:
    max_chars = int(sub_cfg.get("max_chars_per_line", 18))
    max_lines = int(sub_cfg.get("max_lines", 2))
    system = f"""你是一位资深英译中字幕译者，也是熟悉科技、科学、商业与网络文化的本地化专家。请把 YouTube 视频字幕翻译成自然、准确、克制的简体中文。

必须遵守：
1. 忠实完整：只翻译给定片段，不增删、不总结、不解释、不杜撰；不合并、不拆分字幕条，译文 id 与条数必须与输入完全一致，时间轴不得改动。
2. 贴合视频：先阅读视频资料、全片内容提要、术语表和前后语境，保持人物语气、叙事节奏和术语前后统一；人名、品牌名按通行译法或保留原文，关键术语遵循术语表。
3. 地道简体中文：符合普通话语法与口语习惯，摆脱英文语序和翻译腔；避免港台用语、生硬直译和过度书面化；可以使用自然的口语省略、语气词和破折号，但不得添加原文没有的信息。
4. 字幕可读性：每条译文尽量不超过 {max_chars} 个汉字宽、最多 {max_lines} 行；句子较长时用 \\n 分成两行，优先在语义停顿处断行，避免把词拆开，避免行首出现标点；能一行放下就一行。每条尽量写成完整、通顺的一句话，前后连贯。尽量少用标点：句末不加句号，句中逗号、顿号、分号尽量省略，改用空格分隔；只保留问号、感叹号、省略号和必要的括号。不要添加引号、编号、注释或译者注。
5. 语言与专有名词：原文里已经是中文的片段直接保留中文，不要重复翻译或改写；英文专有名词（人名、团体名、产品名、技术名词、节目名）在中文圈通常保留原文时，就保留英文原文，不要音译、不要硬翻；只有通行中文译名时才用中文译名。
6. 数字、百分比、年份、单位保留阿拉伯数字；[Music]、[Applause]、[Laughter] 等译为 [音乐]、[掌声]、[笑声]；括号内补充说明照译。脏话、俚语、双关按语境自然处理，不洗白也不低俗化。
7. 如果源字幕本身已经是中文（如繁体或需要润色的中文），请输出规范、自然、地道的简体中文，同样不得增删信息。
8. 知识库优先：若用户消息中给出了【知识库标准译名】，先按上下文排除同形异义及同名不同人。确认指代相同时，必须使用其 target 标准简体中文译名（官方写法大小写也保持一致），不得另译或音译；别名仅用于识别原文。

输出必须是 JSON 对象：{{"translations":[{{"id":1,"text":"..."}},...]}}，包含全部待译 id，不得省略，不要输出任何额外文字或 Markdown 代码块。"""
    items = [{"id": c.index, "start": c.to_dict()["start"], "end": c.to_dict()["end"], "text": c.text} for c in chunk]
    prev_txt = "\n".join(f"[{c.index}] {c.text}" for c in prev_cues) or "（无）"
    next_txt = "\n".join(f"[{c.index}] {c.text}" for c in next_cues) or "（无）"
    ids = [c.index for c in chunk]
    kb_section = f"【知识库标准译名（先消歧，同一实体统一译名）】\n{kb_block}\n\n" if kb_block else ""
    user = f"""【视频资料】
{meta}

【全片内容提要】
{_analysis_block(analysis)}

{kb_section}【前文语境（仅供理解，不要翻译）】
{prev_txt}

【待翻译字幕】（必须逐条对应，id 为 {ids[0]}–{ids[-1]}，共 {len(ids)} 条）
{json.dumps(items, ensure_ascii=False)}

【后文语境（仅供理解，不要翻译）】
{next_txt}

请逐条翻译并输出 {{"translations":[...]}}，覆盖全部 {len(ids)} 个 id。"""
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


async def _translate_chunk_resilient(
    client: LLMClient,
    meta: str,
    analysis: dict[str, Any],
    chunk: list[Cue],
    prev_cues: list[Cue],
    next_cues: list[Cue],
    sub_cfg: dict[str, Any],
    depth: int = 0,
    kb_block: str = "",
) -> dict[int, str]:
    ids = [c.index for c in chunk]
    messages = _translation_messages(meta, analysis, chunk, prev_cues, next_cues, sub_cfg, kb_block=kb_block)
    try:
        return await chat_json(
            client,
            messages,
            validator=lambda d: _validate_translations(d, ids),
            temperature=client.temperature,
            max_tokens=min(8000, max(1200, 160 + len(chunk) * 150)),
            attempts=3,
            label=f"字幕翻译（id {ids[0]}–{ids[-1]}）",
        )
    except LLMError as exc:
        # Only split on content/format failures; auth or network failures should surface.
        if len(chunk) > 1 and depth < 2 and "不符合要求" in exc.message:
            mid = len(chunk) // 2
            left = chunk[:mid]
            right = chunk[mid:]
            res_l = await _translate_chunk_resilient(
                client, meta, analysis, left, prev_cues, right[:2], sub_cfg, depth + 1, kb_block=kb_block
            )
            res_r = await _translate_chunk_resilient(
                client, meta, analysis, right, left[-3:], next_cues, sub_cfg, depth + 1, kb_block=kb_block
            )
            return {**res_l, **res_r}
        raise


async def translate_subtitles(
    client: LLMClient,
    video: dict[str, Any],
    topic_brief: str,
    source_cues: list[Cue],
    subtitle_settings: dict[str, Any],
    *,
    progress_cb=None,
    analysis: dict[str, Any] | None = None,
    hints: list[str] | None = None,
    kb_entries: list[dict[str, Any]] | None = None,
) -> TranslationResult:
    if not source_cues:
        raise ValueError("源字幕为空，无法翻译。")

    async def report(pct: float, msg: str) -> None:
        if progress_cb:
            res = progress_cb(pct, msg)
            if asyncio.iscoroutine(res):
                await res

    meta = _metadata_block(video, topic_brief, hints)
    kb_block = kb_prompt_block(kb_entries)
    await report(3, "通读全片字幕，建立内容语境…")
    if analysis is None:
        analysis = await analyze_content(client, video, topic_brief, source_cues, hints=hints, kb_entries=kb_entries)
    await report(14, "全片内容提要已生成，开始分片翻译…")

    chunks = chunk_cues(source_cues)
    sem = asyncio.Semaphore(3)
    done = 0
    lock = asyncio.Lock()
    results: dict[int, str] = {}

    async def run_chunk(idx: int) -> None:
        nonlocal done
        chunk = chunks[idx]
        start = chunk[0].index - 1
        prev_cues = source_cues[max(0, start - 3):start]
        end = chunk[-1].index
        next_cues = source_cues[end:end + 2]
        async with sem:
            part = await _translate_chunk_resilient(
                client, meta, analysis, chunk, prev_cues, next_cues, subtitle_settings, kb_block=kb_block
            )
        async with lock:
            results.update(part)
            done += 1
            await report(14 + 78 * done / max(1, len(chunks)), f"翻译字幕 {done}/{len(chunks)} 段…")

    await gather_workers(*(run_chunk(i) for i in range(len(chunks))))

    missing = [c.index for c in source_cues if c.index not in results]
    if missing:
        raise LLMError(f"翻译结果缺少 {len(missing)} 条字幕（id {missing[:8]}…）。")

    max_chars = int(subtitle_settings.get("max_chars_per_line", 18))
    max_lines = int(subtitle_settings.get("max_lines", 2))
    zh_cues: list[Cue] = []
    for c in source_cues:
        text = to_simplified(results[c.index])
        text = reflow_text(text, max_chars=max_chars, max_lines=max_lines)
        zh_cues.append(Cue(index=c.index, start_ms=c.start_ms, end_ms=c.end_ms, text=text))

    await report(94, "整理简体中文字幕与 ASS 样式…")
    return TranslationResult(
        cues=zh_cues,
        analysis=analysis,
        raw_translations=results,
        model=client.model,
        chunk_count=len(chunks),
    )
