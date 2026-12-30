"""Runtime paths, tool discovery and global constants for TubeLens."""
from __future__ import annotations

import functools
import glob
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT_DIR / "backend"
FRONTEND_DIST = ROOT_DIR / "frontend" / "dist"
ASSETS_DIR = BACKEND_DIR / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"

DATA_DIR = Path(os.environ.get("TUBELENS_DATA_DIR", str(ROOT_DIR / "data"))).expanduser().resolve()
LIBRARY_DIR = DATA_DIR / "library"
EXPORTS_DIR = DATA_DIR / "exports"
WORK_DIR = DATA_DIR / "work"
DB_PATH = DATA_DIR / "tubelens.db"

HOST = os.environ.get("TUBELENS_HOST", "127.0.0.1")
PORT = int(os.environ.get("TUBELENS_PORT", "8787"))

BUNDLED_FONT = FONTS_DIR / "NotoSansSC-Medium.otf"
BUNDLED_FONT_FAMILY = "Noto Sans CJK SC"
SYSTEM_FONT_FAMILY = "Hiragino Sans GB"
PINGFANG_FAMILY = "PingFang SC"

# Where downloaded model weights (e.g. faster-whisper) and generated cookies live.
MODELS_DIR = DATA_DIR / "models"


def cookies_file_path() -> Path:
    return DATA_DIR / "cookies.txt"


def ensure_dirs() -> None:
    for p in (DATA_DIR, LIBRARY_DIR, EXPORTS_DIR, WORK_DIR, MODELS_DIR):
        p.mkdir(parents=True, exist_ok=True)


@functools.lru_cache(maxsize=1)
def find_pingfang_font() -> Path | None:
    """Locate Apple's PingFang SC font collection on this Mac.

    macOS keeps PingFang in an asset bundle on recent versions, so the file is
    not always at a fixed path. We probe the common locations and asset dirs.
    """
    candidates: list[Path] = []
    env_font = os.environ.get("TUBELENS_PINGFANG_FONT")
    if env_font:
        candidates.append(Path(env_font).expanduser())
    candidates += [
        FONTS_DIR / "PingFang.ttc",
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/System/Library/Fonts/Supplemental/PingFang.ttc"),
        Path("/Library/Fonts/PingFang.ttc"),
        Path.home() / "Library/Fonts/PingFang.ttc",
    ]
    for pattern in (
        "/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*/AssetData/PingFang.ttc",
        "/System/Library/AssetsV2/com_apple_MobileAsset_Font*/*/*/AssetData/PingFang.ttc",
    ):
        try:
            candidates += [Path(p) for p in sorted(glob.glob(pattern))]
        except Exception:
            pass
    for p in candidates:
        try:
            if p.exists() and p.stat().st_size > 100_000:
                return p
        except Exception:
            continue
    return None


def is_pingfang(font_file: Path | None, family: str | None = None) -> bool:
    if family == PINGFANG_FAMILY:
        return True
    return bool(font_file and "pingfang" in font_file.name.lower())


@functools.lru_cache(maxsize=1)
def _ffmpeg_has_libass(path: str) -> bool:
    try:
        out = subprocess.run(
            [path, "-hide_banner", "-filters"],
            capture_output=True, text=True, timeout=15,
        )
        return " ass " in (out.stdout + out.stderr) or " subtitles " in (out.stdout + out.stderr)
    except Exception:
        return False


@functools.lru_cache(maxsize=1)
def ytdlp_env() -> dict[str, str]:
    """Environment for yt-dlp subprocesses.

    yt-dlp spawns Node/Deno to solve YouTube's JS challenges. An inherited
    NODE_OPTIONS (e.g. an IDE sandbox preload shim) can break that child
    process, so it is removed for yt-dlp only.
    """
    env = os.environ.copy()
    env.pop("NODE_OPTIONS", None)
    return env


def get_ffmpeg_bin() -> str:
    """Return an ffmpeg binary that supports libass subtitle rendering.

    Homebrew's default ffmpeg build on macOS often ships without libass, so the
    bundled imageio-ffmpeg binary is preferred whenever it has the ass filter.
    """
    candidates: list[str] = []
    env_bin = os.environ.get("FFMPEG_BIN")
    if env_bin:
        candidates.append(env_bin)
    try:
        import imageio_ffmpeg  # type: ignore

        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass
    system = shutil.which("ffmpeg")
    if system:
        candidates.append(system)
    seen: set[str] = set()
    for c in candidates:
        if not c or c in seen or not Path(c).exists():
            continue
        seen.add(c)
        if _ffmpeg_has_libass(c):
            return c
    for c in candidates:
        if c and Path(c).exists():
            return c
    return candidates[0] if candidates else "ffmpeg"


@functools.lru_cache(maxsize=8)
def _ffmpeg_has_decoder(path: str, decoder: str) -> bool:
    try:
        out = subprocess.run(
            [path, "-hide_banner", "-decoders"],
            capture_output=True, text=True, timeout=15,
        )
        text = out.stdout + out.stderr
        return any(line.split()[1:2] == [decoder] for line in text.splitlines() if line.strip())
    except Exception:
        return False


