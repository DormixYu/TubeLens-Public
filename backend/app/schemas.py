"""Pydantic request schemas for the API."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator


class TopicIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    brief: str = ""
    keywords: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    min_duration: int = 120
    max_duration: int = 7200
    min_views: int = 0
    upload_within_days: int = 0
    max_results: int = 12
    sort_by: str = "relevance"
    enabled: bool = True
    auto_scan: bool = True
    scan_interval_minutes: int = 360
    auto_kb: bool = True

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("主题名称不能为空")
        return v

    @field_validator("keywords", "exclude_keywords")
    @classmethod
    def _clean_list(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for item in v:
            s = str(item).strip()
            if s and s not in out:
                out.append(s[:80])
        return out[:12]

    @field_validator("min_duration")
    @classmethod
    def _min_dur(cls, v: int) -> int:
        return max(15, min(int(v), 60 * 60 * 12))

    @field_validator("max_duration")
    @classmethod
    def _max_dur(cls, v: int) -> int:
        return max(60, min(int(v), 60 * 60 * 24))

    @field_validator("min_views")
    @classmethod
    def _min_views(cls, v: int) -> int:
        return max(0, min(int(v), 10**10))

    @field_validator("upload_within_days")
    @classmethod
    def _window(cls, v: int) -> int:
        return max(0, min(int(v), 3650))

    @field_validator("max_results")
    @classmethod
    def _max_results(cls, v: int) -> int:
        return max(3, min(int(v), 30))

    @field_validator("scan_interval_minutes")
    @classmethod
    def _interval(cls, v: int) -> int:
        return max(15, min(int(v), 60 * 24 * 30))

    @field_validator("sort_by")
    @classmethod
    def _sort(cls, v: str) -> str:
        return v if v in ("relevance", "date") else "relevance"


class LinkIn(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    topic_id: int | None = None
    download: bool = True


class LinkBatchIn(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=20)
    topic_id: int | None = None
    download: bool = True


class ConfirmIn(BaseModel):
    candidate_ids: list[int] = Field(min_length=1)


class RejectIn(BaseModel):
    candidate_ids: list[int] = Field(default_factory=list)


class TranslateIn(BaseModel):
    chain_review: bool = True


class ExtractIn(BaseModel):
    method: str = "auto"  # auto | embedded | ocr | asr | fusion
    chain_review: bool = True


class KbIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    keywords: list[str] = Field(default_factory=list)
    description: str = ""
    auto_build: bool = True

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("知识库名称不能为空")
        return v

    @field_validator("keywords")
    @classmethod
    def _kws(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for item in v:
            s = str(item).strip()[:60]
            if s and s not in out:
                out.append(s)
        return out[:16]


class KbEntryIn(BaseModel):
    source: str = Field(min_length=1, max_length=120)
    target: str = Field(min_length=1, max_length=120)
    category: str = "通用"
    aliases: list[str] = Field(default_factory=list)
    langs: dict[str, str] = Field(default_factory=dict)
    note: str = ""


class YouTubeSearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=20, ge=1, le=40)


class SubscriptionPatchIn(BaseModel):
    enabled: bool = True


class SubscriptionSyncIn(BaseModel):
    within_days: int | None = Field(default=None, ge=0, le=365)
    max_total: int | None = Field(default=None, ge=1, le=100)


class ScanIn(BaseModel):
    limit: int | None = Field(default=None, ge=1, le=60)


class KbBuildIn(BaseModel):
    refresh: bool = False
    focus: str = Field(default="", max_length=600)


class TopicUnderstandIn(BaseModel):
    text: str = Field(min_length=1, max_length=600)


class TopicDirection(BaseModel):
    summary: str = ""
    directions: list[str] = Field(default_factory=list)
    excludes: list[str] = Field(default_factory=list)
    note: str = Field(default="", max_length=600)


class TopicParseIn(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    confirmed: TopicDirection | None = None


class CookiesBrowserIn(BaseModel):
    browser: str = "chrome"


class CookiesPasteIn(BaseModel):
    content: str = ""


class SettingsIn(BaseModel):
    llm: dict[str, Any] | None = None
    pipeline: dict[str, Any] | None = None
    download: dict[str, Any] | None = None
    subtitle: dict[str, Any] | None = None
    discovery: dict[str, Any] | None = None
    translation: dict[str, Any] | None = None
    extract: dict[str, Any] | None = None


class TitlesTranslateIn(BaseModel):
    kind: str = Field(default="candidates")
    limit: int = Field(default=40, ge=1, le=100)


class SubtitleEditIn(BaseModel):
    index: int = Field(ge=1)
    text: str = Field(default="", max_length=400)
