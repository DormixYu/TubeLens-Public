"""Minimal OpenAI-compatible chat client used for translation and review."""
from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from .settings_store import is_llm_configured


class LLMError(Exception):
    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        truncated: bool = False,
    ):
        super().__init__(message)
        self.message = message
        self.retryable = retryable
        self.status_code = status_code
        # truncated=True: the model hit max_tokens before finishing its answer
        # (common with reasoning models that spend the budget on thinking).
        self.truncated = truncated


def _friendly_http_error(status: int, body: str) -> str:
    snippet = re.sub(r"\s+", " ", body or "")[:400]
    if status == 401:
        base = "模型服务鉴权失败（401）：API Key 无效或已过期。"
    elif status == 402:
        base = "模型服务返回 402：账户余额或额度不足。"
    elif status == 403:
        base = "模型服务拒绝访问（403）：请检查 Key 权限或模型是否可用。"
    elif status == 404:
        base = "模型服务返回 404：请检查 Base URL 与模型名称是否正确。"
    elif status == 429:
        base = "模型服务限流或额度不足（429），请稍后重试。"
    elif status >= 500:
        base = f"模型服务暂时不可用（{status}），请稍后重试。"
    else:
        base = f"模型服务返回错误（{status}）。"
    return f"{base} {snippet}".strip()


def extract_json(text: str) -> Any:
    """Parse JSON from an LLM reply that may contain markdown fences or prose."""
    if not text or not text.strip():
        raise LLMError("模型返回了空内容。", retryable=True)
    t = text.strip()
    # Strip markdown code fences.
    fence = re.match(r"^```(?:json|JSON)?\s*(.*?)\s*```$", t, flags=re.DOTALL)
    if fence:
        t = fence.group(1).strip()
    try:
        return json.loads(t)
    except Exception:
        pass
    # Try raw_decode from the first { or [.
    starts = [i for i in (t.find("{"), t.find("[")) if i >= 0]
    if starts:
        start = min(starts)
        try:
            obj, _ = json.JSONDecoder().raw_decode(t[start:])
            return obj
        except Exception:
            pass
        end = max(t.rfind("}"), t.rfind("]"))
        if end > start:
            candidate = t[start:end + 1]
            candidate = re.sub(r",\s*([}\]])", r"\1", candidate)
            try:
                return json.loads(candidate)
            except Exception:
                pass
    raise LLMError("模型返回内容不是合法 JSON，请转义字符串中的双引号，中文引用使用「」。")


class LLMClient:
    def __init__(self, llm_settings: dict[str, Any]):
        self.settings = llm_settings
        self.base_url = str(llm_settings.get("base_url") or "").rstrip("/")
        self.api_key = str(llm_settings.get("api_key") or "")
        self.model = str(llm_settings.get("model") or "")
        self.timeout = float(llm_settings.get("timeout") or 180)
        self.temperature = float(llm_settings.get("temperature", 0.2))

    @classmethod
    def from_settings(cls, settings: dict[str, Any]) -> "LLMClient":
        if not is_llm_configured(settings):
            raise LLMError("尚未配置翻译模型：请先到「设置 → 翻译模型」填写 Base URL、模型名称与 API Key。")
        return cls(settings["llm"])

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float | None = None,
        max_tokens: int = 4096,
        json_mode: bool = True,
    ) -> str:
        if not self.base_url or not self.model:
            raise LLMError("模型配置不完整：缺少 Base URL 或模型名称。")
        url = f"{self.base_url}/chat/completions"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        use_json = json_mode
        last_exc: Exception | None = None
        async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout, connect=20.0)) as client:
            for attempt in range(2):
                body = dict(payload)
                if use_json:
                    body["response_format"] = {"type": "json_object"}
                try:
                    resp = await client.post(url, headers=self._headers(), json=body)
                except httpx.TimeoutException:
                    raise LLMError(f"模型请求超时（{self.timeout:g} 秒）。", retryable=True)
                except httpx.HTTPError as exc:
                    raise LLMError(f"无法连接模型服务：{exc}", retryable=True)
                if resp.status_code >= 400:
                    text = resp.text
                    # Some OpenAI-compatible servers do not support response_format.
                    if use_json and resp.status_code == 400 and "response_format" in text.lower():
                        use_json = False
                        continue
                    retryable = resp.status_code in (408, 409, 425, 429) or resp.status_code >= 500
                    raise LLMError(_friendly_http_error(resp.status_code, text), retryable=retryable, status_code=resp.status_code)
                try:
                    data = resp.json()
                    choice = data["choices"][0]
                    message = choice["message"]
                    content = message.get("content")
                    if isinstance(content, list):
                        content = "".join(
                            part.get("text", "") if isinstance(part, dict) else str(part) for part in content
                        )
                    finish = str(choice.get("finish_reason") or "")
                    if content is None or not str(content).strip():
                        # Reasoning models (e.g. deepseek thinking modes) may burn the
                        # whole max_tokens budget on reasoning_content and return an
                        # empty answer with finish_reason="length".
                        if finish == "length" or message.get("reasoning_content"):
                            raise LLMError(
                                "模型把输出额度用在了思考过程上，正文为空（达到 max_tokens 上限被截断）。",
                                retryable=True,
                                truncated=True,
                            )
                        raise KeyError("content is None")
                    if finish == "length":
                        # Partial answer: surface it as truncation so callers can retry
                        # with a bigger budget or split the batch.
                        raise LLMError(
                            "模型输出达到 max_tokens 上限被截断，JSON 不完整。",
                            retryable=True,
                            truncated=True,
                        )
                    return str(content)
                except LLMError:
                    raise
                except Exception as exc:
                    last_exc = exc
                    raise LLMError(f"模型响应格式异常：{resp.text[:300]}", retryable=True)
        raise LLMError(f"模型调用失败：{last_exc}")


