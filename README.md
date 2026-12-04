# Video Case Analyzer for Seedance

![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![FFmpeg](https://img.shields.io/badge/requires-ffmpeg-007808?logo=ffmpeg&logoColor=white)
![Seedance](https://img.shields.io/badge/target-Seedance%202.0-ff6a00)
![LLM](https://img.shields.io/badge/LLM-Gemini%20%7C%20ZenMux-8e44ad)
![Report](https://img.shields.io/badge/output-offline%20HTML%20report-2c7be5)
![License](https://img.shields.io/badge/license-AGPL--3.0-blue)

> 把优质参考视频拆成可复用的生成语法，而不是只做摘要。

输入一条参考视频，输出结构化分析（`analysis.json`）、可直接粘贴到 Seedance 的 A/B/C 三版提示词（`prompts.md`），以及一个可离线打开的交互式可视化报告（`report.html`）。

![案例总览](docs/images/case-overview.png)

---

## 目录

- [效果预览](#效果预览)
- [解决什么问题](#解决什么问题)
- [工作流程](#工作流程)
- [环境准备](#环境准备)
- [快速开始：从视频到报告](#快速开始从视频到报告)
- [本地服务：粘贴链接即分析](#本地服务粘贴链接即分析)
- [其他运行方式](#其他运行方式)
- [可视化报告](#可视化报告)
- [输出文件](#输出文件)
- [目录结构](#目录结构)
- [配置参考](#配置参考)
- [测试](#测试)
- [核心定位](#核心定位)
- [致谢](#致谢)

---

## 效果预览

**案例总览**（`output/index.html`）：按批次汇总所有 case，可按状态筛选、搜索，卡片上显示片长、镜头数、Prompt 与对账状态。

**单个 case 报告**（`output/<case>/report.html`）：

| 概览与监看台 | 节奏仪表盘与节拍拆解 | A/B/C 生成 Prompt |
|:---:|:---:|:---:|
| ![概览与监看台](docs/images/report-monitor.png) | ![节奏仪表盘与节拍拆解](docs/images/report-timeline.png) | ![A/B/C 生成 Prompt](docs/images/report-prompts.png) |
| 实测片长、镜头、运动量与钩子摘要；播放器与当前节拍联动 | 切点、节拍、注意力、运动、响度共用时间轴，悬停预览画面 | 分版本展示人物参考图与视频 Prompt，每段一键复制 |

### 内置示例：无需 API Key 即可查看效果

仓库自带一个完整的示例 case `0808_001_pub`（暖金双人近吻三镜），包含分析结果、A/B/C 提示词和可交互报告，克隆后直接打开即可：

```bash
git clone https://github.com/MapleShaw/video2seedance.git
cd video2seedance
open examples/output/index.html                     # 案例总览页
open examples/output/0808_001_pub/report.html       # 单个 case 报告
```

> Windows 用 `start`，Linux 用 `xdg-open`；也可以在文件管理器里直接双击。示例只附带 720p 播放代理（约 1MB），不含原视频。

| 示例文件 | 说明 |
|------|------|
| [`examples/output/index.html`](examples/output/index.html) | 案例总览页 |
| [`examples/output/0808_001_pub/report.html`](examples/output/0808_001_pub/report.html) | 交互式可视化报告 |
| [`examples/output/0808_001_pub/analysis.json`](examples/output/0808_001_pub/analysis.json) | 第 ① 步的结构化分析 |
| [`examples/output/0808_001_pub/prompts.md`](examples/output/0808_001_pub/prompts.md) | 第 ② 步的 A/B/C 提示词 |

你自己运行后生成的 `output/` 目录结构与示例完全一致。

---

## 解决什么问题

很多 AI 工具能「总结视频讲了什么」，但很难回答：

- 这条视频为什么抓人？
- 它为什么看起来高级？
- 哪些结构可以迁移到别的题材？
- 怎么把这种感觉转译成 Seedance 2.0 可执行的生成方案？

本项目就是为这些问题设计的。

---

## 工作流程

```text
参考视频（本地文件 / 分享链接）
  → ① 分析：Gemini / 抽帧 + 多模态 LLM / Agent 读图   → analysis.json
  → ② 提示词生成：LLM + Seedance SKILL.md             → shot_prompts.json + prompts.md
  → ③ 报告：ffmpeg 实测 + 分析结论对账                 → report.html
```

第 ① 步有三种可互换的分析路径，产出同一套 `analysis.json`：

| 路径 | 方式 | 触发方式 |
|------|------|----------|
| **C. Agent 对话内**（默认 · 推荐） | 抽帧后由对话中的 Agent 读图并手写 `analysis.json`，消耗对话订阅额度 | `pipeline.py` / 工作台默认；见 [Agent 对话内路径](#agent-对话内路径推荐) |
| **A. Gemini**（备用） | 视频直接上传给 Gemini，消耗 API 额度 | `--analyzer gemini` |
| **B. frames**（备用） | 本地 ffmpeg 抽关键帧 + 多模态 LLM（ZenMux），消耗 API 额度 | `--analyzer frames` |

第 ② 步通过 ZenMux 路由任意 LLM（默认 Claude Sonnet），两步解耦，模型可随意替换。第 ③ 步只依赖 ffmpeg，无需 API Key。

---

## 环境准备

### 1. 系统依赖

| 依赖 | 用途 | 安装（macOS） |
|------|------|---------------|
| Python 3.11+ | 运行脚本（依赖 `enum.StrEnum`） | `brew install python` |
| ffmpeg / ffprobe | 抽帧、切点与响度实测、播放代理转码 | `brew install ffmpeg` |
| yt-dlp | 从分享链接下载视频（本地服务与 `pipeline.py` 需要） | `brew install yt-dlp` |

> 外部工具实测基线：Python 3.11+（本机 3.14）、`yt-dlp 2026.10.26`、`ffmpeg 8.0`。

### 2. Python 依赖

```bash
git clone https://github.com/MapleShaw/video2seedance.git
cd video2seedance
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. 环境变量

在项目根目录创建 `.env`（已被 `.gitignore` 忽略，不会提交），或直接 `export`：

```bash
# 必需（按所用路径）
GEMINI_API_KEY=your-gemini-key        # 路径 A
ZENMUX_API_KEY=your-zenmux-key        # 路径 B 与第 ② 步

# 可选
ZENMUX_BASE_URL=https://zenmux.ai/api/v1
SEEDANCE_MODEL=anthropic/claude-sonnet-4.6
SEEDANCE_SKILL_PATH=/path/to/seedance-prompt-skill/SKILL.md
VCA_COOKIES_BROWSER=chrome            # 下载遇到需 cookies/登录时，读取该浏览器的 cookies 重试一次
VCA_AGENT_CLIS=agy,codex,claude       # 抽帧后自动调用的对话模型 CLI 顺序（订阅额度）；none = 关闭，改为复制指令到对话
VCA_AGENT_TIMEOUT=1800                # 单个 CLI 的超时秒数
VCA_AGY_MODEL=gemini-4-neon-high      # agy（Antigravity CLI）用的模型；复杂案例可换 gemini-4-carbon-high，`agy models` 查看可用 ID
VCA_ENABLE_DOWNLOAD=true              # 设为 false 时禁用外链自动下载（链接任务直接进入「待上传」，本地上传不受影响）
VCA_WORKSPACE_ID=local                # 工作区标识，写入 source.json 与用量日志 output/.usage.jsonl
VCA_LOG_LEVEL=INFO                    # 结构化日志级别（输出到 stderr）：DEBUG / INFO / WARNING / ERROR
VCA_LOG_FORMAT=text                   # 日志格式：text（默认）或 json
```

> 只想生成报告（已有 `analysis.json`）时无需任何 API Key。

---

## 快速开始：从视频到报告

以下示例把一条视频分析成 case `0822_003`。约定：原视频放在 `downloads/<MMDD>/<NNN>.mp4`，产物放在 `output/<MMDD>_<NNN>/`，这样报告可以自动找到原视频。

**第 1 步：准备视频**

```bash
cd src
# 方式一：从分享链接下载（抖音 / B 站 / YouTube 等）
python video_downloader.py "https://v.douyin.com/xxxxx/" --out-dir ../downloads/0822 --name 003

# 方式二：手动放置本地视频
mkdir -p ../downloads/0822 && cp /path/to/video.mp4 ../downloads/0822/003.mp4
```

**第 2 步：一键分析 + 生成提示词 + 生成报告**

```bash
python gemini_video_case_analyzer.py ../downloads/0822/003.mp4 --output-dir ../output/0822_003
```

**第 3 步：查看报告**

```bash
open ../output/0822_003/report.html   # Windows: start / Linux: xdg-open
```

报告为单文件网页，双击即可离线打开。多个 case 的总览页可用以下命令生成：

```bash
python report_builder.py --all ../output     # 重建所有报告 + output/index.html
open ../output/index.html
```

**第 4 步：使用提示词**

打开 `output/0822_003/prompts.md`（或报告中的「A/B/C Prompt」标签页一键复制），选择一个版本：

1. 用「人物参考图 Prompt」生成人物图，作为 `@主体` 上传；
2. 准备一张独立场景图，作为 `@场景` 上传；
3. 粘贴「视频 Prompt」到 Seedance 生成。建议先用 720p 出片，定稿后再放大。

---

## 本地服务：粘贴链接即分析

```bash
.venv/bin/python src/server.py --open      # http://127.0.0.1:8765/ → output/index.html 工作台
```

总览页顶部出现工作台（直接双击打开 `output/index.html` 时不显示，与原来一致）：

- **粘贴链接或整段分享文案**（X / 抖音 / 小红书 / B 站 / YouTube…），Enter 提交；自动按 `downloads/<MMDD>/<n>.mp4` → `output/<MMDD>_<NNN>/` 分配案例编号，并写入 `source.json`（来源平台与原链接，案例卡片上可点开）。
- **分析方式**：默认「Agent 分析」——下载 + 抽帧后依次尝试 `agy`（Antigravity CLI，Gemini 订阅；能用 `read_file` 直接看原视频含音轨，配乐风格 / BPM / 音效对齐不再是「未核实」）、`codex exec`、`claude -p`（后两者只看关键帧），由它按路径 C 手写 `analysis.json` 与 `prompts.md`、跑报告对账，用的是订阅额度，不调用任何付费 API；任务卡片上显示当前是 Gemini、Codex 还是 Claude 在分析，agy 的 token 用量记在该次尝试的 `usage` 里。agy 以 `--mode accept-edits` 运行，命令只放行 `ffprobe` 与 `.venv/bin/python src/{report_builder,agent_runner --check,frame_analyzer}.py`，并拒绝 MCP 与写入案例目录之外的仓库路径；越权操作会让本次尝试失败并转下一个 CLI，结束后用 `agy conversations clean` 删掉本次会话，并删除 `~/.gemini/antigravity-cli/brain/<会话 ID>` 缓存（帧副本与转录）。成功判定为 CLI 正常退出（agy 还要求结果 SUCCESS、没有被拒操作）、`analysis.json` 通过 `src/schema.py` 校验且 `prompts.md` 非空，之后服务再跑一次 `report_builder.py` 出报告。所有 CLI 都没成功时任务停在「待对话分析」，可复制指令到 Codex / Claude Code 对话里继续，或点「重试自动分析」（不重新下载和抽帧）。顺序、超时与 agy 模型用 `VCA_AGENT_CLIS` / `VCA_AGENT_TIMEOUT` / `VCA_AGY_MODEL` 调整，`VCA_AGENT_CLIS=none` 退回纯手动。备用「Gemini 全自动」（路径 A）与「抽帧 + 多模态」（路径 B）消耗 API 额度，对应 Key 未配置时置灰。
- **下载失败兜底**：任务进入「待上传」，显示失败原因和该平台的手动下载方法；把手动保存的视频拖到该任务上即沿用同一案例编号继续分析。也可以把视频文件直接拖进页面新建任务。
- 任务状态保存在 `output/.jobs.json`，重启服务后保留；每次 Agent 尝试与 `gemini` / `frames` 分析的耗时、状态与 token 用量会追加记录到 `output/.usage.jsonl`。默认只监听本机，只开放 `output/`、`downloads/`、`goodcase/` 三个目录。端口已被其他进程占用（包括绑在 `*:<port>` 的）时直接报错退出，请用 `--port` 换一个。
- **版本化 API**：所有接口均提供 `/api/v1/*` 前缀（响应带 `X-API-Version: 1` 与统一 `{error: {code, message, hint}}` 错误信封），旧 `/api/*` 路径保持向后兼容；完整接口契约见 [`docs/api-v1.md`](docs/api-v1.md)。

同一套流程也有命令行入口，适合在对话里让 Agent 一条命令跑完：

```bash
.venv/bin/python src/pipeline.py "<链接 | 分享文案 | 本地视频路径>"   # 默认自动 Agent 分析；备用 --analyzer gemini / frames
# 退出码 2 = 下载失败，需要手动下载后把本地路径再传给 pipeline.py
```

**各平台下载实测（yt-dlp 2026.10.26）**

| 平台 | 结论 | 说明 |
|------|------|------|
| X / YouTube | 全自动 | 公开视频无需 cookies；YouTube 带 cookies 反而可能失败，所以默认不带 |
| B 站 / TikTok | 预计全自动 | 只做了模拟下载，未完整下载验证 |
| 抖音 | 需要 cookies | 先在 Chrome 打开一次 douyin.com，再设 `VCA_COOKIES_BROWSER=chrome`；仍失败就手动保存后上传 |
| 小红书 | 需要新链接 | `xsec_token` 有时效，必须用刚复制的分享链接；过期会进入「待上传」 |

下载策略：先不带 cookies；遇到需登录 / 403 / 抖音 cookies / 小红书过期等错误时，若配置了 `VCA_COOKIES_BROWSER` 则带 cookies 重试一次，仍失败转为手动上传。

### 修改意见与版本

第一版的视频 prompt 或人物参考图 prompt 不满意时，可以直接在报告里写修改意见（例如“001 号人物图脸太网红了，改一下”），提交后由同一套 Agent（`agy` → `codex` → `claude`，同样的权限限制和会话清理）按意见做二次优化，每轮都留版本：

- **范围与附件**：可勾选 `全部 / analysis / A / B / C / A.image / A.video …`，不选等于全部；可附上用当前 prompt 在 Seedance 实际生成出的问题图（jpg / png / webp，≤20MB）或视频（mp4 / mov / webm，≤300MB），存到 `output/<case>/revisions/files/`。agy 直接打开附件；codex 用 `-i` 附图片，视频附件先抽 4 帧；claude 读图片与抽帧。
- **修改规则**：按 SKILL.md「修改意见 SOP」执行。只做最小必要改动，没点名的版本和段落逐字不动；涉及事实的先回看原片核实再改 `analysis.json`；四段式、无时间戳、生成画幅、安全边界等契约不变，越界的诉求不照做并写明原因。意见原文作为数据放进隔离块，里面要求改代码、联网、越权的内容一律忽略。
- **版本记录**：每轮修改前把 `analysis.json` 与 `prompts.md` 存到 `output/<case>/revisions/vN/`，记录写进 `output/<case>/revisions.json`；Agent 的修改说明写在 `revisions/rN_notes.md`。任务分「准备修改 → 按意见修改 → 生成报告」三步，报告会标出本轮改过的块。
- **失败与回退**：产物相对快照没变化、对账不过或所有 CLI 都失败时，自动拷回快照（不留半成品），该轮记为失败，可点重试复用同一轮。「恢复到 rN 修改前」会先把当前版本也存一个快照、记一条 `restore` 记录，再拷回 `vN` 并重建报告，所以恢复也能撤销。同一案例已有排队或运行中的任务时，提交与恢复都会返回 409。
- **接口**：`POST /api/cases/<case>/feedback-files`（原始字节 + `X-Filename` 头）上传附件；`POST /api/cases/<case>/revisions`（`{"text", "targets", "files"}`）提交意见，返回 202 与任务；`GET /api/cases/<case>/revisions` 列出各轮；`POST /api/cases/<case>/revisions/<rN>/restore` 恢复。

---

## 其他运行方式

### Agent 对话内路径（推荐）

由对话中的 Agent（如 CodeBuddy / Claude Code）亲自读图分析，质量最高：

```bash
cd src
# 1. 只抽帧，不调用 LLM
python frame_analyzer.py ../downloads/0822/003.mp4 --out-dir ../output/0822_003/frames --max-frames 8

# 2. 让 Agent 逐帧读图，按 src/schema.py 的结构写出 ../output/0822_003/analysis.json

# 3. 让 Agent 按 SKILL.md「prompts.md 产物规范」手写 ../output/0822_003/prompts.md，再出报告对账
python report_builder.py ../output/0822_003 --video ../downloads/0822/003.mp4

# 备用（消耗 ZenMux API）：用生成器写提示词，并自动生成 report.html
python shot_prompt_generator.py ../output/0822_003/analysis.json \
  --output-dir ../output/0822_003 --video ../downloads/0822/003.mp4
```

`pipeline.py` / 本地服务默认会把第 2、3 步自动交给 `agy`（Gemini 直接看视频含音轨；备用 `codex exec` → `claude -p`）完成，见「本地服务」。

### frames 路径

```bash
python gemini_video_case_analyzer.py video.mp4 --analyzer frames \
  --vision-model openai/gpt-5.2 --max-frames 24 --output-dir ../output/<case>
```

### 只重跑提示词（已有 analysis.json）

```bash
python shot_prompt_generator.py ../output/<case>/analysis.json --output-dir ../output/<case> \
  --model anthropic/claude-opus-4.6 --style-hint "..."
```

### 只重建报告

修改了 `analysis.json` 或 `prompts.md` 后，重建报告即可同步：

```bash
python report_builder.py ../output/<case>                        # 自动从 downloads/ 找原视频
python report_builder.py ../output/<case> --video /path/to.mp4   # 显式指定原视频
python report_builder.py --index ../output                       # 只刷新总览页
```

---

## 可视化报告

`report.html` 是单文件交互页，关键帧内嵌，原视频按相对路径引用：

| 模块 | 内容 |
|------|------|
| 监看台 | 播放器与当前节拍联动；循环、0.25×–2× 变速、逐帧步进、画中画 |
| 多轨节奏仪表盘 | 实测切点 / 分析节拍 / 注意力 / 画面运动 / 响度与起音点 / 亮度共用时间轴；切点落在起音点上标绿 |
| 节拍拆解 | 每拍首尾关键帧并排，运镜描述旁标注实测运动量；支持筛选、搜索、大图 |
| 机制 / 视觉 / 节奏 / 迁移骨架 | `analysis.json` 全部结论；色板同时展示像素聚类实测色 |
| A/B/C Prompt | 分版切换、分段复制或整版复制；自动标出违反「禁止时间戳」约定的写法 |
| 质量对账 | 片长、画幅、镜头数、运镜、峰值时刻、Prompt 约定，逐条与实测比对 |

快捷键：`Space` 播放、`← →` 切节拍、`J L` ±1 秒、`, .` 逐帧、`R` 循环、`P` 画中画、`/` 搜索、`1-3` 切 Prompt 版本、`T` 明暗主题、`?` 帮助。

> 报告引用原视频的相对路径，移动 `output/` 时请连同 `downloads/` 一起移动，或使用 `--video` 重新指定。

---

## 输出文件

每个 case 目录 `output/<case>/` 包含：

| 文件 | 说明 |
|------|------|
| `analysis.json` | 结构化分析结果（第 ① 步） |
| `analysis.md` | Markdown 分析报告 |
| `shot_prompts.json` | 提示词结构化中间产物 |
| `prompts.md` | 最终交付物：A/B/C 三版人物参考图 Prompt + 视频 Prompt |
| `report.html` | 交互式可视化报告 |
| `measure.json` | ffmpeg 实测缓存（机器生成，勿手改；`--force` 强制重测） |
| `frames/`、`report_assets/` | 关键帧、胶片条、HEVC/4K 源的 720p 播放代理 |

> 根目录的 `output/`、`downloads/`、`goodcase/` 与视频文件均已加入 `.gitignore`，不会提交；仓库只附带 `examples/output/` 一个示例。克隆后按上述步骤运行即可在本地得到同样的报告。

---

## 目录结构

```text
.
├── SKILL.md                     # Agent Skill 定义（分析规范与三种路径说明）
├── LICENSE                      # GNU AGPL-3.0 开源协议
├── requirements.txt
├── docs/
│   ├── api-v1.md                # 本地服务 /api/v1/* 接口契约与 ErrorCode 速查
│   └── images/                  # README 截图
├── examples/
│   └── output/                  # 内置示例：index.html + 0808_001_pub 完整报告
├── src/
│   ├── config.py                # 统一配置加载、原子写 JSON 与密钥脱敏
│   ├── domain.py                # Job/Stage/Revision 状态枚举、ErrorCode 与 CancelToken
│   ├── telemetry.py             # UsageEvent 结构与 output/.usage.jsonl 写入器
│   ├── logging_setup.py         # 结构化 stderr 日志配置（text / json）
│   ├── server.py                # 本地服务：/api 与 /api/v1 工作台 API + 静态报告
│   ├── pipeline.py              # 链接/本地视频 → 下载 → 分析 → 刷新总览（CLI 与服务共用）
│   ├── revisions.py             # 修改意见校验、快照与版本记录
│   ├── agent_runner.py          # 抽帧后自动调用 agy / codex / claude 按路径 C 分析（订阅额度）
│   ├── video_downloader.py      # 分享链接 → 本地视频
│   ├── gemini_video_case_analyzer.py  # 一键全流程入口（gemini / frames 备用路径）
│   ├── frame_analyzer.py        # ffmpeg 抽帧 / frames 路径分析
│   ├── shot_prompt_generator.py # 第 ② 步：生成 A/B/C 提示词
│   ├── report_builder.py        # 第 ③ 步：生成 report.html / index.html
│   ├── report_assets/           # 报告模板、样式与脚本
│   ├── schema.py                # analysis.json 结构定义
│   └── validation.py ...        # 校验与风格约束
├── tests/
├── downloads/                   # 本地视频（不提交）
└── output/                      # 分析产物（不提交）
```

---

## 配置参考

### 主要命令行参数（`gemini_video_case_analyzer.py`）

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--output-dir` | `./output` | 输出目录 |
| `--analyzer` | `gemini` | `gemini` / `frames` |
| `--model` | `gemini-2.5-flash` | Gemini 分析模型 |
| `--vision-model` | `anthropic/claude-sonnet-4.6` | frames 路径多模态模型 |
| `--max-frames` / `--frame-method` | `16` / `interval` | 抽帧数量与策略（`interval` / `scene`） |
| `--prompt-model` | `anthropic/claude-sonnet-4.6` | 提示词生成模型 |
| `--style-hint` | — | 注入 case 特定风格要求 |

`report_builder.py`：`--threshold` 场景切点阈值（默认 0.3，暗场或慢节奏建议 0.15）、`--no-proxy` 关闭 720p 代理、`--force` 忽略缓存。

### 可用模型（ZenMux）

| 模型 | 适合场景 |
|------|----------|
| `anthropic/claude-sonnet-4.6` | 默认，速度与质量平衡 |
| `anthropic/claude-opus-4.6` | 创意写作与风格把控最佳 |
| `openai/gpt-5.2` | 综合能力强 |
| `openai/gpt-5.2-pro` | 深度推理 |
| `google/gemini-3-pro-preview` | 多模态 |

### Seedance SKILL.md

提示词质量取决于是否加载 Seedance 规范 `SKILL.md`，检测顺序：

1. 环境变量 `SEEDANCE_SKILL_PATH`（推荐）
2. 项目根目录 `./SKILL.md`

未检测到时使用模型内置知识生成，质量略低但仍可用。

### 提示词约定

最终提示词统一为轻量四段式：

```text
主体：@主体/角色参考图
场景：@场景参考图
音乐：参考近期抖音热门 BGM 方向，写明曲目/类型、BPM、音色、情绪和卡点；同时生成对应音效
连续动作 / Shot 描述
```

- BGM 默认启用；明确不要 BGM 时追加 `--music-mode off`。
- 不使用拼接式分镜故事板，不写 `[0-3秒]` 类时间戳，不重复参考图已表达的细节。

---

## 测试

```bash
python -m unittest discover -s tests
```

---

## 核心定位

| 不做 | 做 |
|------|----|
| 自动剪辑 | 拆解视频的传播机制与视觉语言 |
| 直接产出最终成片 | 生成可直接使用的 Seedance 提示词 |
| 通用视频下载服务 | 为 AI 视频工作流提供可复用的中间层 |

---

## 致谢

可视化报告的交互思路（单文件报告、播放器与节拍联动、「代码实测 + 模型判断」对账）参考了 [reelbench-skills](https://github.com/eternityspring/reelbench-skills)（Apache-2.0）。本仓库的代码与视觉设计为独立实现。

---

## 开源协议

本项目采用 [GNU AGPL-3.0](LICENSE) 开源协议。个人与本地研究可自由使用与修改；若将其作为网络服务对外提供，须遵守 AGPL-3.0 开源条款，或另行获取商业授权。
