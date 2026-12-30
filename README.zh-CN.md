# TubeLens · YouTube 译制工作台

[English](README.md) · [中文使用手册](docs/guide.zh-CN.md)

从选片到导出中文字幕，TubeLens 把下载、识别、翻译和逐句校对放在同一个工作台里。你可以用浏览器访问本机的 FastAPI 服务，也可以通过 Electron 打开桌面窗口。

## 第一次译制

1. **选片**。粘贴视频链接，或按兴趣主题扫描，在片单中确认要下载的授权素材。
2. **找字幕**。先看已有字幕。只有画面文字时用 macOS Vision 识别，只有对白时可用本机 faster-whisper 转写。
3. **翻译与校对**。在「设置 → 翻译模型」填写兼容 OpenAI 的接口地址、模型名及密钥，测试连接并保存。用知识库统一人名和术语，再对照原文修改译句和时间轴。
4. **导出**。保存 SRT、ASS 或烧录成片。遇到原有硬字幕，可把中文排在上方，也可以覆盖原字幕。

## 从源码启动

主要开发环境为 Apple Silicon Mac，其他系统尚未充分验证。准备 Python 3.11+、Node.js 22+、npm 和带 ffprobe 的 FFmpeg。画面文字识别依赖 macOS。

```bash
./start.sh
```

首次启动会安装依赖并构建界面。打开[本机工作台](http://127.0.0.1:8787)，可先查看演示任务。若不需要演示，使用 `TUBELENS_SEED_DEMO=0 ./start.sh`。可选环境变量见 [.env.example](.env.example)，启动脚本不会自动读取该文件。

请保持服务仅监听本机。数据库、密钥和 Cookies 等内容保存在本机，请勿分享数据目录。使用远程服务时，字幕、术语、视频信息或音频可能发送给所选服务商并产生费用。仅处理和分发已获得相应授权的内容。

## 开发和测试

保持后端运行在 8787 端口，另开终端执行 `npm --prefix frontend run dev`，访问 5173 端口。启动脚本会复用已有构建，修改前端后需要重新构建。

```bash
uv pip install --python .venv/bin/python -r requirements-dev.txt
(cd backend && ../.venv/bin/python -m pytest tests -q)
npm --prefix frontend test
npm --prefix frontend run build
```

停止独立后端后，可执行 `(cd desktop && npm ci && npm start)` 体验桌面版。运行 `desktop/scripts/build.sh` 打包前，需要自行在 `desktop/runtime/` 准备 arm64 Python 3.12、虚拟环境依赖和 Node。源码不含该运行时和安装包。

## 许可

项目源码使用 [MIT](LICENSE)，内附 Noto 字体使用 [SIL OFL 1.1](backend/assets/fonts/OFL.txt)。
