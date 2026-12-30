"""Subtitle parsing, cleaning, reflow, simplification and format conversion."""
from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

TS_RE = re.compile(r"(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*%?")
CLOSING_PUNCT = set("，。！？、；：,.!?;:）)】」』》”’…")
OPENING_PUNCT = set("（(【「『《“‘")
SENTENCE_END = set("。！？!?…")
# High-frequency two-character words that should not be split across subtitle lines.
COMMON_WORDS = {
    "我们", "你们", "他们", "她们", "它们", "咱们", "自己", "大家", "这个", "那个", "这些", "那些",
    "一个", "一种", "一些", "一下", "一点", "没有", "可以", "可能", "应该", "需要", "必须", "已经",
    "正在", "还是", "就是", "不是", "不会", "不能", "不要", "没有", "什么", "怎么", "为什么", "时候",
    "现在", "今天", "明天", "昨天", "这里", "那里", "哪里", "因为", "所以", "但是", "不过", "如果",
    "虽然", "然后", "而且", "或者", "以及", "其实", "当然", "也许", "大概", "非常", "特别", "真的",
    "比较", "更加", "最", "知道", "觉得", "认为", "看到", "发现", "理解", "明白", "意思", "东西",
    "事情", "问题", "答案", "方法", "方式", "地方", "时间", "世界", "视频", "字幕", "翻译", "语言",
    "中文", "英文", "内容", "故事", "结果", "原因", "开始", "结束", "继续", "停止", "改变", "成为",
    "做到", "找到", "看到", "听到", "说到", "用到", "用来", "通过", "关于", "对于", "根据", "基于",
    "例如", "比如", "像是", "好像", "似乎", "一定", "确实", "甚至", "几乎", "完全", "全部", "所有",
    "每个", "每天", "每次", "很多", "许多", "更多", "最少", "最大", "最小", "第一", "第二", "最后",
    "合适", "位置", "分成", "两行", "显示", "句子", "使用", "进行", "提供", "支持", "包括", "生成",
    "处理", "选择", "确认", "下载", "上传", "保存", "删除", "打开", "关闭", "出现", "存在", "发生",
    "工作", "生活", "学习", "研究", "技术", "产品", "公司", "用户", "人们", "人类", "社会", "历史",
    "未来", "过去", "目前", "如今", "同时", "另外", "此外", "因此", "于是", "接着", "后来", "终于",
    "孩子", "朋友", "家人", "老师", "学生", "作者", "频道", "观众", "喜欢", "希望", "想要", "计划",
}


class SubtitleError(Exception):
    pass


@dataclass
class Cue:
    index: int
    start_ms: int
    end_ms: int
    text: str

    def to_dict(self) -> dict:
        return {
            "id": self.index,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "start": format_srt_time(self.start_ms),
            "end": format_srt_time(self.end_ms),
            "text": self.text,
        }


def parse_timestamp(value: str) -> int:
    m = TS_RE.search(value.strip())
    if not m:
        raise SubtitleError(f"无法解析时间码: {value!r}")
    h = int(m.group(1) or 0)
    mi = int(m.group(2))
    sec = int(m.group(3))
    frac = (m.group(4) or "0").ljust(3, "0")[:3]
    return ((h * 60 + mi) * 60 + sec) * 1000 + int(frac)


def format_srt_time(ms: int) -> str:
    ms = max(0, int(round(ms)))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, milli = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{milli:03d}"


def format_vtt_time(ms: int) -> str:
    return format_srt_time(ms).replace(",", ".")


