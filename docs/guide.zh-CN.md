# TubeLens 使用手册

[返回项目首页](../README.zh-CN.md)

## 使用流程

1. **配置翻译模型**（设置 → 翻译模型）：选择服务商预设或填写任意 OpenAI 兼容接口的 Base URL、模型名与 API Key，点「测试连接」确认可用后保存。
2. **按需配置 Cookies**。先尝试公开访问，若需要登录再到「设置 → 下载与 Cookies」读取指定浏览器或导入文件。
3. **维护兴趣主题**（兴趣主题）：按你的兴趣修改示例主题或新建主题；启用自动扫描后，应用运行期间按间隔在后台扫描，新视频只进入待确认片单。
4. **在今日片单确认**：浏览候选卡片，勾选你想要的视频，点「确认并下载」。系统创建下载任务，完成后若已配置翻译模型且开启自动翻译，会继续自动翻译 → 审校；「自动内嵌」默认关闭，可在视频库或详情页手动生成。
   - **并行执行**：任务按资源分成 4 条独立队列同时跑——下载（网络，默认 2 路）、翻译/审校/知识库（等模型返回，默认 2 路）、内嵌压制（CPU/编码器，默认 1 路）、字幕识别（默认 1 路）。所以 A 视频在压制、B 视频在翻译时，C 视频仍可继续下载，互不阻塞；各队列并发数可在「设置 → 自动化与成片 → 并行任务数」调整（1–6，保存后立即生效）。
5. **查看、微调与导出**（视频库 → 视频详情）：查看字幕对照与审校报告；需要时重新翻译/重新审校/重新生成内嵌；下载素材包或成片包。
6. **无字幕视频**：下载完成后若既无上传者字幕也无自动字幕，且开启了「自动识别字幕」，流水线会自动进入「字幕就绪」阶段（提取内嵌软字幕 → OCR 画面硬字幕 → ASR 语音识别，按设置顺序尝试）；也可以在视频详情或视频库手动点击「识别字幕」。
7. **翻译方向与知识库**：在「设置 → 翻译与知识库」填写方向关键词；在「知识库」输入几个关键词（如 Kpop）创建并自动搭建，翻译时命中的标准译名会被强制采用。
8. **手动导入链接**：复制任意 YouTube 链接（或包含链接的分享文案）后，点击侧栏「导入链接」即可自动读取剪贴板并预览；也可以直接在输入框粘贴/输入链接。确认主题后点「导入并下载」，任务会走与片单确认完全相同的自动链路（下载 → 翻译 → 审校 → 内嵌）；已在库的视频会直接给出「打开详情」入口。
9. **搜索整个 YouTube**：在「今日片单」搜索框输入关键词后按回车，结果来自全站搜索而非当前片单；对感兴趣的结果点「导入并下载」即可直接进入流水线。
10. **关注频道更新**：到「兴趣主题」顶部面板点「读取关注频道」（优先使用 Google 只读授权，未连接时使用已登录的 Cookies），再点「同步近期更新」，频道近期上传会出现在「今日片单」的「关注的频道」主题里，确认后才会下载。
11. **知识库**：新建知识库并自动搭建后，会同时生成多语言写法与「梗与圈内用语」分类；条目可逐条点铅笔按钮编辑，或在「设置 → 翻译与知识库」勾选要收录的语言。

### 匹配打分机制（0–100 分）

每条候选的「匹配分」由 7 项相加（上限 100），悬停卡片上的分数即可看到构成：

| 项目 | 分值 | 说明 |
| --- | --- | --- |
| 关键词 | ≤ 42 | 标题命中主题关键词每个 +14（上限 22）；频道 / 简介命中每个 +4（上限 8）；标题命中关键词词根每个 +4（上限 12）；未命中任何关键词时基础分 10。 |
| 播放量 | ≤ 20 | `log10(播放量) / 7 × 20`，一千万播放约满分。 |
| 新鲜度 | ≤ 10 | 7 天内 10，近一月 8.5，近三月 6，近一年 3.5，更早 1.5。 |
| 时长 | 15 / 6 / 8 | 落在主题的最短 ~ 最长时长内得 15；超出 6；时长未知 8。 |
| 认证频道 | 6 | YouTube 认证频道。 |
| 搜索排序 | ≤ 7 | 搜索结果里的名次越靠前越高（每名 -0.5）。 |
| 个人偏好 | ≤ 18 | 由你**已下载视频**学到的画像：频道与已下载频道相同 +10；标题出现已下载视频的常见词（英文单词或中日韩文字二元组）每个 +2（上限 8）。命中时「推荐理由」会写明来自哪个频道 / 哪些词。 |

