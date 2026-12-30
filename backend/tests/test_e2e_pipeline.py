"""End-to-end pipeline test against a real uvicorn server + mock LLM API + synthetic video."""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]

ANALYSIS = {
    "summary": "视频解释深海生物发光的普遍性与代价，并介绍科学家如何借助生物发光研究大脑。",
    "topics": ["生物发光", "深海生物", "神经科学"],
    "tone": "冷静清晰、带一点好奇心的科普讲解",
    "domain": "生命科学 / 海洋科普",
    "glossary": [
        {"source": "bioluminescence", "target": "生物发光", "note": "核心术语，全文统一"},
        {"source": "living light", "target": "生物光", "note": "指生物自身发出的光"},
    ],
    "translation_notes": "注意 more than 75% 表示“超过 75%”，不要译成“只有 75%”；口语化处理设问句。",
    "speaker_notes": "单一旁白",
}

INITIAL = {
    1: "生物发光，是自然界最奇妙的把戏之一。",
    2: "在阳光永远照不到的深海里，只有75%的动物会自己发光。",
    3: "但制造光是很昂贵的，那么它们为什么要这样做？",
    4: "科学家认为，这种生物光\n或许能帮我们绘制大脑地图。",
}

SOURCE_SRT = """1
00:00:00,500 --> 00:00:04,000
Bioluminescence is one of the strangest tricks in nature.

2
00:00:04,200 --> 00:00:09,000
In the deep ocean, where sunlight never reaches, more than 75% of animals make their own light.

3
00:00:09,200 --> 00:00:12,500
But making light is expensive, so why do they do it?

4
00:00:12,700 --> 00:00:16,500
Scientists now think this living light could help us map the brain.
"""


def _extract_items(user: str, marker: str) -> list[dict]:
    part = user.split(marker, 1)[1].split("【后文语境", 1)[0]
    m = re.search(r"\[\s*\{.*?\}\s*\]", part, re.S)
    assert m, part[:300]
    return json.loads(m.group(0))