def format_ass_time(ms: int) -> str:
    cs = max(0, int(round(ms / 10.0)))
    h, rem = divmod(cs, 360_000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def clean_cue_text(text: str) -> str:
    if not text:
        return ""
    t = text.replace("\r\n", "\n").replace("\r", "\n").replace("\ufeff", "").replace("\u200b", "")
    t = re.sub(r"<[^>]+>", "", t)  # <c>, <00:00:01.000>, <v Speaker>, <i>, ...
    t = re.sub(r"\{\\[^}]*\}", "", t)  # ASS override tags
    t = html.unescape(t)
    lines: list[str] = []
    for ln in t.split("\n"):
        ln = re.sub(r"[ \t\u00a0]+", " ", ln).strip()
        if ln:
            lines.append(ln)
    return "\n".join(lines).strip()


def _parse_blocks(content: str) -> list[tuple[int, int, str]]:
    content = content.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    blocks = re.split(r"\n\s*\n", content)
    raw: list[tuple[int, int, str]] = []
    for block in blocks:
        lines = block.split("\n")
        timing_idx = None
        for i, ln in enumerate(lines):
            if "-->" in ln:
                timing_idx = i
                break
        if timing_idx is None:
            continue
        left, _, right = lines[timing_idx].partition("-->")
        try:
            start = parse_timestamp(left)
            end = parse_timestamp(right.strip().split()[0] if right.strip() else right)
        except Exception:
            continue
        text = clean_cue_text("\n".join(lines[timing_idx + 1:]))
        if not text:
            continue
        raw.append((start, end, text))
    return raw


def _dedupe_rolling(raw: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """Remove rolling duplicate lines typical of YouTube auto captions."""
    out: list[tuple[int, int, str]] = []
    prev_lines: list[str] = []
    for start, end, text in raw:
        lines = [ln for ln in text.split("\n") if ln]
        kept: list[str] = []
        for ln in lines:
            norm = ln.strip()
            if norm in prev_lines:
                continue
            if kept and kept[-1].strip() == norm:
                continue
            kept.append(ln)
        prev_lines = [ln.strip() for ln in lines]
        if not kept:
            continue
        out.append((start, end, "\n".join(kept)))
    return out


def clamp_rolling_timings(cues: list[Cue], *, gap_ms: int = 30, min_dur_ms: int = 250) -> list[Cue]:
    """Trim overlapping cue ends so every cue finishes before the next one starts.

    YouTube auto captions use rolling windows: a line stays on screen for ~4.5 s while
    new lines appear every ~1.8 s, so consecutive cues overlap systematically. After
    rolling duplicates are removed each remaining cue only needs to stay until the next
    cue appears; clamping removes the fake overlaps without touching the text.
    """
    for i in range(len(cues) - 1):
        cur, nxt = cues[i], cues[i + 1]
        limit = nxt.start_ms - gap_ms
        if cur.end_ms > limit and limit - cur.start_ms >= min_dur_ms:
            cur.end_ms = limit
    return cues


def parse_srt(content: str, dedupe: bool = False) -> list[Cue]:
    raw = _parse_blocks(content)
    if dedupe:
        raw = _dedupe_rolling(raw)
    cues: list[Cue] = []
    for i, (start, end, text) in enumerate(raw, start=1):
        if end <= start:
            end = start + 500
        cues.append(Cue(index=i, start_ms=start, end_ms=end, text=text))
    if dedupe:
        clamp_rolling_timings(cues)
    return cues


def parse_vtt(content: str, dedupe: bool = False) -> list[Cue]:
    text = content.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    # Drop WEBVTT header block and NOTE/STYLE/REGION blocks.
    blocks = re.split(r"\n\s*\n", text)
    filtered: list[str] = []
    for i, block in enumerate(blocks):
        stripped = block.strip()
        if not stripped:
            continue
        if i == 0 and stripped.upper().startswith("WEBVTT"):
            # A header block normally has no cue timing; if it does, keep it.
            if "-->" not in stripped:
                continue
        if stripped.startswith(("NOTE", "STYLE", "REGION")) and "-->" not in stripped:
            continue
        filtered.append(block)
    raw = _parse_blocks("\n\n".join(filtered))
    if dedupe:
        raw = _dedupe_rolling(raw)
    cues: list[Cue] = []
    for i, (start, end, txt) in enumerate(raw, start=1):
        if end <= start:
            end = start + 500
        cues.append(Cue(index=i, start_ms=start, end_ms=end, text=txt))
    if dedupe:
        clamp_rolling_timings(cues)
    return cues


def parse_subtitle_file(path: Path, auto: bool | None = None) -> list[Cue]:
    content = path.read_text(encoding="utf-8-sig", errors="replace")
    suffix = path.suffix.lower()
    is_auto = auto
    if is_auto is None:
        parts = [p.lower() for p in path.parts]
        is_auto = "auto" in parts or ".auto." in path.name.lower()
    if suffix == ".vtt":
        return parse_vtt(content, dedupe=bool(is_auto))
    if suffix == ".srt":
        return parse_srt(content, dedupe=bool(is_auto))
    # Last resort: detect from content
    if content.lstrip().upper().startswith("WEBVTT"):
        return parse_vtt(content, dedupe=bool(is_auto))
    return parse_srt(content, dedupe=bool(is_auto))


def cues_to_srt(cues: Iterable[Cue]) -> str:
    parts: list[str] = []
    for i, c in enumerate(cues, start=1):
        text = c.text.strip()
        parts.append(f"{i}\n{format_srt_time(c.start_ms)} --> {format_srt_time(c.end_ms)}\n{text}\n")
    return "\n".join(parts)


def cues_to_vtt(cues: Iterable[Cue]) -> str:
    parts: list[str] = ["WEBVTT\n"]
    for i, c in enumerate(cues, start=1):
        parts.append(
            f"{i}\n{format_vtt_time(c.start_ms)} --> {format_vtt_time(c.end_ms)}\n{c.text.strip()}\n"
        )
    return "\n".join(parts)


def _ass_escape(text: str) -> str:
    t = text.replace("{", "｛").replace("}", "｝")
    t = t.replace("\r", "")
    return t.replace("\n", "\\N")


def cues_to_ass(
    cues: Iterable[Cue],
    font_name: str = "PingFang SC",
    font_size: int = 52,
    video_width: int | None = None,
    video_height: int | None = None,
    layout: dict[str, Any] | None = None,
    bold: bool = True,
    native: bool = True,
    min_font_px: int = 30,
    positions: dict[int, dict[str, float]] | None = None,
) -> str:
    """Build an ASS file.

    ``font_size`` is the baseline size on a 1080p canvas. With ``native`` (default) the
    script is authored at the video's real resolution and every size (font, margins,
    outline, shadow, spacing) is scaled by height / 1080, so the subtitle keeps the same
    on-screen proportion on 4K or 720p instead of being sized for 1080p only. The pixel
    size is floored at ``min_font_px`` so low-resolution videos stay readable.

    ``layout`` is used for OCR-sourced subtitles whose original text is burned
    into the picture:
    - placement "above": put the Chinese translation above the original band
      (bilingual, 精校中字 style)
    - placement "cover": put the Chinese translation over the original band
    """
    vertical = bool(video_width and video_height and video_height > video_width)
    if native and video_width and video_height:
        play_x, play_y = int(video_width), int(video_height)
    elif vertical:
        play_x, play_y = 1080, 1920
    else:
        play_x, play_y = 1920, 1080
    k = play_y / (1920 if vertical else 1080)
    base = max(40, int(font_size * 1.05)) if vertical else int(font_size)
    fsize = int(round(base * k))
    if native:
        fsize = max(min_font_px, fsize)
    margin_v = int(play_y * (0.14 if vertical else 0.052))
    margin_lr = max(24, int(round((64 if vertical else 90) * k)))
    outline = round((3.4 if vertical else 3.2) * k, 2)
    shadow = round(1.2 * k, 2)
    spacing = round(0.6 * k, 2)
    placement = (layout or {}).get("placement") or "default"
    band_top = (layout or {}).get("band_top")
    band_bottom = (layout or {}).get("band_bottom")
    if placement == "above" and isinstance(band_top, (int, float)):
        # Chinese block bottom sits just above the detected original subtitle band.
        mv = int(play_y * (1.0 - float(band_top)) + fsize * 0.55)
        margin_v = max(margin_v, min(int(play_y * 0.48), mv))
    elif placement == "cover" and isinstance(band_bottom, (int, float)):
        mv = int(play_y * (1.0 - float(band_bottom)) + fsize * 0.12)
        margin_v = max(18, min(int(play_y * 0.4), mv))
    bold_flag = -1 if bold else 0
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {play_x}
PlayResY: {play_y}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{fsize},&H00FFFFFF,&H000000FF,&H00141414,&H99000000,{bold_flag},0,0,0,100,100,{spacing},0,1,{outline},{shadow},2,{margin_lr},{margin_lr},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    for c in cues:
        text = _ass_escape(c.text.strip())
        pos = (positions or {}).get(c.index)
        if pos and isinstance(pos.get("top"), (int, float)):
            # Picture text (effect / overlay subtitles): draw the translation at the
            # original position instead of at the bottom of the frame.
            cx = float(pos.get("cx") or 0.5)
            top = float(pos["top"])
            bottom = float(pos.get("bottom") or top)
            x = int(max(0.0, min(1.0, cx)) * play_x)
            if placement == "cover":
                y = int(bottom * play_y - fsize * 0.15)
            else:
                y = int(top * play_y - fsize * 0.35)
            y = max(int(fsize * 1.1), min(play_y - int(fsize * 0.6), y))
            text = "{\\an2\\pos(" + f"{x},{y}" + ")}" + text
        lines.append(
            f"Dialogue: 0,{format_ass_time(c.start_ms)},{format_ass_time(c.end_ms)},Default,,0,0,0,,{text}"
        )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Chinese-aware text measurement and reflow
# ---------------------------------------------------------------------------

def char_width(ch: str) -> float:
    if ch in "\t":
        return 1.0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 1.0
    if ch == " ":
        return 0.35
    return 0.56


def text_width(text: str) -> float:
    return sum(char_width(ch) for ch in text)


def reading_load(text: str) -> float:
    """Approximate reading load in Chinese-character equivalents."""
    load = 0.0
    for ch in text:
        if ch.isspace() or unicodedata.category(ch).startswith("P"):
            continue
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            load += 1.0
        elif ch.isalnum():
            load += 0.5
        else:
            load += 0.2
    return load


def _is_word_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "'’")


def _clean_line(line: str) -> str:
    return re.sub(r"\s+", " ", line).strip()


def _break_score(text: str, i: int) -> float:
    left = text[:i].rstrip()
    right = text[i:].lstrip()
    if not left or not right:
        return 1e9
    prev_ch, next_ch = text[i - 1], text[i]
    if _is_word_char(prev_ch) and _is_word_char(next_ch):
        return 1e9
    if prev_ch + next_ch in COMMON_WORDS:
        return 1e9
    if next_ch in CLOSING_PUNCT:
        return 1e9
    if prev_ch in OPENING_PUNCT:
        return 1e9
    lw, rw = text_width(left), text_width(right)
    score = abs(lw - rw)
    if prev_ch in "，。！？、；：,.!?;:":
        score -= 5.0
    elif prev_ch.isspace() or next_ch.isspace():
        score -= 2.0
    elif prev_ch in "）)】」』》”’":
        score -= 1.5
    # Prefer breaking after a particle/function word when no punctuation exists.
    if prev_ch in "的了着过吗呢吧啊":
        score -= 0.8
    return score


def _split_two(text: str, max_chars: int) -> tuple[str, str]:
    best_i = None
    best_score = 1e18
    for i in range(1, len(text)):
        sc = _break_score(text, i)
        if sc >= 1e9:
            continue
        left = _clean_line(text[:i])
        right = _clean_line(text[i:])
        lw, rw = text_width(left), text_width(right)
        overflow = max(0.0, lw - max_chars) + max(0.0, rw - max_chars)
        sc = sc + overflow * 12.0
        if sc < best_score:
            best_score, best_i = sc, i
    if best_i is None:
        # No safe break (e.g. one long English token): hard split by width.
        acc = 0.0
        for i, ch in enumerate(text):
            acc += char_width(ch)
            if acc >= text_width(text) / 2:
                best_i = max(1, i + 1)
                break
        best_i = best_i or max(1, len(text) // 2)
    return _clean_line(text[:best_i]), _clean_line(text[best_i:])


def _greedy_wrap(text: str, max_chars: int) -> list[str]:
    remaining = text.strip()
    lines: list[str] = []
    while remaining and len(lines) < 12:
        if text_width(remaining) <= max_chars:
            lines.append(_clean_line(remaining))
            break
        acc = 0.0
        hard = 0
        last_good = None
        for i, ch in enumerate(remaining):
            acc += char_width(ch)
            if acc > max_chars:
                break
            hard = i + 1
            if i + 1 < len(remaining):
                prev_ch, next_ch = ch, remaining[i + 1]
                if (
                    not (_is_word_char(prev_ch) and _is_word_char(next_ch))
                    and next_ch not in CLOSING_PUNCT
                    and prev_ch not in OPENING_PUNCT
                    and (ch in "，。！？、；：,.!?;: " or prev_ch in "）)】」』》”’")
                ):
                    last_good = i + 1
        cut = last_good if last_good and last_good >= max(2, hard // 2) else max(1, hard)
        lines.append(_clean_line(remaining[:cut]))
        remaining = remaining[cut:].lstrip()
    return [ln for ln in lines if ln]


def reflow_text(text: str, max_chars: int = 18, max_lines: int = 2) -> str:
    """Keep good explicit line breaks; otherwise wrap in a balanced, readable way."""
    text = re.sub(r"[ \t\u00a0]+", " ", (text or "").replace("\r", "")).strip()
    if not text:
        return ""
    explicit = [_clean_line(ln) for ln in text.split("\n") if ln.strip()]
    if explicit and len(explicit) <= max_lines and all(text_width(ln) <= max_chars + 0.01 for ln in explicit):
        return "\n".join(explicit)
    flat = _clean_line(" ".join(explicit))
    if not flat:
        return ""
    if text_width(flat) <= max_chars + 0.01 or max_lines <= 1:
        return flat
    if max_lines == 2:
        left, right = _split_two(flat, max_chars)
        if left and right:
            return f"{left}\n{right}"
        return left or right
    lines = _greedy_wrap(flat, max_chars)
    return "\n".join(lines[:max_lines])


# ---------------------------------------------------------------------------
# OpenCC helpers
# ---------------------------------------------------------------------------

_OPENCC = None
_OPENCC_FAILED = False


def _get_opencc():
    global _OPENCC, _OPENCC_FAILED
    if _OPENCC is not None or _OPENCC_FAILED:
        return _OPENCC
    try:
        from opencc import OpenCC  # type: ignore

        _OPENCC = OpenCC("t2s")
    except Exception:
        _OPENCC_FAILED = True
        _OPENCC = None
    return _OPENCC


def to_simplified(text: str) -> str:
    cc = _get_opencc()
    if cc is None or not text:
        return text
    try:
        return cc.convert(text)
    except Exception:
        return text


def traditional_chars(text: str) -> list[str]:
    converted = to_simplified(text)
    if converted == text:
        return []
    seen: list[str] = []
    for a, b in zip(text, converted):
        if a != b and a not in seen:
            seen.append(a)
    return seen


# ---------------------------------------------------------------------------
# Programmatic checks
# ---------------------------------------------------------------------------

def extract_numbers(text: str) -> set[str]:
    out: set[str] = set()
    for tok in NUMBER_RE.findall(text or ""):
        out.add(tok.rstrip(".,"))
    return out


_CN_DIGITS = {
    "0": "零〇", "1": "一", "2": "二两", "3": "三", "4": "四",
    "5": "五", "6": "六", "7": "七", "8": "八", "9": "九", "10": "十",
}


def _num_in_translation(token: str, text: str) -> bool:
    """Whether a source number survives in the translation (Arabic or Chinese numeral)."""
    if token in text:
        return True
    cn = _CN_DIGITS.get(token)
    return bool(cn and any(ch in text for ch in cn))


def check_programmatic(
    source_cues: list[Cue],
    zh_cues: list[Cue],
    subtitle_settings: dict,
    *,
    source_kind: str = "",
) -> tuple[list[dict], dict]:
    """Check timeline, readability, simplified Chinese and number retention.

    ``source_kind="ocr"`` skips the number-retention check: OCR'd source text often
    contains stray digits from on-screen graphics that are not real subtitle content.

    Returns (issues, stats). Issues have keys: cue_id, category, severity,
    problem, origin='programmatic', status='open'.
    """
    max_chars = int(subtitle_settings.get("max_chars_per_line", 18))
    max_lines = int(subtitle_settings.get("max_lines", 2))
    max_cps = float(subtitle_settings.get("max_cps", 9.0))
    min_duration_ms = float(subtitle_settings.get("min_duration", 0.8)) * 1000.0

    issues: list[dict] = []
    stats = {
        "source_cues": len(source_cues),
        "translated_cues": len(zh_cues),
        "overlaps": 0,
        "short_cues": 0,
        "fast_cues": 0,
        "long_lines": 0,
        "too_many_lines": 0,
        "traditional_cues": 0,
        "missing_numbers": 0,
        "empty_cues": 0,
        "timing_mismatch": 0,
        "max_cps_actual": 0.0,
        "avg_chars_per_line": 0.0,
        "max_line_chars": 0.0,
    }

    if len(source_cues) != len(zh_cues):
        issues.append({
            "cue_id": None, "category": "timeline", "severity": "critical",
            "problem": f"译文条数（{len(zh_cues)}）与源字幕（{len(source_cues)}）不一致，时间轴无法逐条对齐。",
            "origin": "programmatic", "status": "open",
        })

    widths: list[float] = []
    max_cps_seen = 0.0
    graphics = set(subtitle_settings.get("graphics", [])) if source_kind == "fusion" else set()
    ends = {True: -1, False: -1}
    for i, z in enumerate(zh_cues):
        cid = i + 1
        s = source_cues[i] if i < len(source_cues) else None
        dur_ms = z.end_ms - z.start_ms
        dur_s = dur_ms / 1000.0
        text = z.text.strip()

        if s is not None and (abs(z.start_ms - s.start_ms) > 5 or abs(z.end_ms - s.end_ms) > 5):
            stats["timing_mismatch"] += 1
            issues.append({
                "cue_id": cid, "category": "timeline", "severity": "critical",
                "problem": "译文时间码与源字幕不一致（字幕时间轴应保持不变）。",
                "origin": "programmatic", "status": "open",
            })

        if z.end_ms <= z.start_ms:
            issues.append({
                "cue_id": cid, "category": "timeline", "severity": "critical",
                "problem": "字幕结束时间不晚于开始时间。",
                "origin": "programmatic", "status": "open",
            })
        prev_end = ends[cid in graphics]
        if prev_end > z.start_ms + 10:
            stats["overlaps"] += 1
            issues.append({
                "cue_id": cid, "category": "timeline", "severity": "minor",
                "problem": f"与上一条字幕时间重叠约 {(prev_end - z.start_ms) / 1000:.2f} 秒（源字幕时间轴如此，建议人工复核）。",
                "origin": "programmatic", "status": "open",
            })
        ends[cid in graphics] = max(prev_end, z.end_ms)

        if not text:
            stats["empty_cues"] += 1
            issues.append({
                "cue_id": cid, "category": "accuracy", "severity": "critical",
                "problem": "译文为空。", "origin": "programmatic", "status": "open",
            })
            continue

        lines = [ln for ln in text.split("\n") if ln.strip()]
        lw = max((text_width(ln) for ln in lines), default=0.0)
        widths.extend(text_width(ln) for ln in lines)
        stats["max_line_chars"] = max(stats["max_line_chars"], round(lw, 1))
        if lw > max_chars + 0.01:
            stats["long_lines"] += 1
            issues.append({
                "cue_id": cid, "category": "readability", "severity": "minor",
                "problem": f"有一行字幕约 {lw:.1f} 个汉字宽，超过 {max_chars} 字上限，建议精简或断行。",
                "origin": "programmatic", "status": "open",
            })
        if len(lines) > max_lines:
            stats["too_many_lines"] += 1
            issues.append({
                "cue_id": cid, "category": "readability", "severity": "minor",
                "problem": f"字幕共 {len(lines)} 行，超过 {max_lines} 行上限。",
                "origin": "programmatic", "status": "open",
            })

        load = reading_load(text)
        cps = load / dur_s if dur_s > 0 else 999.0
        max_cps_seen = max(max_cps_seen, cps)
        if dur_ms < min_duration_ms and load >= 3.0:
            stats["short_cues"] += 1
            issues.append({
                "cue_id": cid, "category": "timeline", "severity": "minor",
                "problem": f"显示时长仅 {dur_s:.2f} 秒（低于 {min_duration_ms / 1000:.1f} 秒），观众可能读不完。",
                "origin": "programmatic", "status": "open",
            })
        if cps > max_cps and load >= 4.0:
            stats["fast_cues"] += 1
            issues.append({
                "cue_id": cid, "category": "readability", "severity": "minor",
                "problem": f"阅读速度约 {cps:.1f} 字/秒，超过 {max_cps:g} 字/秒的舒适上限，建议压缩措辞。",
                "origin": "programmatic", "status": "open",
            })

        trad = traditional_chars(text)
        if trad:
            stats["traditional_cues"] += 1
            issues.append({
                "cue_id": cid, "category": "chinese", "severity": "minor",
                "problem": f"含有非简体字形：{'、'.join(trad[:6])}。",
                "suggestion": to_simplified(text),
                "origin": "programmatic", "status": "open",
            })

        if s is not None:
            src_nums = extract_numbers(s.text) if source_kind != "ocr" else set()
            if src_nums:
                missing = sorted(n for n in src_nums if not _num_in_translation(n, text))
                if missing and len(missing) <= 3:
                    stats["missing_numbers"] += 1
                    issues.append({
                        "cue_id": cid, "category": "accuracy", "severity": "minor",
                        "problem": f"源文中的数字 {', '.join(missing)} 未在译文中出现，请确认是否漏译或改写。",
                        "origin": "programmatic", "status": "open",
                    })
            if text.strip() == s.text.strip() and re.search(r"[A-Za-z]{3,}\s+[A-Za-z]{3,}", s.text):
                issues.append({
                    "cue_id": cid, "category": "accuracy", "severity": "major",
                    "problem": "译文与英文源文完全相同，疑似未翻译。",
                    "origin": "programmatic", "status": "open",
                })

    stats["max_cps_actual"] = round(max_cps_seen, 2)
    stats["avg_chars_per_line"] = round(sum(widths) / len(widths), 1) if widths else 0.0
    return issues, stats


_DROP_TAIL_RE = re.compile(r"[，,、；;：:。．.]+$")
_DROP_MID_RE = re.compile(r"(?<=[\u4e00-\u9fff])[，,、；;：:。]\s*(?=[\u4e00-\u9fff])")
_SENTENCE_END_RE = re.compile(r"[。！？!?…][\"”’」』）)]*$")


def minimize_punctuation(text: str) -> str:
    """Drop commas / periods / colons that only add noise in subtitles.

    Question marks, exclamation marks, ellipses and brackets are kept.
    """
    if not text:
        return text
    out: list[str] = []
    for line in text.split("\n"):
        s = line.strip()
        s = _DROP_TAIL_RE.sub("", s)
        s = _DROP_MID_RE.sub(" ", s)
        s = re.sub(r"\s{2,}", " ", s).strip()
        out.append(s)
    return "\n".join(out)


def merge_sentence_cues(
    cues: list[Cue],
    *,
    max_chars: int = 26,
    max_lines: int = 2,
    max_gap_ms: int = 900,
    max_dur_ms: int = 9000,
    min_dur_ms: int = 1200,
) -> list[Cue]:
    """Merge fragment cues into sentence-level cues and keep them on screen longer.

    Fragments are joined while the sentence is unfinished, the gap to the next cue is
    small and the merged text still fits the line budget. Each cue is extended to the
    start of the next one (never overlapping) and to at least ``min_dur_ms``.
    """
    if not cues:
        return []
    budget = max_chars * max_lines
    merged: list[Cue] = []
    for c in cues:
        if merged:
            prev = merged[-1]
            gap = c.start_ms - prev.end_ms
            unfinished = not _SENTENCE_END_RE.search(prev.text.strip())
            fits = text_width(prev.text + " " + c.text) <= budget
            if unfinished and fits and -50 <= gap <= max_gap_ms:
                joiner = "" if prev.text and (prev.text[-1] in CLOSING_PUNCT or "\u4e00" <= prev.text[-1] <= "\u9fff") else " "
                prev.text = (prev.text + joiner + c.text).strip()
                prev.end_ms = max(prev.end_ms, c.end_ms)
                continue
        merged.append(Cue(index=len(merged) + 1, start_ms=c.start_ms, end_ms=c.end_ms, text=c.text.strip()))

    for i, cue in enumerate(merged):
        nxt_start = merged[i + 1].start_ms if i + 1 < len(merged) else None
        end = cue.end_ms
        if nxt_start is not None:
            # The next cue is a hard boundary. A minimum duration must never
            # push this cue past it when two captions are close together.
            upper = max(cue.start_ms, nxt_start - 40)
            end = min(max(end, cue.start_ms + min_dur_ms), upper)
        else:
            end = max(end, cue.start_ms + min_dur_ms)
        end = min(end, cue.start_ms + max_dur_ms)
        cue.end_ms = max(cue.start_ms, end)
    return merged


def align_source_to_translation(source_cues: list[Cue], zh_cues: list[Cue], max_chars: int = 400) -> list[Cue]:
    """Rebuild the source timeline so it has exactly one cue per translated cue.

    Translations are merged into sentence-level cues, so the raw source no longer lines
    up 1:1. Every source line that falls inside a translated cue's time span is joined
    into that cue, which keeps review and programmatic checks working on real text.
    """
    aligned: list[Cue] = []
    si = 0
    for z in zh_cues:
        while si < len(source_cues) and source_cues[si].end_ms <= z.start_ms:
            si += 1
        texts: list[str] = []
        j = si
        while j < len(source_cues) and source_cues[j].start_ms < z.end_ms:
            t = source_cues[j].text.strip()
            if t:
                texts.append(t)
            j += 1
        aligned.append(
            Cue(index=z.index, start_ms=z.start_ms, end_ms=z.end_ms, text=" ".join(texts)[:max_chars])
        )
    return aligned


def extend_cue_durations(
    cues: list[Cue],
    *,
    min_dur_ms: int = 1200,
    max_dur_ms: int = 9000,
) -> list[Cue]:
    """Keep every cue's start time and only extend how long it stays on screen.

    Text must never appear before the video shows it, so cues are not merged across
    time; each one keeps its own start and is stretched to the next cue (never
    overlapping) and to at least ``min_dur_ms``.
    """
    out = [Cue(index=c.index, start_ms=c.start_ms, end_ms=c.end_ms, text=c.text.strip()) for c in cues]
    for i, cue in enumerate(out):
        nxt_start = out[i + 1].start_ms if i + 1 < len(out) else None
        end = cue.end_ms
        if nxt_start is not None:
            upper = max(cue.start_ms, nxt_start - 40)
            end = min(max(end, cue.start_ms + min_dur_ms), upper)
        else:
            end = max(end, cue.start_ms + min_dur_ms)
        end = min(end, cue.start_ms + max_dur_ms)
        cue.end_ms = max(cue.start_ms, end)
    return out
