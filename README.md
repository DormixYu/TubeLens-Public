# TubeLens

[简体中文](README.zh-CN.md) · [使用手册](docs/guide.zh-CN.md)

Turn a YouTube video into a reviewed Chinese subtitle track or a subtitled video. TubeLens runs a FastAPI service on your computer with a React interface and an optional Electron shell.

## Try the workflow

1. **Find a video.** Scan a topic or paste a link. Review the shortlist before downloading authorized material.
2. **Choose a transcript.** Inspect existing captions, extract a soft subtitle track, read on-screen text with Apple Vision, or transcribe audio with faster-whisper.
3. **Review the translation.** Configure an OpenAI-compatible model in Settings. Add a glossary, compare source and translation, then correct wording and timing.
4. **Export.** Save SRT or ASS files, or render a video with FFmpeg. For existing on-screen captions, place Chinese above them or cover the original line.

## Run from source

Use Python 3.11+ and Node.js 22+ with npm. Install FFmpeg with ffprobe. Development targets Apple Silicon Macs. Other platforms have limited testing and Vision OCR requires macOS.

```bash
./start.sh
```

Open [localhost](http://127.0.0.1:8787). First launch installs dependencies and builds the UI. Explore the demo before adding credentials. To skip demo creation, run `TUBELENS_SEED_DEMO=0 ./start.sh`. The optional [.env.example](.env.example) shows shell exports. The launcher does not load dotenv files.

For translation, set the base URL, model and API key under Settings and test the connection. Remote providers may receive subtitles, glossary entries, metadata or audio and may charge for requests. Keep the service on loopback. Protect the local `data/` directory, including the database and cookies. Share only content you have permission to process and distribute.

## Development

After the first launch, keep the API on port 8787 and run `npm --prefix frontend run dev` for Vite on port 5173. Rebuild after UI changes because the launcher reuses existing output.

```bash
uv pip install --python .venv/bin/python -r requirements-dev.txt
(cd backend && ../.venv/bin/python -m pytest tests -q)
npm --prefix frontend test
npm --prefix frontend run build
```

Stop the standalone server before trying the desktop shell with `(cd desktop && npm ci && npm start)`. Packaging with `desktop/scripts/build.sh` requires a separately staged arm64 runtime under `desktop/runtime/` containing Python 3.12, its virtual environment libraries and Node. This source snapshot excludes that runtime and installers.

## License

[MIT](LICENSE) covers TubeLens code. The bundled Noto font uses the [SIL Open Font License 1.1](backend/assets/fonts/OFL.txt).