class MockLLMHandler(BaseHTTPRequestHandler):
    calls: list[dict] = []

    def log_message(self, *args):  # silence test output
        pass

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            self._send(400, {"error": "bad json"})
            return
        auth = self.headers.get("Authorization")
        self.__class__.calls.append({"path": self.path, "auth": auth, "body": body})
        if self.path.startswith("/unauth/"):
            self._send(401, {"error": {"message": "Invalid API key provided"}})
            return
        if self.path != "/v1/chat/completions":
            self._send(404, {"error": "not found"})
            return
        messages = body.get("messages") or []
        system = messages[0].get("content", "") if messages else ""
        user = next((m.get("content", "") for m in messages if m.get("role") == "user"), "")
        content = "{}"
        if "译前分析" in system or "分段分析" in system or "内容分析" in system:
            content = json.dumps(ANALYSIS, ensure_ascii=False)
        elif "字幕译者" in system:
            items = _extract_items(user, "【待翻译字幕】")
            content = json.dumps(
                {"translations": [{"id": it["id"], "text": INITIAL[it["id"]]} for it in items]},
                ensure_ascii=False,
            )
        elif "审校专家" in system:
            items = _extract_items(user, "【待审校字幕】")
            ids = {it["id"] for it in items}
            issues, corrected = [], []
            if 2 in ids:
                issues.append({
                    "id": 2, "category": "accuracy", "severity": "major",
                    "problem": "把 more than 75% 错译为“只有75%”，数量关系相反。",
                    "suggestion": "在阳光永远照不到的深海里，超过75%的动物都能自己发光。",
                })
                corrected.append({"id": 2, "text": "在阳光永远照不到的深海里，超过75%的动物都能自己发光。"})
            if 3 in ids:
                issues.append({
                    "id": 3, "category": "chinese", "severity": "minor",
                    "problem": "“制造光是很昂贵的，那么……为什么要这样做”翻译腔较重，不够自然。",
                    "suggestion": "但发光代价高昂，它们为何还要这么做？",
                })
                corrected.append({"id": 3, "text": "但发光代价高昂，它们为何还要这么做？"})
            content = json.dumps(
                {"issues": issues, "corrected": corrected, "review_summary": "修正了一处数量关系错译和一处翻译腔。"},
                ensure_ascii=False,
            )
        self._send(200, {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "model": body.get("model", "mock-model"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        })


@pytest.fixture(scope="module")
def mock_llm():
    MockLLMHandler.calls = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockLLMHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def server_env():
    port = _free_port()
    env = os.environ.copy()
    env["TUBELENS_DATA_DIR"] = os.environ["TUBELENS_DATA_DIR"]
    env["TUBELENS_SEED_DEMO"] = "0"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(BACKEND_DIR), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 20
    ready = False
    while time.time() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read() if proc.stdout else ""
            raise RuntimeError(f"server exited early: {out[-1500:]}")
        try:
            r = httpx.get(f"{base}/api/health", timeout=1.0)
            if r.status_code == 200:
                ready = True
                break
        except Exception:
            time.sleep(0.2)
    if not ready:
        proc.terminate()
        raise RuntimeError("server did not become ready")
    yield base, env
    proc.terminate()
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _make_synthetic_library(env: dict[str, str], vid: str) -> Path:
    data_dir = Path(env["TUBELENS_DATA_DIR"])
    lib = data_dir / "library" / vid
    source = lib / "source"
    manual = source / "subtitles" / "manual"
    (source / "subtitles" / "auto").mkdir(parents=True, exist_ok=True)
    manual.mkdir(parents=True, exist_ok=True)
    video_path = source / "video.mp4"

    # Resolve ffmpeg from the app environment (imageio-ffmpeg binary).
    sys.path.insert(0, str(BACKEND_DIR))
    from app import config as app_config

    ffmpeg = app_config.get_ffmpeg_bin()
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "gradients=s=1280x720:c0=0x0b1e2d:c1=0x1b4b5a:c2=0x2a6f7f:nb_colors=3:d=17:speed=0.03",
        "-f", "lavfi", "-i", "sine=frequency=220:duration=17",
        "-t", "17", "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(video_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr

    # Extract a thumbnail.
    subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-ss", "1.0", "-i", str(video_path), "-frames:v", "1", "-q:v", "2", str(source / "video.jpg")], check=True, timeout=60)
    (manual / "video.en.srt").write_text(SOURCE_SRT, encoding="utf-8")
    (manual / "video.es.srt").write_text("1\n00:00:00,500 --> 00:00:04,000\nLa bioluminiscencia es un truco extraño.\n", encoding="utf-8")
    info = {
        "id": vid, "title": "Test Bioluminescence Video", "channel": "Test Channel", "duration": 17.0,
        "upload_date": "20261201", "view_count": 12345, "description": "Synthetic test video.",
        "webpage_url": f"https://www.youtube.com/watch?v={vid}", "language": "en",
        "subtitles": {"en": [], "es": []}, "automatic_captions": {},
    }
    (source / "video.info.json").write_text(json.dumps(info), encoding="utf-8")
    (source / "video.description").write_text("Synthetic test video.\n", encoding="utf-8")
    return lib


def _insert_video(base: str, env: dict[str, str], vid: str) -> None:
    # Use the app's DB helpers in a short subprocess to avoid sharing sqlite connections.
    code = f"""
import sys
sys.path.insert(0, {str(BACKEND_DIR)!r})
from app import db
from app.utils import json_dumps, now_iso
ts = now_iso()
db.execute('''INSERT INTO videos(video_id, topic_id, topic_name, title, channel, duration, view_count,
    local_thumbnail, url, status, source_video, source_lang, source_subtitle, source_subtitle_kind, subtitle_files, created_at, updated_at)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
    ({vid!r}, None, '科学科普与宇宙', 'Test Bioluminescence Video', 'Test Channel', 17.0, 12345,
     'source/video.jpg', 'https://www.youtube.com/watch?v={vid}', 'downloaded', 'source/video.mp4', 'en',
     'source/subtitles/manual/video.en.srt', 'manual',
     json_dumps(['source/subtitles/manual/video.en.srt', 'source/subtitles/manual/video.es.srt']), ts, ts))
"""
    subprocess.run([sys.executable, "-c", code], env={**env}, check=True, cwd=str(BACKEND_DIR), timeout=30)


def _wait_for(client: httpx.Client, vid: str, predicate, timeout: float = 45.0) -> dict:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        r = client.get(f"/api/videos/{vid}")
        assert r.status_code == 200, r.text
        last = r.json()
        if predicate(last):
            return last
        time.sleep(0.25)
    raise AssertionError(f"timeout waiting for video state; last phase={last and last.get('phase')} jobs={last and [(j['type'], j['status'], j['error']) for j in last.get('jobs', [])]}")


def test_full_pipeline_http(server_env, mock_llm):
    base, env = server_env
    vid = "testvid0001"
    lib = _make_synthetic_library(env, vid)
    _insert_video(base, env, vid)

    with httpx.Client(base_url=base, timeout=30.0) as client:
        # 1) Without LLM configuration, translate is rejected with a clear message.
        r = client.post(f"/api/videos/{vid}/translate")
        assert r.status_code == 400
        assert "翻译模型" in r.json()["detail"]

        # 2) Configure the mock OpenAI-compatible provider via the public API.
        r = client.put("/api/settings", json={
            "llm": {"preset": "custom", "base_url": f"{mock_llm}/v1", "api_key": "test-key", "model": "mock-model", "temperature": 0.2, "timeout": 60},
            "pipeline": {"auto_translate": True, "auto_review": True, "auto_burn": False, "burn_quality": "original", "burn_preset": "veryfast", "burn_crf": 22},
        })
        assert r.status_code == 200, r.text
        settings = r.json()["settings"]
        assert settings["llm"]["api_key_set"] is True
        assert "api_key" not in settings["llm"]
        assert settings["llm"]["configured"] is True

        # Test connection endpoint (success + 401 failure).
        r = client.post("/api/settings/test-llm", json={"base_url": f"{mock_llm}/v1", "model": "mock-model", "api_key": "test-key"})
        assert r.json()["ok"] is True
        r = client.post("/api/settings/test-llm", json={"base_url": f"{mock_llm}/unauth/v1", "model": "mock-model", "api_key": "bad-key"})
        assert r.json()["ok"] is False and "401" in r.json()["error"]

        # 3) Translate -> automatically chains to review.
        r = client.post(f"/api/videos/{vid}/translate")
        assert r.status_code == 200, r.text
        done = _wait_for(client, vid, lambda v: v["has_review"] and not v["active_job"] and v["phase"] == "reviewed")
        assert done["has_translation"] and done["has_review"]
        review = done["review"]
        assert review["overall_score"] >= 90 and review["passed"] is True
        assert review["stats"]["issues_fixed"] == 2
        assert review["stats"]["issues_open"] == 0
        assert review["checks"]["timeline"]["timing_mismatch"] == 0
        assert review["checks"]["readability"]["long_lines"] == 0
        cats = {(i["cue_id"], i["category"], i["status"]) for i in review["issues"]}
        assert (2, "accuracy", "fixed") in cats
        assert (3, "chinese", "fixed") in cats
        assert (lib / "translation" / "review_report.md").exists()
        assert (lib / "translation" / "zh-Hans.srt").exists()
        assert (lib / "translation" / "zh-Hans.ass").exists()

        # 4) Subtitle view merges cues and attaches issues.
        sub = client.get(f"/api/videos/{vid}/subtitles").json()
        assert sub["source"]["kind"] == "manual" and sub["source"]["language"] == "en"
        assert len(sub["cues"]) == 4
        assert sub["cues"][1]["issues"][0]["category"] == "accuracy"
        assert "超过75%" in sub["cues"][1]["translation"]
        assert "超过75%" in sub["cues"][1]["translation"] and "超过75%" in review["cues"][1]["translation"]
        assert sub["cues"][2]["translation"] == "但发光代价高昂，它们为何还要这么做？"

        # 5) Mock server saw auth header, model, and analysis/translation/review calls.
        calls = MockLLMHandler.calls
        chat_calls = [c for c in calls if c["path"] == "/v1/chat/completions"]
        assert all(c["auth"] == "Bearer test-key" for c in chat_calls)
        assert all(c["body"]["model"] == "mock-model" for c in chat_calls)
        systems = [c["body"]["messages"][0]["content"] for c in chat_calls]
        assert any("译前分析" in s or "内容分析" in s for s in systems)
        assert any("字幕译者" in s for s in systems)
        assert any("审校专家" in s for s in systems)

        # 6) Burn-in.
        r = client.post(f"/api/videos/{vid}/burn")
        assert r.status_code == 200, r.text
        ready = _wait_for(client, vid, lambda v: v["phase"] == "ready" and v["has_embedded"] and not v["active_job"], timeout=60)
        assert ready["embedded_video"] and ready["embedded_url"]
        emb_path = lib / ready["embedded_video"]
        assert emb_path.exists() and emb_path.stat().st_size > 20_000
        checks = ready["manifest"]["burn_checks"]
        assert checks["duration_match"] is True
        assert checks["output_width"] == 1280 and checks["output_height"] == 720
        assert checks["video_codec"] == "h264"

        # 7) VTT endpoint.
        r = client.get(f"/api/videos/{vid}/subtitle.vtt")
        assert r.status_code == 200 and r.text.startswith("WEBVTT")
        assert "超过75%" in r.text

        # 8) Export bundles.
        r = client.get(f"/api/videos/{vid}/export", params={"include_embedded": "true"})
        assert r.status_code == 200 and r.headers["content-type"].startswith("application/zip")
        film_zip = Path(env["TUBELENS_DATA_DIR"]) / "exports" / f"{vid}_film_bundle.zip"
        assert film_zip.exists()
        with zipfile.ZipFile(film_zip) as zf:
            names = zf.namelist()
            # Product contract: only the burned-in video and the cover.
            assert any(n.endswith("_zh-Hans.mp4") for n in names)
            assert any(n.endswith("video/thumbnail.jpg") for n in names)
            assert not any(n.endswith("/README.md") for n in names)
            assert not any(n.endswith("zh-Hans.srt") for n in names)
            assert not any(n.endswith("review_report.md") for n in names)
            assert not any(n.endswith("metadata/info.json") for n in names)
            assert not any(n.endswith("/video/video.mp4") for n in names)

        r = client.get(f"/api/videos/{vid}/export", params={"include_embedded": "false"})
        assert r.status_code == 200
        src_zip = Path(env["TUBELENS_DATA_DIR"]) / "exports" / f"{vid}_source_bundle.zip"
        with zipfile.ZipFile(src_zip) as zf:
            names = zf.namelist()
            assert any(n.endswith("/video/video.mp4") for n in names)
            assert any(n.endswith("subtitles/original/video.en.srt") for n in names)
            assert any(n.endswith("subtitles/original/video.es.srt") for n in names)
            assert any(n.endswith("metadata/info.json") for n in names)
            assert any(n.endswith("subtitles/zh-Hans/zh-Hans.srt") for n in names)
            readme = zf.read(next(n for n in names if n.endswith("/README.md"))).decode("utf-8")
            assert "素材包" in readme and "综合评分" in readme

        # 9) File listing and stats.
        detail = client.get(f"/api/videos/{vid}").json()
        groups = {f["group"] for f in detail["files"]}
        assert {"原视频", "封面", "元数据", "上传者字幕", "中文译文与审校", "内嵌成片"} <= groups
        assert detail["stages"]["download"]["state"] == "done"
        assert detail["stages"]["translate"]["state"] == "done"
        assert detail["stages"]["review"]["state"] == "done"
        assert detail["stages"]["burn"]["state"] == "done"

        # 10) Manual edits invalidate both outputs and preserve the previous version.
        api = f"/api/videos/{vid}"
        r = client.put(f"{api}/subtitles", json={"index": 1, "text": "新的译文"})
        assert r.status_code == 200, r.text
        changed = client.get(api).json()
        assert changed["manifest"]["review_stale"] and changed["manifest"]["embedded_stale"]
        assert not changed["has_embedded"] and not changed["has_review"]
        assert client.get(f"{api}/export?include_embedded=true").status_code == 400
        version = client.get(f"{api}/versions").json()["items"][0]["id"]
        assert client.post(f"{api}/versions/{version}/restore").status_code == 200
        assert client.get(api).json()["has_review"]
        assert client.post(f"{api}/burn").status_code == 200
        rebuilt = _wait_for(client, vid, lambda v: v["phase"] == "ready")
        assert not rebuilt["manifest"]["embedded_stale"]
        assert emb_path.exists() and emb_path != lib / rebuilt["embedded_video"]

        # 11) Delete endpoint moves assets; undo restores history and source.
        r = client.delete(f"/api/videos/{vid}")
        assert r.status_code == 200
        assert client.get(f"/api/videos/{vid}").status_code == 404
        assert not lib.exists()

        token = r.json()["token"]
        assert client.post(f"/api/trash/{token}/restore").status_code == 200
        assert lib.exists() and client.get(api).json()["has_embedded"]
        assert client.get(f"{api}/versions").json()["items"]
        token = client.delete(api).json()["token"]
        assert client.delete(f"/api/trash/{token}").status_code == 400
        assert client.delete(f"/api/trash/{token}?confirm=true").status_code == 200
