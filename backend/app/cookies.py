"""YouTube cookies helpers: one-click export from a local browser, paste import
and a quick validity check. Keeps the configuration as simple as possible:
the user picks their browser, clicks once, and TubeLens writes a Netscape
cookies.txt managed by the app (data/cookies.txt)."""
from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import config, settings_store
from .utils import atomic_write_text

_BROWSERS: list[dict[str, Any]] = [
    {"id": "chrome", "name": "Google Chrome", "paths": ["/Applications/Google Chrome.app", "~/Applications/Google Chrome.app", "~/Library/Application Support/Google/Chrome"]},
    {"id": "safari", "name": "Safari", "paths": ["/Applications/Safari.app", "~/Library/Containers/com.apple.Safari"]},
    {"id": "edge", "name": "Microsoft Edge", "paths": ["/Applications/Microsoft Edge.app", "~/Library/Application Support/Microsoft Edge"]},
    {"id": "firefox", "name": "Firefox", "paths": ["/Applications/Firefox.app", "~/Library/Application Support/Firefox"]},
    {"id": "brave", "name": "Brave", "paths": ["/Applications/Brave Browser.app", "~/Library/Application Support/BraveSoftware/Brave-Browser"]},
    {"id": "chromium", "name": "Chromium", "paths": ["/Applications/Chromium.app", "~/Library/Application Support/Chromium"]},
    {"id": "vivaldi", "name": "Vivaldi", "paths": ["/Applications/Vivaldi.app", "~/Library/Application Support/Vivaldi"]},
    {"id": "opera", "name": "Opera", "paths": ["/Applications/Opera.app", "~/Library/Application Support/com.operasoftware.Opera"]},
]

_LOGIN_COOKIE_NAMES = {
    "SID", "HSID", "SSID", "APISID", "SAPISID", "LOGIN_INFO",
    "__Secure-1PSID", "__Secure-3PSID", "__Secure-1PAPISID", "__Secure-3PAPISID",
    "__Secure-1PSIDTS", "__Secure-3PSIDTS",
}