权重全部写在 `backend/app/discovery.py` 的 `score_entry()`（返回各项得分 `score_parts`，随候选一起存库），改起来很直接。

### 字幕字号与字体

- **字号按输出分辨率等比缩放**：设置里的「烧录字号」是 1080p 基准值；生成 ASS 时画布取成片实际分辨率，字号、边距、描边、阴影全部乘以「高度 / 1080」（4K ×2、720p ×0.67），并保证不低于 30px。内嵌校验会把实际字号写进 `burn_checks.subtitle_font_px`。
- **自定义字体**：设置 → 字幕规范可选系统字体（苹方、冬青黑体、黑体、华文黑体、宋体、楷体、Arial Unicode MS、Noto Sans CJK SC），或填写任意 `.ttf / .otf / .ttc` 字体文件路径（优先于字体名，字体族名从文件读取）。

### 视频写入、字幕历史与回收站

- 同一个后端进程会按视频串行执行下载、识别、翻译、审校和压制。排队中的任务在执行时重新读取素材。其他视频仍可并行处理。不要让多个后端进程同时写同一数据目录。
- **视频详情 → 字幕历史** 可恢复源字幕、译文和对应的审校报告。手改、重新识别、翻译、审校和恢复前自动备份已有字幕。快照压缩保存在本地 SQLite 中。恢复前也会保存当前版本。更新前已丢失的内容无法追溯。
- **过期提示** 手改后，旧报告留在历史中，素材包将省略旧报告。旧成片留在视频的 `output/` 下，成片包需要重新生成内嵌视频后才能导出。恢复历史版本不会把旧成片自动标为最新。可先审校，也可直接将当前手改稿内嵌。
- **视频库 → 回收站** 可恢复素材、任务、历史和导出包。不会自动清空。遇到同一视频已重新入库或同名文件时停止恢复，避免覆盖。永久删除需要再次确认，清理中断可重试，清理开始后不能恢复。已下载记录仍保留用于去重。

| 接口 | 用途 |
| --- | --- |
| `GET /api/videos/{video_id}/versions` | 按时间倒序列出历史 |
| `POST /api/videos/{video_id}/versions/{revision}/restore` | 备份当前字幕后恢复指定版本 |
| `DELETE /api/videos/{video_id}` | 移入回收站，返回恢复凭据 `token` |
| `GET /api/trash` | 列出回收站记录与移动状态 |
| `POST /api/trash/{token}/restore` | 恢复或修复中断的移动 |
| `DELETE /api/trash/{token}?confirm=true` | 永久清理或重试清理 |

### 链接导入接口

| 接口 | 说明 |
| --- | --- |
| `POST /api/links/preview` | 请求体 `{url, topic_id?, download?}`，解析 YouTube 链接并用 yt-dlp 拉取元数据，返回 `{preview}`：`video_id / title / channel / duration / view_count / thumbnail / upload_date_label / description / manual_sub_langs / auto_sub_langs / live_status / existing`。非法链接返回 400 与中文提示；已在库但元数据拉取失败时回退返回库内信息并附 `metadata_warning`。 |
| `POST /api/links/import` | 预览并写入视频库（主题缺省为「手动导入」），`download=true` 且尚无素材时自动创建下载任务（`detail.auto=false`，下载完成后仍会自动翻译/审校/内嵌），返回 `{video_id, created, preview, job}`。 |
| `POST /api/links/import-batch` | 请求体 `{urls[], topic_id?, download?}`（最多 20 条），逐条导入并返回 `{results:[{url, ok, video_id, created, title, thumbnail, job} | {url, ok:false, error}], imported}`。 |

### 搜索、关注频道与知识库接口