def ffmpeg_decode_bin(prefer_decoder: str | None = None) -> str:
    """Pick the fastest ffmpeg build for decoding video frames (OCR sampling).

    The bundled imageio-ffmpeg binary has no libdav1d, so 4K AV1 video (YouTube's
    default high-quality codec) decodes only ~1 frame/s there. A system ffmpeg
    with libdav1d is several times faster, so prefer it for frame extraction and
    keep the bundled binary (with libass) for subtitle burning.
    """
    bundled = get_ffmpeg_bin()
    candidates: list[str] = []
    for c in (shutil.which("ffmpeg"), "/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", bundled):
        if c and Path(c).exists() and c not in candidates:
            candidates.append(c)
    if prefer_decoder:
        for c in candidates:
            if _ffmpeg_has_decoder(c, prefer_decoder):
                return c
    for c in candidates:
        if c != bundled:
            return c
    return bundled


@functools.lru_cache(maxsize=1)
def ffmpeg_has_libass() -> bool:
    return _ffmpeg_has_libass(get_ffmpeg_bin())


@functools.lru_cache(maxsize=1)
def get_ffprobe_bin() -> str | None:
    env_bin = os.environ.get("FFPROBE_BIN")
    if env_bin and Path(env_bin).exists():
        return env_bin
    return shutil.which("ffprobe")


@functools.lru_cache(maxsize=1)
def ffmpeg_version() -> str:
    try:
        out = subprocess.run(
            [get_ffmpeg_bin(), "-version"], capture_output=True, text=True, timeout=15
        )
        first = (out.stdout or out.stderr).splitlines()[0] if (out.stdout or out.stderr) else ""
        return first.replace("ffmpeg version ", "").split(" Copyright")[0].strip()
    except Exception:
        return "unknown"


@functools.lru_cache(maxsize=1)
def ytdlp_version() -> str:
    try:
        import yt_dlp  # type: ignore

        return getattr(yt_dlp.version, "__version__", "unknown")
    except Exception:
        return "unknown"


def ytdlp_cmd() -> list[str]:
    """Command prefix to run yt-dlp from the current interpreter."""
    return [sys.executable, "-m", "yt_dlp"]


# Common Chinese-capable font families on macOS, offered in settings.
FONT_CHOICES: list[str] = [
    "PingFang SC",
    "Hiragino Sans GB",
    "Heiti SC",
    "STHeiti",
    "Songti SC",
    "Kaiti SC",
    "Arial Unicode MS",
    "Noto Sans CJK SC",
]


def font_family_from_file(path: Path) -> str:
    """Read the internal family name of a font file (falls back to the file stem)."""
    try:
        from fontTools.ttLib import TTCollection, TTFont  # type: ignore

        if path.suffix.lower() in (".ttc", ".otc"):
            coll = TTCollection(str(path), lazy=True)
            if coll.fonts:
                return coll.fonts[0]["name"].getBestFamilyName() or path.stem
        font = TTFont(str(path), lazy=True, fontNumber=0)
        return font["name"].getBestFamilyName() or path.stem
    except Exception:
        return path.stem


def resolve_font(settings: dict[str, Any] | None = None) -> tuple[Path | None, str]:
    """Font (file, family) honouring ``subtitle.font_family`` / ``subtitle.font_file``.

    A custom font file wins (its family name is read from the file); a custom family
    name is used as-is (system font); otherwise fall back to PingFang / bundled Noto.
    """
    sub = ((settings or {}).get("subtitle") or {}) if isinstance(settings, dict) else {}
    custom_file = str(sub.get("font_file") or "").strip()
    custom_family = str(sub.get("font_family") or "").strip()
    if custom_file:
        p = Path(custom_file).expanduser()
        if p.exists():
            return p, (custom_family or font_family_from_file(p))
    if custom_family:
        return None, custom_family
    return get_font()


def burn_fonts_for(settings: dict[str, Any] | None = None) -> list[Path]:
    """Fonts exposed to libass: the chosen font plus PingFang / bundled Noto as fallbacks."""
    out: list[Path] = []
    font, _ = resolve_font(settings)
    if font:
        out.append(font)
    pf = find_pingfang_font()
    if pf is not None and pf not in out:
        out.append(pf)
    if BUNDLED_FONT.exists() and BUNDLED_FONT not in out:
        out.append(BUNDLED_FONT)
    return out


@functools.lru_cache(maxsize=1)
def get_font() -> tuple[Path | None, str]:
    """Return (font file path, font family name) used for ASS burn-in.

    PingFang SC (Apple's system Chinese font) is always preferred when present,
    as requested for the "精校中字" look; otherwise fall back to the bundled
    Noto Sans CJK SC so other platforms still render Chinese correctly.
    """
    pf = find_pingfang_font()
    if pf is not None:
        return pf, PINGFANG_FAMILY
    if BUNDLED_FONT.exists():
        return BUNDLED_FONT, BUNDLED_FONT_FAMILY
    for ext in ("*.otf", "*.ttf", "*.ttc"):
        for p in sorted(FONTS_DIR.glob(ext)):
            return p, p.stem
    return None, SYSTEM_FONT_FAMILY


def burn_fonts() -> list[Path]:
    """All font files that should be exposed to libass during burn-in."""
    out: list[Path] = []
    pf = find_pingfang_font()
    if pf is not None:
        out.append(pf)
    if BUNDLED_FONT.exists() and BUNDLED_FONT not in out:
        out.append(BUNDLED_FONT)
    return out


def font_source() -> str:
    pf = find_pingfang_font()
    if pf is not None:
        return "system-pingfang"
    if BUNDLED_FONT.exists():
        return "bundled-noto"
    return "none"