class CookieError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class _SilentLogger:
    """yt-dlp logger that keeps warnings/errors so failures can be explained."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def debug(self, msg):  # noqa: D401
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        self.messages.append(str(msg))

    def error(self, msg):
        self.messages.append(str(msg))

    def tail(self, n: int = 3) -> str:
        return " | ".join(m for m in self.messages[-n:] if m)[:260]


def installed_browsers() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for b in _BROWSERS:
        found = False
        for raw in b["paths"]:
            p = Path(raw).expanduser()
            if p.exists():
                found = True
                break
        out.append({"id": b["id"], "name": b["name"], "installed": found})
    return out


def _cookie_stats_from_file(path: Path) -> dict[str, Any]:
    total = 0
    youtube = 0
    login_names: set[str] = set()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return {"total": 0, "youtube": 0, "login": 0, "has_login": False, "path": str(path), "exists": False}
    for line in text.splitlines():
        if line.startswith("#HttpOnly_"):
            # yt-dlp / browser exports prefix HttpOnly cookies this way
            line = line[len("#HttpOnly_"):]
        elif not line or line.startswith("#") or "\t" not in line:
            continue
        if "\t" not in line:
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        total += 1
        domain = parts[0].lower()
        name = parts[5]
        if _site(domain, "youtube.com") or _site(domain, "google.com"):
            youtube += 1
            if _site(domain, "youtube.com") and _usable(line) and name in _LOGIN_COOKIE_NAMES:
                login_names.add(name)
    return {
        "total": total,
        "youtube": youtube,
        "login": len(login_names),
        "has_login": len(login_names) > 0,
        "path": str(path),
        "exists": True,
    }


def _stats_from_jar(jar: Any) -> dict[str, Any]:
    total = 0
    youtube = 0
    login_names: set[str] = set()
    for c in jar:
        total += 1
        domain = (getattr(c, "domain", "") or "").lower()
        name = getattr(c, "name", "") or ""
        if _site(domain, "youtube.com") or _site(domain, "google.com"):
            youtube += 1
            if name in _LOGIN_COOKIE_NAMES:
                login_names.add(name)
    return {"total": total, "youtube": youtube, "login": len(login_names), "has_login": bool(login_names)}


# Browser profile directories on macOS (used for a preflight readability check so
# permission problems can be explained instead of surfacing as "database not found").
_DARWIN_BROWSER_DIRS = {
    "brave": "BraveSoftware/Brave-Browser",
    "chrome": "Google/Chrome",
    "chromium": "Chromium",
    "edge": "Microsoft Edge",
    "firefox": "Firefox",
    "opera": "com.operasoftware.Opera",
    "vivaldi": "Vivaldi",
    "whale": "Naver/Whale",
}


def _darwin_browser_dir(browser: str) -> Path | None:
    if sys.platform != "darwin":
        return None
    rel = _DARWIN_BROWSER_DIRS.get(browser)
    if not rel:
        return None
    return Path.home() / "Library" / "Application Support" / rel


def _preflight_browser_dir(browser: str) -> None:
    """Check that the browser profile directory is readable; raise CookieError otherwise."""
    bdir = _darwin_browser_dir(browser)
    if bdir is None:
        return
    if not bdir.exists():
        raise CookieError(f"未找到 {browser} 的用户数据目录：{bdir}。请确认已安装该浏览器并至少启动过一次。")
    try:
        os.listdir(bdir)
    except OSError as exc:
        raise CookieError("系统限制读取所选浏览器，请改用已有文件或直接尝试公开访问。") from exc


def app_bundle_path() -> Path | None:
    """Locate the packaged TubeLens.app bundle (None when running from source)."""
    try:
        exe = Path(sys.executable).resolve()
    except Exception:
        return None
    for parent in exe.parents:
        if parent.suffix == ".app" and (parent / "Contents" / "MacOS").is_dir():
            return parent
    return None


def _heal_cookie_path() -> None:
    """Point settings back at data/cookies.txt when the saved path is gone.

    The project folder can be moved or renamed, which leaves ``cookies_file`` in the
    settings table pointing at a location that no longer exists; the managed file
    inside ``data/`` is still there, so silently re-point to it.
    """
    try:
        settings = settings_store.get_settings(include_secret=True)
        d = settings.get("download", {})
        if (d.get("cookies_mode") or "none") != "file":
            return
        raw = str(d.get("cookies_file") or "").strip()
        if not raw:
            return
        if Path(raw).expanduser().exists():
            return
        managed = config.cookies_file_path()
        if managed.exists() and managed.stat().st_size > 0:
            settings_store.update_settings(
                {"download": {"cookies_mode": "file", "cookies_file": str(managed)}}
            )
    except Exception:
        pass


def browser_access() -> dict[str, dict[str, Any]]:
    """For every installed browser, report whether its profile directory is readable.

    On macOS, apps without「完全磁盘访问权限」get EPERM when listing Chrome's data dir;
    surfacing that lets the UI explain how to fix it instead of failing opaquely.
    """
    out: dict[str, dict[str, Any]] = {}
    for b in installed_browsers():
        if not b["installed"]:
            continue
        bdir = _darwin_browser_dir(b["id"])
        if bdir is None or not bdir.exists():
            out[b["id"]] = {"readable": True, "error": ""}
            continue
        try:
            os.listdir(bdir)
            out[b["id"]] = {"readable": True, "error": ""}
        except OSError as exc:
            out[b["id"]] = {"readable": False, "error": f"{type(exc).__name__}: {exc.strerror or exc}"}
    return out


def _cookie_header_from_file(path: Path) -> str:
    # A cookie name can exist for both .google.com and .youtube.com; youtube.com wins.
    picked: dict[str, tuple[int, str]] = {}
    now = time.time()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        raise CookieError(f"无法读取 Cookies 文件：{exc}") from exc
    for line in text.splitlines():
        if line.startswith("#HttpOnly_"):
            # yt-dlp / browser exports prefix HttpOnly cookies this way
            line = line[len("#HttpOnly_"):]
        elif not line or line.startswith("#") or "\t" not in line:
            continue
        if "\t" not in line:
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _flag, _cpath, _secure, expires, name, value = parts[:7]
        dom = domain.lower()
        if not _site(dom, "youtube.com") and not _site(dom, "google.com"):
            continue
        try:
            exp = int(float(expires))
            if exp and exp < now:
                continue
        except Exception:
            pass
        if not name:
            continue
        rank = 2 if dom.endswith("youtube.com") else 1
        prev = picked.get(name)
        if prev is None or rank > prev[0]:
            picked[name] = (rank, value)
    return "; ".join(f"{name}={val}" for name, (_rank, val) in picked.items())


def youtube_cookie_header(settings: dict[str, Any] | None = None) -> str:
    """Build a Cookie header for youtube.com / google.com from the current cookie settings."""
    if settings is None:
        _heal_cookie_path()
    s = settings or settings_store.get_settings(include_secret=True)
    d = s.get("download", {})
    mode = d.get("cookies_mode") or "none"
    if mode == "file":
        p = Path(str(d.get("cookies_file") or "")).expanduser()
        if not p.exists():
            raise CookieError(f"Cookies 文件不存在：{p}")
        header = _cookie_header_from_file(p)
        if not header:
            raise CookieError("Cookies 文件里没有可用的 YouTube Cookies，请重新一键读取或粘贴。")
        return header
    if mode == "browser":
        browser = str(d.get("cookies_browser") or "chrome").lower()
        _preflight_browser_dir(browser)
        try:
            from yt_dlp import YoutubeDL  # type: ignore

            with YoutubeDL({"cookiesfrombrowser": (browser, None, None, None), "quiet": True, "no_warnings": True}) as ydl:
                pairs = [
                    f"{c.name}={c.value}"
                    for c in ydl.cookiejar
                    if (_site(c.domain or "", "youtube.com") or _site(c.domain or "", "google.com")) and c.value
                ]
        except CookieError:
            raise
        except Exception as exc:
            raise CookieError(f"读取浏览器 Cookies 失败：{str(exc)[:160]}") from exc
        if not pairs:
            raise CookieError("浏览器里没有找到 YouTube 的 Cookies。请先在浏览器登录 YouTube 后重试。")
        return "; ".join(pairs)
    raise CookieError("尚未配置 YouTube Cookies：请到「设置 → 下载与 Cookies」一键读取或粘贴 cookies.txt。")


def export_from_browser(browser: str) -> dict[str, Any]:
    """Use only the browser explicitly chosen by the user."""
    requested = (browser or "").strip().lower()
    try:
        from yt_dlp.cookies import SUPPORTED_BROWSERS  # type: ignore
    except Exception as exc:
        raise CookieError(f"yt-dlp 不可用：{exc}") from exc
    if requested not in SUPPORTED_BROWSERS:
        raise CookieError("不支持的浏览器，请选择 Chrome、Edge、Firefox、Brave、Safari 等常见浏览器。")

    return _export_from_single_browser(requested)


def _site(domain: str, root: str) -> bool:
    host = domain.removeprefix("#HttpOnly_").lower().lstrip(".")
    return host == root or host.endswith("." + root)


def _usable(line: str) -> bool:
    fields = line.split("\t")
    if len(fields) != 7 or not fields[6] or not _COOKIE_NAME_RE.fullmatch(fields[5]):
        return False
    domain, subdomains, path, secure, expiry = fields[:5]
    if any(v not in ("TRUE", "FALSE") for v in (subdomains, secure)) or not path.startswith("/"):
        return False
    if subdomains != ("TRUE" if domain.removeprefix("#HttpOnly_").startswith(".") else "FALSE"):
        return False
    if not expiry.isascii() or not expiry.isdigit() or len(expiry) > 12:
        return False
    return (not int(expiry) or int(expiry) > time.time()) and any(
        _site(domain, root) for root in ("youtube.com", "google.com")
    )


def _export_from_single_browser(browser: str) -> dict[str, Any]:
    """Read cookies from one specific browser and save them to data/cookies.txt."""
    from yt_dlp import YoutubeDL  # type: ignore

    _preflight_browser_dir(browser)

    config.ensure_dirs()
    logger = _SilentLogger()
    params = {
        "cookiesfrombrowser": (browser, None, None, None),
        "quiet": True,
        "no_warnings": False,
        "logger": logger,
    }
    try:
        with YoutubeDL(params) as ydl:
            jar = ydl.cookiejar
            stats = _stats_from_jar(jar)
            if stats["total"] == 0:
                extra = logger.tail()
                raise CookieError(
                    f"没有从 {browser} 读取到任何 Cookies。请确认浏览器已安装并在其中登录过 YouTube。"
                    + (f"（{extra}）" if extra else "")
                )
            if stats["youtube"] == 0:
                extra = logger.tail()
                raise CookieError(
                    f"在 {browser} 中没有找到 YouTube 的 Cookies。请先在该浏览器打开 youtube.com 并登录账号，然后重试。"
                    + (f"（{extra}）" if extra else "")
                )
            with tempfile.TemporaryDirectory(dir=config.DATA_DIR) as work:
                tmp = Path(work) / "import.txt"
                jar.save(str(tmp))
                content = tmp.read_text(encoding="utf-8")
    except CookieError:
        raise
    except Exception as exc:
        raise CookieError("所选浏览器读取失败。请确认已登录 YouTube，或直接导入已有文件。原配置未更改。") from exc
    return {**save_pasted(content), "browser": browser}


_COOKIE_NAME_RE = re.compile(r"^[A-Za-z0-9_\-.]+$")


def _lines_from_header(text: str) -> list[str]:
    """Convert a browser `Cookie:` request header into Netscape lines for .youtube.com."""
    raw = text.strip()
    if raw.lower().startswith("cookie:"):
        raw = raw.split(":", 1)[1]
    raw = " ".join(raw.split())
    out: list[str] = []
    for pair in raw.split(";"):
        if "=" not in pair:
            continue
        name, _, value = pair.partition("=")
        name = name.strip()
        if not name or not _COOKIE_NAME_RE.match(name):
            continue
        out.append(f".youtube.com\tTRUE\t/\tTRUE\t0\t{name}\t{value.strip()}")
    return out if len(out) >= 2 else []


def _lines_from_json(text: str) -> list[str]:
    """Convert a JSON cookie export (Cookie-Editor / EditThisCookie style) into Netscape lines."""
    try:
        data = json.loads(text)
    except Exception:
        return []
    if isinstance(data, dict):
        data = data.get("cookies") or []
    if not isinstance(data, list):
        return []
    out: list[str] = []
    for c in data:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        domain = str(c.get("domain") or c.get("host") or ".youtube.com").strip().lower()
        value = str(c.get("value") or "")
        if not _COOKIE_NAME_RE.fullmatch(name) or not domain:
            continue
        if any(ch in domain or ch in value for ch in ("\r", "\n", "\t")):
            continue
        subdomains = "TRUE" if domain.startswith(".") else "FALSE"
        path = str(c.get("path") or "/") or "/"
        if any(ch in path for ch in ("\r", "\n", "\t")):
            continue
        secure = "TRUE" if c.get("secure") else "FALSE"
        try:
            exp = int(float(c.get("expirationDate") or c.get("expires") or 0))
        except Exception:
            exp = 0
        out.append("\t".join([domain, subdomains, path, secure, str(max(exp, 0)), name, value]))
    return out


def save_pasted(content: str) -> dict[str, Any]:
    """Validate and save cookies pasted by the user.

    Accepts a Netscape cookies.txt, a JSON cookie export, or a browser `Cookie:` header.
    """
    if len(content or "") > 5 * 1024 * 1024:
        raise CookieError("文件过大，请仅导入 YouTube 条目。")
    text = (content or "").lstrip("\ufeff").strip()
    if not text:
        raise CookieError("请粘贴 cookies.txt 的内容。")
    lines = text.splitlines()
    cookie_lines = [
        ln for ln in lines
        if ln.strip()
        and (not ln.startswith("#") or ln.startswith("#HttpOnly_"))
        and "\t" in ln
        and len(ln.split("\t")) >= 7
    ]
    if not cookie_lines:
        cookie_lines = _lines_from_json(text) or _lines_from_header(text)
    if not cookie_lines:
        raise CookieError("内容不是有效的 Cookies：请粘贴 cookies.txt、JSON 导出，或浏览器里的 Cookie 请求头。")
    # A blank expiry is also valid for Netscape session cookies.
    normalized = []
    for line in cookie_lines:
        fields = line.split("\t")
        if len(fields) == 7 and not fields[4]:
            fields[4] = "0"
            line = "\t".join(fields)
        if _usable(line):
            normalized.append(line)
    cookie_lines = normalized
    if not any(_site(parts[0], "youtube.com") and parts[5] in _LOGIN_COOKIE_NAMES
               for parts in (line.split("\t") for line in cookie_lines)):
        raise CookieError("没有可用的 YouTube 登录条目，已保留原设置。请确认所选账号已登录、文件未过期。")
    config.ensure_dirs()
    out = config.cookies_file_path()
    header = "# Netscape HTTP Cookie File\n# Exported via TubeLens paste import\n\n"
    body = "\n".join(cookie_lines) + "\n"
    atomic_write_text(out, header + body)
    try:
        os.chmod(out, 0o600)
    except Exception:
        pass
    settings_store.update_settings({"download": {"cookies_mode": "file", "cookies_file": str(out)}})
    stats = _cookie_stats_from_file(out)
    stats.update({"ok": True, "saved_to": str(out)})
    return stats


def clear_cookies() -> dict[str, Any]:
    settings = settings_store.get_settings(include_secret=True)
    d = settings.get("download", {})
    managed = config.cookies_file_path()
    try:
        current = Path(str(d.get("cookies_file") or "")).expanduser()
        if current.exists() and current.resolve() == managed.resolve():
            current.unlink(missing_ok=True)
    except Exception:
        pass
    try:
        managed.unlink(missing_ok=True)
    except Exception:
        pass
    settings_store.update_settings({"download": {"cookies_mode": "none", "cookies_file": ""}})
    return {"ok": True}


def cookie_status() -> dict[str, Any]:
    _heal_cookie_path()
    settings = settings_store.get_settings(include_secret=True)
    d = settings.get("download", {})
    mode = d.get("cookies_mode") or "none"
    configured = settings_store.cookies_configured(settings)
    path_str = d.get("cookies_file") or ""
    if mode == "file" and path_str:
        p = Path(str(path_str)).expanduser()
        stats = _cookie_stats_from_file(p)
    elif mode == "browser":
        stats = {"total": 0, "youtube": 0, "login": 0, "has_login": False, "exists": False, "path": ""}
    else:
        stats = {"total": 0, "youtube": 0, "login": 0, "has_login": False, "exists": False, "path": ""}
    managed = config.cookies_file_path()
    return {
        "configured": configured,
        "mode": mode,
        "browser": d.get("cookies_browser") or "chrome",
        "managed_path": str(managed),
        "using_managed_file": bool(path_str) and str(Path(str(path_str)).expanduser().resolve()) == str(managed.resolve()),
        "stats": stats,
        "browsers": installed_browsers(),
        "access": browser_access(),
    }


def _run_verify(settings: dict[str, Any]) -> dict[str, Any]:
    from .discovery import friendly_ytdlp_error, ytdlp_common_args

    cmd = config.ytdlp_cmd() + ytdlp_common_args(settings) + [
        "--simulate", "--skip-download", "--no-playlist", "--no-warnings",
        "--print", "%(title)s", "https://www.youtube.com/watch?v=jNQXAC9IVRw",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, env=config.ytdlp_env())
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "检测超时：无法连接 YouTube，请检查网络或代理设置。"}
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode == 0 and out:
        return {"ok": True, "title": out.splitlines()[-1][:120], "message": "公开测试视频可访问，不能据此确认登录有效。"}
    raw = err or out
    low = raw.lower()
    if "sign in" in low or "not a bot" in low or "cookies" in low and "failed" in low:
        return {"ok": False, "error": "YouTube 仍要求登录验证：Cookies 可能已过期或没有包含登录态，请重新一键读取或重新粘贴。"}
    return {"ok": False, "error": friendly_ytdlp_error(raw)[:300]}


async def verify_cookies() -> dict[str, Any]:
    _heal_cookie_path()
    settings = settings_store.get_settings(include_secret=True)
    return await asyncio.to_thread(_run_verify, settings)
