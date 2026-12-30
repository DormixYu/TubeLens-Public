"""Batch-translate video titles into Simplified Chinese and cache them in SQLite."""
from __future__ import annotations

from typing import Any

from . import db, settings_store
from .llm import LLMClient, LLMError, chat_json

_KINDS = {"candidates": "id", "videos": "video_id"}


def _pending(kind: str, limit: int) -> list[dict[str, Any]]:
    if kind == "candidates":
        rows = db.query_all(
            "SELECT id AS key, title FROM candidates "
            "WHERE (title_zh IS NULL OR title_zh='') AND title IS NOT NULL AND title<>'' "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        )
    else:
        rows = db.query_all(
            "SELECT video_id AS key, title FROM videos "
            "WHERE (title_zh IS NULL OR title_zh='') AND title IS NOT NULL AND title<>'' "
            "ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        )
    return [{"key": r["key"], "title": str(r["title"])[:160]} for r in rows]


async def translate_missing(kind: str = "candidates", limit: int = 40) -> dict[str, Any]:
    """Translate titles that have no cached Chinese version yet."""
    kind = kind if kind in _KINDS else "candidates"
    settings = settings_store.get_settings(include_secret=True)
    if not settings_store.is_llm_configured(settings):
        return {"ok": False, "error": "尚未配置翻译模型。", "translated": 0, "items": {}}
    items = _pending(kind, limit)
    if not items:
        return {"ok": True, "translated": 0, "items": {}}

    client = LLMClient.from_settings(settings)
    system = (
        "你是视频标题翻译助手。把给定的视频标题翻译成简体中文。"
        "人名、团体名、节目名使用通行中文译名，没有通行译名时保留原文；"
        "不要添加解释、不要加引号。只输出 JSON。"
    )
    payload = [{"i": i, "title": it["title"]} for i, it in enumerate(items)]
    user = (
        "把下面每个标题翻译成简体中文，按原序号返回：\n"
        f"{payload}\n\n"
        '输出格式：{"items":[{"i":0,"zh":"译文"}]}，i 必须与输入一致，条目数必须相同。'
    )
    try:
        data = await chat_json(
            client,
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.2,
            max_tokens=2048,
            label="标题翻译",
        )
    except LLMError:
        raise
    except Exception as exc:  # pragma: no cover - defensive
        raise LLMError(f"标题翻译失败：{exc}") from exc

    out = data.get("items") if isinstance(data, dict) else data
    pairs: list[tuple[Any, str]] = []
    if isinstance(out, list):
        for entry in out:
            if not isinstance(entry, dict):
                continue
            try:
                idx = int(entry.get("i"))
            except Exception:
                continue
            zh = str(entry.get("zh") or "").strip()
            if 0 <= idx < len(items) and zh:
                pairs.append((items[idx]["key"], zh[:200]))

    if pairs:
        key_field = _KINDS[kind]
        with db.connection() as conn:
            conn.executemany(
                f"UPDATE {kind} SET title_zh=? WHERE {key_field}=? AND (title_zh IS NULL OR title_zh='')",
                [(zh, key) for key, zh in pairs],
            )

    return {"ok": True, "translated": len(pairs), "items": {str(k): v for k, v in pairs}}