| 接口 | 说明 |
| --- | --- |
| `POST /api/youtube/search` | 请求体 `{query, limit?}`（1–40），调用 yt-dlp `ytsearchN:` 搜索整个 YouTube，返回 `{items:[{video_id, url, title, channel, channel_id, duration, view_count, thumbnail, in_library, in_inbox}]}`。 |
| `GET /api/subscriptions` | 返回缓存的关注频道列表 `items`、订阅主题 `topic` 与 `cookies_configured`。 |
| `POST /api/subscriptions/refresh` | 读取 Google 授权账号的订阅，未连接时通过 Cookies 读取。两套频道缓存独立。 |
| `POST /api/subscriptions/sync` | 请求体 `{within_days?, max_total?}`；并发抓取各启用频道的 RSS（`feeds/videos.xml`），把窗口内的近期上传写入「关注的频道」主题的候选片单（按发布时间倒序、按频道去重、幂等）。 |
| `PATCH /api/subscriptions/{channel_id}` | 请求体 `{enabled}`，暂停 / 恢复单个频道的同步。 |
| `DELETE /api/subscriptions/{channel_id}` | 移除关注的频道。 |
| `PUT /api/kbs/{kb_id}/entries/{entry_id}` | 修改知识库条目：`{source, target, category, aliases, langs, note}`（`langs` 为 `{语言代码: 写法}`）。 |
| `POST /api/kbs/{kb_id}/build` | 请求体 `{refresh?}`：`refresh=true` 为增量更新（只追加新条目、保留现有与手动修改），否则整库重建。 |
| `POST /api/topics/parse` | 请求体 `{text}`：用自然语言描述想看的视频，由模型解析为 `{name, brief, keywords, exclude_keywords, min_minutes, max_minutes, min_views, upload_within_days, max_results, sort_by}`。 |
| `POST /api/topics/{id}/scan`、`POST /api/topics/scan-all` | 可选请求体 `{limit}`（1–60）：本轮每个主题最多新增多少条候选，覆盖主题自身的 `max_results`。 |

### Google 只读授权

个人使用需自行创建一次桌面客户端，无需 API Key。不要分享 JSON、Cookies 或授权回调地址。

