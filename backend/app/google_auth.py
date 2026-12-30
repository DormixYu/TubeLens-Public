"""Desktop OAuth for YouTube read-only requests. No credentials are passed to yt-dlp."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import sys
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from . import config, db
from .settings_store import get_settings
from .utils import atomic_write_text

SCOPE = "https://www.googleapis.com/auth/youtube.readonly"
TOKEN = "https://oauth2.googleapis.com/token"
SERVICE = "com.tubelens.desktop.youtube"


class GoogleError(Exception):
    pass


def _keychain():
    from keyring.backends.macOS import Keyring
    return Keyring()


def _client() -> httpx.AsyncClient:
    proxy = get_settings(include_secret=True)["download"].get("proxy")
    return httpx.AsyncClient(timeout=25, proxy=proxy or None, follow_redirects=False)


async def _request(url: str, *, form=None, params=None, token=None) -> dict:
    try:
        async with _client() as client:
            if form is not None:
                response = await client.post(url, data=form)
            else:
                response = await client.get(url, params=params, headers={"Authorization": f"Bearer {token}"})
            body = response.json() if response.content else {}
    except (httpx.HTTPError, ValueError) as exc:
        raise GoogleError("Google 服务连接失败，请检查网络和代理。") from exc
    if not isinstance(body, dict):
        raise GoogleError("Google 返回格式异常。")
    if response.is_success:
        return body
    error = body.get("error")
    if error == "invalid_grant" or response.status_code == 401:
        raise GoogleError("Google 授权已失效，请断开并重新授权。")
    if error == "invalid_client":
        raise GoogleError("请重新导入有效的桌面应用 OAuth 客户端 JSON。")
    if response.status_code in (403, 429):
        raise GoogleError("Google 拒绝请求，请检查 YouTube Data API v3 是否启用、只读权限与配额。")
    raise GoogleError(f"Google 请求失败（HTTP {response.status_code}）。")


class GoogleAuth:
    def __init__(self):
        self.server = None
        self.pending = None
        self.timer = None
        self.error = ""
        self.session = None
        self.access = ""
        self.expires = 0.0
        self.lock = asyncio.Lock()
        self.generation = 0

    @property
    def marker(self):
        return config.DATA_DIR / "google-account"

    @property
    def connected(self) -> bool:
        return bool(self.session or (sys.platform == "darwin" and self.marker.is_file()))

    def status(self) -> dict:
        return {"connected": self.connected, "pending": bool(self.pending), "error": self.error,
                "persistent": sys.platform == "darwin"}

    def cancel(self, reason: str = "") -> None:
        if self.server:
            self.server.close()
        if self.timer:
            self.timer.cancel()
        self.pending = self.server = self.timer = None
        self.error = reason

    async def start(self, config_json: dict) -> str:
        installed = config_json.get("installed")
        if not isinstance(installed, dict):
            raise GoogleError("请选择 Google Cloud 的「桌面应用」JSON，不支持 Web 客户端或服务账号。")
        cid, secret = installed.get("client_id"), installed.get("client_secret", "")
        if not isinstance(cid, str) or not re.fullmatch(r"[\w-]{3,240}\.apps\.googleusercontent\.com", cid):
            raise GoogleError("客户端 ID 格式有误。")
        if not isinstance(secret, str) or len(secret) > 500:
            raise GoogleError("客户端配置无效。")
        async with self.lock:
            if self.connected:
                raise GoogleError("请先断开当前 Google 授权。")
            self.cancel()
            verifier = secrets.token_urlsafe(64)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
            state = secrets.token_urlsafe(32)
            self.server = await asyncio.start_server(self._callback, "127.0.0.1", 0, limit=16384)
            port = self.server.sockets[0].getsockname()[1]
            redirect = f"http://127.0.0.1:{port}/"
            self.pending = {"client_id": cid, "client_secret": secret, "state": state,
                            "code_verifier": verifier, "redirect_uri": redirect}
            self.timer = asyncio.get_running_loop().call_later(300, self.cancel, "授权超时，请重新连接。")
            return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
                "client_id": cid, "response_type": "code", "redirect_uri": redirect,
                "access_type": "offline", "scope": SCOPE, "prompt": "consent",
                "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            })

    async def _callback(self, reader, writer) -> None:
        message = "授权请求无效或已过期，请返回 TubeLens 重试。"
        ok = False
        try:
            header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
            method, target, _ = header.split(b"\r\n", 1)[0].decode("ascii").split()
            url = urlsplit(target)
            query = parse_qs(url.query)
            async with self.lock:
                pending = self.pending
                if (method == "GET" and url.path == "/" and pending and
                        secrets.compare_digest(query.get("state", [""])[0].encode(), pending["state"].encode())):
                    self.server.close()
                    self.timer.cancel()
                    try:
                        code = query.get("code", [""])[0]
                        if not code:
                            raise GoogleError("未授予 YouTube 只读权限。")
                        await self._exchange(pending, code)
                        message = "Google 授权成功。请返回 TubeLens，在兴趣主题中读取关注频道。"
                        ok = True
                    except GoogleError as exc:
                        message = str(exc)
                    finally:
                        self.cancel("" if ok else message)
        except (ValueError, OSError, asyncio.TimeoutError, asyncio.LimitOverrunError, asyncio.IncompleteReadError):
            pass
        finally:
            status = "200 OK" if ok else "400 Bad Request"
            writer.write((f"HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\n"
                          f"Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nConnection: close\r\n\r\n{message}").encode())
            writer.close()

    async def _exchange(self, pending: dict, code: str) -> None:
        client = {k: pending[k] for k in ("client_id", "client_secret") if pending[k]}
        data = await _request(TOKEN, form={**client, "grant_type": "authorization_code", "code": code,
                              "code_verifier": pending["code_verifier"], "redirect_uri": pending["redirect_uri"]})
        if SCOPE not in data.get("scope", "").split() or not data.get("refresh_token") or not data.get("access_token"):
            raise GoogleError("未获得完整的 YouTube 只读授权，请重新同意授权。")
        session = {**client, "refresh_token": data["refresh_token"]}
        if sys.platform == "darwin":
            account = secrets.token_hex(16)
            try:
                await asyncio.to_thread(_keychain().set_password, SERVICE, account, json.dumps(session))
                atomic_write_text(self.marker, account)
            except Exception as exc:
                raise GoogleError("无法保存到 macOS 钥匙串，请允许访问后重试。") from exc
        self.session = session
        self.generation += 1
        self._cache(data)

    def _cache(self, data: dict) -> None:
        if not data.get("access_token"):
            raise GoogleError("未收到 Google 访问令牌。")
        self.access = data["access_token"]
        self.expires = time.monotonic() + int(data.get("expires_in", 3600)) - 90

    async def _credentials(self) -> dict:
        if not self.connected:
            raise GoogleError("请先连接 Google。")
        if not self.session:
            try:
                raw = await asyncio.to_thread(_keychain().get_password, SERVICE, self.marker.read_text())
                self.session = json.loads(raw)
            except Exception as exc:
                raise GoogleError("无法读取钥匙串，请检查权限或断开并重新连接。") from exc
        return self.session

    async def api(self, method: str, **params) -> dict:
        async with self.lock:
            session = await self._credentials()
            if time.monotonic() >= self.expires:
                self._cache(await _request(TOKEN, form={**session, "grant_type": "refresh_token"}))
            token, generation = self.access, self.generation
        data = await _request("https://www.googleapis.com/youtube/v3/" + method, params=params, token=token)
        if generation != self.generation:
            raise GoogleError("Google 授权已变更，请重新加载。")
        return data

    async def disconnect(self) -> str:
        async with self.lock:
            self.cancel()
            warning = ""
            if self.connected:
                try:
                    session = await self._credentials()
                    await _request("https://oauth2.googleapis.com/revoke", form={"token": session["refresh_token"]})
                except GoogleError:
                    warning = "未确认远端撤销，请在 Google 账号的第三方连接中移除 TubeLens。"
                if self.marker.exists():
                    try:
                        await asyncio.to_thread(_keychain().delete_password, SERVICE, self.marker.read_text())
                    except Exception:
                        warning += " 钥匙串记录未能清除，请检查系统钥匙串。"
                    self.marker.unlink(missing_ok=True)
            self.generation += 1
            self.session = None
            self.access, self.expires = "", 0
            db.execute("DELETE FROM google_channels")
            return warning


google = GoogleAuth()