async def chat_json(
    client: LLMClient,
    messages: list[dict[str, str]],
    *,
    validator=None,
    temperature: float | None = None,
    max_tokens: int = 4096,
    attempts: int = 3,
    label: str = "模型",
) -> Any:
    """Call the model, parse JSON and optionally validate; retry on failures."""
    import asyncio

    msgs = list(messages)
    last_error = "未知错误"
    cur_max_tokens = max_tokens
    for attempt in range(attempts):
        raw: str | None = None
        truncated = False
        try:
            raw = await client.chat(msgs, temperature=temperature, max_tokens=cur_max_tokens, json_mode=True)
            data = extract_json(raw)
            if validator is not None:
                return validator(data)
            return data
        except LLMError as exc:
            last_error = exc.message
            truncated = bool(getattr(exc, "truncated", False))
            if not exc.retryable and exc.status_code is not None and exc.status_code < 500 and exc.status_code != 429:
                raise
        except Exception as exc:  # validation errors
            last_error = str(exc)
        if attempt < attempts - 1:
            await asyncio.sleep(0.8 * (attempt + 1))
            if truncated:
                # The answer was cut off by max_tokens (reasoning models spend a lot
                # of budget on thinking), not wrong: retry with a larger budget.
                cur_max_tokens = min(16384, max(cur_max_tokens * 2, cur_max_tokens + 600))
                continue
            correction = (
                f"上一次输出不符合要求：{last_error[:300]}。请重新输出，严格遵守格式要求，"
                "只输出合法 JSON，不要输出解释或 Markdown 代码块。"
            )
            if raw is not None:
                msgs = list(messages) + [
                    {"role": "assistant", "content": raw[:6000]},
                    {"role": "user", "content": correction},
                ]
            else:
                msgs = list(messages) + [{"role": "user", "content": correction}]
    raise LLMError(f"{label}连续 {attempts} 次输出不符合要求：{last_error}", truncated=truncated)


async def test_llm_connection(llm_settings: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    client = LLMClient(llm_settings)
    reply = await client.chat(
        [
            {"role": "system", "content": "你是一个连接测试助手，只回复用户要求的内容。"},
            {"role": "user", "content": "请只回复四个字：连接成功"},
        ],
        temperature=0.0,
        max_tokens=512,
        json_mode=False,
    )
    elapsed = int((time.perf_counter() - started) * 1000)
    return {"ok": True, "reply": reply.strip()[:80], "latency_ms": elapsed, "model": client.model}