1. 登录 [Google Cloud](https://console.cloud.google.com/)，新建或选中一个项目。在该项目[启用 YouTube Data API v3](https://console.cloud.google.com/apis/library/youtube.googleapis.com)。以下步骤保持同一个项目。
2. 首次进入 [Google Auth Platform](https://console.cloud.google.com/auth/overview) 时点“开始”，填写应用名 TubeLens、支持邮箱和联系邮箱。个人 Gmail 选择外部受众。在[受众](https://console.cloud.google.com/auth/audience)的测试用户中添加自己要登录 YouTube 的邮箱。
3. 在[数据访问权限](https://console.cloud.google.com/auth/scopes)添加并保存 `https://www.googleapis.com/auth/youtube.readonly`。在[客户端](https://console.cloud.google.com/auth/clients)创建 OAuth 客户端，类型选择“桌面应用”，创建后下载并妥善保存 JSON。
4. 在「设置 → Google 授权」点「导入 JSON 并连接 Google」，选取文件，在系统浏览器里检查账号和权限后同意。五分钟内完成。登录成功后回到「兴趣主题 → 读取关注频道 → 同步近期更新」。
5. 搜索、主题扫描和单视频预览会使用 Google 项目配额。订阅更新仍通过公开 RSS 获取。视频和字幕下载继续沿用独立的 Cookies 设置。连接出现错误时检查 API、配额和测试用户。外部应用测试状态下，[刷新令牌通常七天到期](https://developers.google.com/identity/protocols/oauth2)，失效后断开再导入。

macOS 将刷新令牌存入钥匙串，其他系统仅保留到后端退出。断开时请求撤销并清除 Google 频道缓存，保留本地片库和 Cookies。也可在 [Google 账号](https://myaccount.google.com/connections)中撤销。旧源码环境请先执行 `uv pip install --python .venv/bin/python -r requirements.txt` 并重新构建前端。

Google 授权只提供数据读取权限。[YouTube API 开发者政策 III.E](https://developers.google.com/youtube/terms/developer-policies)限制 API 客户端未经 YouTube 事先书面批准下载或保存影音内容。分开使用 Cookies 并不能解决这一限制。翻译和公开转载还需确认作品许可范围，参见 [YouTube 合理使用说明](https://support.google.com/youtube/answer/9783148)。

### 下载与 Cookies

1. 先在「设置 → 下载与 Cookies」选择「测试访问」。公开测试视频可访问只能说明连接正常，无法证明已登录或有权下载特定视频。
2. 需要登录时，可选择已经登录的浏览器，点「读取并保存到本机」。程序只尝试选定的浏览器。系统限制读取时，可选择已有的 TXT 或 JSON 文件，不需要通过终端操作。浏览器版和桌面版都支持文件导入。
3. 导入会筛除无关域名、过期和格式异常的记录。没有可用 YouTube 登录条目时保留原配置。浏览器会话可能在标记的到期日之前失效。文件中的登录信息属于敏感数据，请勿分享。
4. 「清除」会删除应用管理的文件并关闭 Cookies，不删除外部文件。Google 只读授权独立管理。

### 翻译模型

支持任何兼容 OpenAI `/chat/completions` 的服务，内置预设：DeepSeek（默认）、OpenAI、通义千问 DashScope 兼容模式、Moonshot/Kimi、硅基流动、OpenRouter、Ollama 本地模型、自定义。Ollama 等本地地址可留空 API Key。

### 字幕识别（OCR / ASR）

- **自动识别开关**：「设置 → 字幕识别」中可开启「下载后无字幕时自动识别」，并分别开关内嵌软字幕提取、画面字幕 OCR、语音识别；「识别顺序」可选 OCR 优先、ASR 优先或实验性融合。融合根据时间重叠和文本相似度去重，将疑似独立花字置顶，保留同时出现的对白。启用知识库时，标题和简介命中的词条也会为本地识别提供热词。详见[精校中字工作流与局限](../SUBTITLE_DESIGN.md)。
- **内嵌软字幕**：用 ffmpeg 探测视频容器中的文本字幕轨（排除 PGS 等图形字幕）并提取为 SRT。
- **画面字幕 OCR**：基于 macOS 原生 Vision 框架（`VNRecognizeTextRequest`，Accurate 模式，识别语言韩/英/中/日）。按 `ocr_interval`（默认 0.5 秒）采样并裁剪底部字幕区域，逐帧识别后把相邻相似文本合并成字幕条目，自动过滤低置信度、过短、静态水印与靠边小字，并推算字幕带 `band`（上下边界占全画面比例）用于中文排布。默认置信度阈值 0.4。
  - **并行流式识别**：长视频按时间切成若干对齐采样网格的区段，由多个 ffmpeg 进程并行解码（AV1 自动选用带 libdav1d 的系统 ffmpeg），帧以 JPEG 管道直接送入内存中的 Vision，不在磁盘落地任何临时图片，进度条实时显示帧数与速度。
  - **字幕时长整理**：采样网格会把字幕边界量化到约 0.7 秒，快节奏剪辑的硬字幕会变成一串「单帧碎片」。当检测到字幕普遍偏快（≥30% 条目短于 0.8 秒或中位时长 < 1 秒）时，自动把间隔很小的相邻碎片合并成句级字幕（单条不超过 2.6 秒 / 36 字符 / 4 段），并把仍然过短的条目向后面的空白时段延展（不覆盖下一条），使译出的中文有足够阅读时间；正常节奏的字幕不受影响。
- **语音识别（ASR）**：默认本地 `faster-whisper`（模型默认 `small`，可选 tiny/base/small/medium/large-v3，首次使用下载到 `data/models/whisper`，CPU int8 运行，不上传音频）；也可配置任意 OpenAI 兼容 `/audio/transcriptions` 接口（`verbose_json` 分段，>22MB 自动分片）。语言可选自动 / 韩语 / 英语 / 日语 / 中文。音频由 ffmpeg 解码为 16k 单声道后送入模型。
- **中文排布**：硬字幕视频的中文位置可选「原字幕上方」（`above`，保留原字幕，双语精校中字）或「覆盖原字幕」（`cover`，用深色底盖住原字幕带，只显示中文）。

- **抽检与复核**　在「设置 → 字幕识别」可选下载到字幕后自动抽检，默认关闭。也可以在视频字幕页点「本地音轨抽检」。从「仅看待复核」进入，点字幕序号循环回放。可将选定的原词和译名保存到知识库。抽检不会改写时间轴或拦截自动压制。

### 自动发现与 CLI

- 搜索词超过三条时，每轮固定第一条，轮换其余两条。首词宜使用原语言的主体名称和节目形式。修改关键词后重新开始轮换。

- 应用内置调度器：每 60 秒检查一次，按每个主题的 `scan_interval_minutes` 判断是否到期；同一主题有并发锁，不会重复扫描。应用关闭期间不会扫描。
- 如需在应用未运行时由系统 cron / launchd 定时扫描，可使用 CLI：

```bash
cd backend
../.venv/bin/python -m app.cli scan-all     # 扫描所有已启用且开启自动扫描的主题
../.venv/bin/python -m app.cli scan 1       # 扫描指定主题 ID
```

---

## 下载与打包实现（yt-dlp）

- 搜索：`yt-dlp --flat-playlist --dump-single-json "ytsearchN:关键词"`（或 `ytsearchdateN:` 按最新发布）。每个主题最多 3 条查询并发执行，去重后按关键词命中、播放量、时长匹配、认证频道与搜索排序计算 0–100 匹配分，并应用排除词、时长、播放量与发布窗口过滤。
- 元数据补全：配置 Cookies 后，每轮扫描为前 N 条候选执行 `yt-dlp -J --skip-download`，补全上传者字幕语言列表、自动字幕语言列表、精确发布日期与简介；未配置 Cookies 时跳过并给出提示。
- 下载命令核心参数：
  - `-f "bv*+ba/b"` 最佳视频 + 最佳音频；`--merge-output-format mp4`，封装失败自动清理后以 `mkv` 重试。
  - `--write-subs --sub-langs "all,-live_chat" --sub-format "srt/vtt/best" --convert-subs srt`：全部上传者字幕。
  - `--write-thumbnail --convert-thumbnails jpg`、`--write-description`、`--write-info-json`。
  - `--retries / --fragment-retries`、代理、Cookies 与 `--ffmpeg-location`（带 libass 的静态 FFmpeg）。
- 自动字幕后备：仅当没有任何上传者字幕且开启该选项时，再执行 `--skip-download --write-auto-subs --sub-langs <原语言>`，保存到 `source/subtitles/auto/`，不会与上传者字幕混淆。
- 源字幕挑选：优先上传者字幕，其次自动字幕；按「语言偏好 → 视频原语言 → 英语 → 第一个可用」挑选翻译源。
- 文件命名固定为 `video.%(ext)s`，产物：`video.mp4/mkv`、`video.info.json`、`video.description`、`video.jpg`、`video.<lang>.srt`。
- 失败提示友好化：人机校验、私有/会员/年龄限制、格式不可用、Cookies 读取失败、网络/代理、磁盘空间等都会转换为可操作的中文提示，并保留原始日志尾部到任务详情。

### 打包内容

- **分段多路下载**：开启「并发下载连接数」（默认 8 路）与「分片大小」（默认 4 MB）后，TubeLens 先用 yt-dlp 解析出视频/音频直链，再用内置的分段下载器（`app/parallel.py`）把文件切成 HTTP Range 字节分片、多连接并行拉取并写入预分配文件的对应偏移，慢连接不会拖住整体；随后用 FFmpeg 无损合并为 MP4（失败回退 MKV），再执行素材写入。关闭分片或连接数为 1 时回退标准 yt-dlp 下载；服务器不支持 Range 或直链失效时也会自动回退/报错。单个分片失败不会中断整条下载：失败分片会汇总到后续轮次重试（最多 3 轮），仍失败则重新解析一次直链、只重试出错的那条流；若最终回退标准下载，回退原因会记录在任务详情 `parallel_fallback` 中。另外 yt-dlp 公共参数已启用 Node/Deno JS 运行时与 `yt-dlp-ejs` 挑战求解组件，否则新版 YouTube 只会返回封面图（`Requested format is not available`）。
- **素材包**：`README.md`、原视频、封面、`metadata/info.json`、`metadata/description.txt`、`subtitles/original/*`（全部上传者字幕）、`subtitles/auto/*`（如有）、`subtitles/recognized/*`（OCR / ASR / 内嵌提取的源字幕，如有）、`subtitles/zh-Hans/zh-Hans.srt|ass|vtt`、`review/review_report.md|json`。
- **成片包**：`README.md`、内嵌成片、封面、元数据、中文字幕三件套、审校报告。
- ZIP 对视频采用存储模式（不重复压缩已编码视频），生成速度快。

---

## 翻译与审校实现

### 1. 译前全片内容分析

将完整字幕（含 id）与视频标题、频道、简介、主题兴趣说明交给模型，生成结构化「内容提要」：`summary`（内容脉络与结论）、`topics`、`tone`（语气风格）、`domain`、`glossary`（关键术语/人名/品牌译法）、`translation_notes`（双关、数字单位、易错点）。长字幕自动分段 map-reduce 汇总。

### 2. 结合语境的分片翻译

- 字幕按约 20 条 / 1300 字符分片，并发 3 片；每片附带前后文（前 3 条、后 2 条原文）与全片内容提要、术语表。
- 要求译文 id、条数与原文严格一一对应，不合并/拆分/移动时间轴；每条尽量 ≤ 18 个汉字宽、最多 2 行；数字保留阿拉伯数字；避免港台用语与翻译腔；`[Music]` 等转为 `[音乐]`。
- **方向关键词与知识库**：设置中的翻译方向关键词、以及知识库中与标题/简介/字幕文本命中的条目（按原文名与别名匹配，拉丁别名按词边界、CJK 按子串；标题命中权重更高）会注入内容分析、翻译与审校提示词，要求模型优先采用知识库给出的标准简体中文译名。知识库自动搭建分两步：模型先规划 4–6 个分类，再并发（3 路）逐类生成 12–20 条 `{source, target, aliases, note}`，清洗去重后每次最多写入 220 条并记录概要、模型与搭建时间。
- 严格校验返回 JSON：缺 id、多 id、空文本、非法 JSON 会自动重试；连续格式失败时自动二分片再译。
- 译文经 OpenCC `t2s` 统一为简体，再按中文词边界与标点规则做均衡断行（保护常见双字词不被拆开、避免行首标点）。

### 3. 基于全片内容的审校与修订

- 审校批次（约 22 条 / 1500 字符）携带全片提要、术语表、知识库命中条目、方向关键词、前后文原文与译文，逐条检查（含「知识库标准译名」维度）：
  - **准确性**：漏译、错译、增译、指代/逻辑/因果、专有名词与数字；
  - **中文表达**：翻译腔、英文语序、搭配不当、错别字、标点、港台用语、非简体字、语气自然度；
  - **易读性**：单行过长、断行生硬、信息过密。
- 模型只对确有问题的条目给出 `problem` 与修订后完整译文；校验器强制 `corrected` 覆盖所有问题 id。修订文本再次经过简体转换与断行。
- **程序规则校验**（不依赖模型）：
  - 时间轴：逐条比对译文与源字幕时间码（±5ms）、起止顺序、相邻重叠、显示时长阈值；
  - 易读性：按东亚字符宽度计算行宽、行数、阅读速度（CPS = 汉字 1.0 + 拉丁字母/数字 0.5，按显示秒数折算）；
  - 简体规范：OpenCC 检测并自动转换非简体字形；
  - 数字核对：源文数字未在译文中出现时给出提示（可能存在合理改写，如 1990s → 20 世纪 90 年代）。
- **评分**：时间轴 25% + 准确性 35% + 易读性 20% + 中文表达 20%；已自动修订的问题只计少量「修订成本」分，未解决的开放问题扣分更多。综合 ≥ 85 且无未解决的严重/重要问题、无时间码错位时判定「达到交付标准」，否则「建议人工复核」。
- 输出 `review.json`、`review_report.md`（已修正问题含原文/初稿/修订对照，开放提示单独列出）以及终稿 SRT/ASS/VTT。

### 4. 内嵌成片

- 使用 `imageio-ffmpeg` 自带静态 FFmpeg（v9.0，含 libass / libx264）。**中文字体统一使用苹方**：自动定位系统 `PingFang.ttc`（`/System/Library/AssetsV2/com_apple_MobileAsset_Font*` 或 `TUBELENS_PINGFANG_FONT`），ASS 样式指定 `PingFang SC`、`Bold=-1`（渲染为 Semibold），并把字体目录通过 `fontsdir` 传给 libass。非 macOS 或缺少苹方时回退内置 `Noto Sans CJK SC Medium`。
- ASS 以 1920×1080 画布生成（竖屏视频自动切换 1080×1920 并调整字号与边距），白字 + 深色描边 + 轻微阴影；分辨率保持原始或按设置缩放到 1080p/720p。
- 硬字幕双语版式：OCR 得到字幕带后，`above` 模式把中文放在字幕带上方，`cover` 模式先用 ffmpeg `drawbox` 以深色（`#0D1015`）盖住原字幕带再叠加中文。
- 编码器（设置 → 自动化与成片 → 视频编码器）：`auto`（默认，优先 Apple VideoToolbox 硬件解码 + 硬件编码，失败自动回退 x264）/ `videotoolbox` / `x264`。硬件路径对 AV1/HEVC 源做硬件解码、H.264 硬件编码（`-q:v` 由 CRF 映射）。`x264` 路径为 `libx264` + 可配置 preset / CRF（压缩率更高、速度较慢）。两种路径均 `-pix_fmt yuv420p`，音频为 AAC/MP3/AC3/EAC3 时直接复制，否则转 AAC 256k；`-movflags +faststart`。
- 完成后用 ffprobe 校验输出时长与原视频一致、分辨率与编码符合预期，结果写入 `manifest.json` 并在成片预览中展示。
- 重编码耗时取决于视频长度与分辨率；4K 视频建议先使用「快速」预设或 1080p 输出。

---

## 数据目录

```
data/
  tubelens.db                  SQLite：主题、候选、视频、任务、设置
  library/<video_id>/
    manifest.json
    source/
      video.mp4 | video.mkv    最高画质 + 最高音质原视频
      video.info.json          完整元数据
      video.description        视频简介
      video.jpg                封面
      subtitles/manual/        上传者字幕（全部）
      subtitles/auto/          自动字幕后备（如有）
      subtitles/embedded/      从容器提取的内嵌软字幕（如有）
      subtitles/ocr/           画面硬字幕 OCR 结果（如有）
      subtitles/asr/           语音识别结果（如有）
      extract_meta.json        字幕识别元数据（方式、语言、字幕带、各方式尝试）
    translation/
      zh-Hans.srt / .ass / .vtt
      review.json / review_report.md
      translation_meta.json
    output/<slug>_<id>_zh-Hans.mp4   内嵌成片
  exports/<video_id>_source_bundle.zip | _film_bundle.zip
  models/whisper/              本地 faster-whisper 模型缓存
  cookies.txt                  一键读取或粘贴保存的 Cookies（权限 600）
  work/                        临时工作目录
```

---

## 已知边界与注意事项

- **审校依据是字幕文本与视频元数据**，不会强制用 ASR 复核已有字幕；若上传者字幕本身与语音不一致，或源字幕时间轴重叠，程序会保留原时间轴并给出提示，需结合原片人工确认。无字幕时可用 ASR 或 OCR 生成源字幕，再进入同一套翻译/审校流程。
- **OCR 适用条件**：画面字幕 OCR 仅支持 macOS（依赖系统 Vision 框架），对静态或缓慢变化的硬字幕效果最好；花字、艺术字、剧烈运动背景或过于模糊的字幕可能漏识或误识（例如画面里出现整屏的酒店预订页面文字时，OCR 会把界面文字一起识别进来，需要审校或人工复核），识别结果会在详情页标注来源，建议对照原片复核。快节奏剪辑的字幕采样分辨率约 0.5–1.5 秒，时间轴为近似值。ASR 对背景音乐、多人重叠说话与口音较重的语音可能出错；首次使用本地模型需要下载模型文件（`small` 约数百 MB）。
- **苹方字体**：来自 macOS 系统字体资源，仅在本机渲染成片时使用，不随项目分发；非 macOS 环境自动回退 Noto Sans CJK SC。
- **知识库**：自动搭建内容由翻译模型生成，可能存在过时或不准确的名称；可随时手动增删条目，重要名称建议人工确认。
- **时间轴不会被自动修改**：译文严格沿用源字幕时间码；发现重叠、过短或阅读速度过高时只提示，不擅自移动时间，避免破坏与语音的同步。
- **自动字幕质量低于上传者字幕**：仅在没有上传者字幕时作为后备，并在界面与打包说明中明确标注。
- **API Key 存储**：保存在本机 `data/tubelens.db`，不会通过 API 返回给前端（只返回是否已设置）；请勿把 `data/` 目录提交到版本库或分享给他人。
- **版权**：下载的视频与字幕版权归原作者所有；请仅用于个人学习、研究与无障碍观看，不要二次分发。
- **演示样片**：由脚本合成并明确标注，其审校结果与评分为脚本化示例数据，不代表真实模型的审校效果。
