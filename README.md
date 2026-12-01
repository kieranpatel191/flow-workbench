<div align="center">

<img src="docs/images/icon.png" width="112" alt="Flow 工作台图标">

# Flow 工作台

**让 Google Flow 生成视频这件事，在命令行里默默跑，在界面上看得清清楚楚。**

一个本机运行的 Google Flow 生成工作台：引擎是开源的 [gflow-cli](https://github.com/ffroliva/gflow-cli)，
命令行、AI Agent、桌面界面三个入口，同一个实时任务流；内置导演助手，用你已登录的 Claude Code / Antigravity / Codex 写提示词、拆分镜、看片点评。

[![CI](https://github.com/kieranpatel191/flow-workbench/actions/workflows/ci.yml/badge.svg)](https://github.com/kieranpatel191/flow-workbench/actions/workflows/ci.yml)
![macOS](https://img.shields.io/badge/macOS-13%2B-000?logo=apple&logoColor=white)
![Windows](https://img.shields.io/badge/Windows-10%2F11%20x64-0078D4?logo=windows&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Tauri](https://img.shields.io/badge/Tauri-v2-24C8DB?logo=tauri&logoColor=white)
![gflow-cli](https://img.shields.io/badge/gflow--cli-0.109.0-6a5cf6)
![MCP](https://img.shields.io/badge/MCP-ready-8e44ad)
![tests](https://img.shields.io/badge/tests-140%20passed-2ea44f)
![License](https://img.shields.io/badge/license-MIT-blue)

<img src="docs/images/workbench-light.png" alt="Flow 工作台主界面" width="100%">

</div>

---

## 它是什么

[gflow-cli](https://github.com/ffroliva/gflow-cli) 能用命令行和 MCP 驱动 Google Flow 生成视频和图片，但它在后台跑的时候你看不见：排到哪了、扣点了没有、为什么失败。

Flow 工作台不改 gflow-cli 一行代码，只读它的数据库、调用它的公开接口，在前面加了一层**实时同步的界面**和一套**花钱护栏**：

| 入口 | 适合谁 | 权限 | 界面上看得到吗 |
|---|---|---|---|
| **命令行 `gflow`** | 你自己、脚本、定时任务 | **最高**：直接驱动 Flow，只受 `--max-credits` 约束 | ✅ 实时出现在任务流里 |
| **桌面应用 / 浏览器** | 想看、想点、想对比的时候 | 按你的设置走：3 秒撤回、每日上限、节奏控制 | ✅ 就是它 |
| **AI Agent（MCP）** | Claude Code、Cursor、Antigravity 等 | 二选一：带护栏的 `studio mcp`，或不设限的 `gflow mcp run` | ✅ 实时出现在任务流里 |
| **导演助手（应用里）** | 想先把想法聊清楚再拍 | 默认只出主意；打开「动手」后走 `studio mcp` 的护栏 | ✅ 卡片上直接跟进度 |

> 简单说：**命令行负责干活，应用负责看和管。** 你在终端里跑的任何 `gflow` 命令，几秒内就会出现在应用的「实时活动」里，从排队到出片一步不落。

## 亮点

<table>
<tr>
<td width="50%"><img src="docs/images/workbench-dark.png" alt="深色模式"><br><b>五阶段状态机，扣点线一目了然</b><br>排队 → 准备 → 提交 → 生成中 → 完成。橙色「扣点线」之前随时撤回不花钱，之后 Flow 已接单。</td>
<td width="50%"><img src="docs/images/compare.png" alt="多版本对比"><br><b>多版本并排对比</b><br>一次出几条就叠成一张；横扫任意一条，所有版本同步走到同一时刻。留下想要的，其余收进 Flow 废纸篓（⌘Z 可恢复）。</td>
</tr>
<tr>
<td><img src="docs/images/approval.png" alt="按住批准"><br><b>Agent 想花钱？你按住才算数</b><br>Agent 单次超过门槛，工作台弹出账单，按住 0.8 秒才批准；也可以一键禁止 Agent 花积分。</td>
<td><img src="docs/images/failure.png" alt="失败说人话"><br><b>失败说人话，给一键对策</b><br>「上传没响应」「超过单次上限」「要点一次同意」「登录失效」……每种都配好按钮：上限调到 N 点再试、切到稳妥节奏、复制登录命令。</td>
</tr>
<tr>
<td><img src="docs/images/quicklook.png" alt="空格速览"><br><b>空格速览</b><br>选中作品按空格，原位放大直接播放；← → 切换。</td>
<td><img src="docs/images/settings.png" alt="节奏与风控"><br><b>节奏与风控</b><br>稳妥 / 标准 / 快三档，最少间隔、10 分钟上限、被拒后自动冷却；建议按真实提交与被拒记录给出。右上角「⚙ 设置」随时打开。</td>
</tr>
</table>

还有这些贴心的小地方：

- **接着拍下一镜**：完成的视频卡片上一键，把末帧放进首帧，光标落到提示词。
- **预计完成时间**：按你本机同类任务用时的中位数估算「约 1 分后完成」。
- **从访达拖进来**：图片直接当首帧；视频自动抓末帧当首帧；拖到「尾帧」格子就是尾帧。
- **零扣点核价**：提交前读取 Flow 的实时报价（`--max-credits 0`），不花一分。
- **三秒撤回**：点了「生成」还有 3 秒后悔，⌘Z 撤回，不进 Flow、不扣点。
- **提示词历史**：在提示词框里按 ↑ ↓ 翻以前写过的。
- **分镜**：镜头排成时间轴，上一镜的末帧自动成为下一镜的首帧，任何一镜失败就停。
- **角色**：用一张图建角色（不扣点），提示词里写 `@名字` 自动改用参考图生视频。
- **今日额度提醒**：用到八成变橙，并告诉你改 360p 还能出几次。
- **Mac 应用**：完成、失败、需要批准都会发系统通知，Dock 图标显示待看数量；关窗只隐藏，后台任务照跑。

## 导演助手：在工作台里和 AI 聊着拍

右栏的「✦ 助手」直接调用你这台电脑上**已经登录**的智能体（Claude Code、Antigravity、Codex……，走 ACP 协议或命令行），不用再填 API 密钥；也可以改用 DeepSeek、Gemini、OpenAI、硅基流动、通义、本地 Ollama 等模型 API。

<table>
<tr>
<td width="50%"><img src="docs/images/assistant-review.png" alt="看片点评"><br><b>看片点评</b><br>选一条成片点「让助手看片」，自动抽开头、中间、结尾 3 帧交给能看图的智能体：哪里好、哪里要改，最后给一张改进后的卡片。</td>
<td width="50%"><img src="docs/images/assistant-storyboard.png" alt="一句话拆分镜"><br><b>一句话拆分镜</b><br>讲个小故事，拆成能接上的几镜；每镜之间标明「接上一镜末帧」还是「硬切」，一键放进分镜时间轴。</td>
</tr>
<tr>
<td><img src="docs/images/assistant-tools.png" alt="让助手动手"><br><b>让助手动手</b><br>打开扳手开关，助手能自己看额度、核价、生成、抓帧；花积分照样受每日上限约束，超过门槛要你按住批准。</td>
<td><img src="docs/images/assistant-polish.png" alt="⌘J 润色"><br><b>⌘J 润色</b><br>在创作区写一句中文，按 ⌘J（Windows 是 Ctrl+J），助手改写成能让 Flow 稳定出好效果的英文提示词，一键替换原文。</td>
</tr>
</table>

回答里的每张**提示词卡片**都能：填入创作区、零扣点核价、直接生成（卡片上实时显示排队 → 生成中 → 完成）、加入分镜。还能「写下一镜」（自动把上一镜末帧放进首帧）、「用这张图写一镜」、把图片或视频直接拖进对话框。

| 智能体 | 接入方式 | 能看图 | 能动手 |
|---|---|---|---|
| Antigravity（`agy`） | ACP（JSON-RPC over stdio） | ✅ | ✅ |
| Claude Code（`claude`） | 非交互流式管道，只读项目级设置（不混入你全局的 hooks） | ✅ | ✅ |
| Codex（`codex`） | `codex exec --json`，原生 `--image` | ✅ | ✅ |
| Gemini CLI、Kimi、Qwen Code、OpenCode、Cursor Agent、Trae、DeepSeek Harness | ACP 或非交互管道 | 部分 | — |
| 模型 API | OpenAI 兼容 `/chat/completions` 流式接口 | 视模型而定 | — |

<img src="docs/images/settings-ai.png" alt="AI 助手设置" width="100%">

在「⚙ 设置 → AI 助手」里能看到这台电脑上装了哪些智能体、点「测试」确认能用、选默认的和模型、调思考强度、填模型 API。密钥只存在本机（权限 0600），对话记录也在本机。

> ACP 网关的设计（智能体清单、免终端 PATH 探测、权限自动应答、各家 CLI 的调用参数）移植自作者本人的 sdown 项目（以 MIT 许可证用于本仓库）。

## 架构

```mermaid
flowchart LR
    subgraph 入口
        CLI["终端 / 脚本<br>gflow video t2v …"]
        APP["Flow 工作台<br>Mac 应用 · 浏览器"]
        AG1["AI Agent<br>studio mcp（带护栏）"]
        AG2["AI Agent<br>gflow mcp run（不设限）"]
    end
    subgraph 本机后端["studio serve · 127.0.0.1:8780"]
        PIPE["3 秒撤回 → 预算/批准 → 节奏控制"]
        WATCH["watch：只读 gflow 数据库<br>→ 实时事件 SSE"]
    end
    ENGINE["gflow-cli<br>（上游原样安装）"]
    DB[("gflow.db<br>队列 · 操作 · 媒体")]
    FLOW(("Google Flow"))

    APP -- "点生成" --> PIPE
    AG1 -- "HTTP" --> PIPE
    PIPE -- "MCP 工具" --> ENGINE
    CLI --> ENGINE
    AG2 --> ENGINE
    ENGINE --> FLOW
    ENGINE --> DB
    DB -. 只读 .-> WATCH
    WATCH -- "实时推送" --> APP
```

- **不改上游**：gflow-cli 以依赖方式安装（`gflow-cli==0.109.0`）。上游升级时改版本号、`uv sync`、跑测试即可。
- **只读它的数据库**：所以无论任务从哪个入口发起，工作台都能实时看到，且绝不会改坏 gflow 的数据。
- **只绑本机**：后端只监听 `127.0.0.1`，并拒绝外站页面的写请求和 DNS 重绑定，网页没法借你的浏览器花积分。

## 快速开始

### 只想用：下载安装包

1. 从 [Releases](https://github.com/kieranpatel191/flow-workbench/releases) 下载：Windows 10 / 11 用 `FlowStudio-…-windows-x64-setup.exe`，Mac（Apple 芯片）用 `FlowStudio-…-macos-arm64.dmg`。
2. 安装后打开。**第一次打开**会自动下载 Python 和依赖（约 1–3 分钟，启动页上有进度，只需这一次），之后秒开。不用装 Python、uv、ffmpeg，也不用克隆仓库。
3. 点创作区上方的 **「登录 Google」**，在弹出的 Chrome 窗口里登录你开通了 Flow 的账号。账号密码只在那个窗口里由你本人输入，工作台不经手。

需要：一个开通了 Google Flow 的账号；建议装好 [Google Chrome](https://www.google.com/chrome/)（Google 经常拦截其他浏览器的自动登录）。第一次准备环境要能连上 Python 和 PyPI 的下载地址。

应用没有签名公证：Mac 第一次打开被拦的话，在「系统设置 → 隐私与安全性」里点「仍要打开」；Windows 弹出 SmartScreen 时点「更多信息 → 仍要运行」。

应用会自己拉起后端和 gflow 引擎，退出时一起关掉（Mac 上关窗口只是藏到 Dock，⌘Q 才退出）。

卸载：Windows 在「设置 → 应用」里卸载，会一并删掉第一次打开时下载的运行环境（约 350 MB）；勾选「删除应用数据」还会删掉工作台的设置、账本和助手对话。Google 登录由 gflow 保存，和命令行共用，不会删。Mac 把应用拖到废纸篓后，运行环境在 `~/Library/Application Support/FlowStudio`，可以手动删掉。

### 开发者、命令行与 Agent：从源码运行

需要 [uv](https://docs.astral.sh/uv/)（会自动装好 Python 3.12）和 Git；ffmpeg 可选（没装就用依赖里自带的那份）。想用导演助手，装好并登录任意一个智能体（Claude Code、Antigravity、Codex……），或准备一个模型 API 密钥。只有自己打包桌面应用时才需要 Rust 与 Node.js。

```bash
git clone https://github.com/kieranpatel191/flow-workbench.git
cd flow-workbench/backend
uv sync
uv run gflow auth login --browser chrome   # 只需一次；也可以之后在工作台里点「登录 Google」
```

桌面应用发现本机有装好 `.venv` 的仓库时，会优先用仓库里的后端（改代码立即生效）。

也可以不开桌面应用，直接在浏览器里用：

```bash
cd backend
uv run studio serve        # 然后打开 http://127.0.0.1:8780
```

## 用法一：命令行（最高权限，后台默默跑）

直接用上游的 `gflow` 命令，工作台不拦、不改，只负责实时展示。适合批量、脚本、定时任务。

```bash
cd backend

# 文生视频：Omni 1.2 Flash，720p，6 秒。--max-credits 是你给自己的保险丝：报价超过就不提交
uv run gflow video t2v "一只红狐在极光下回头，镜头缓慢推近" \
  --model omni-1.2-flash --resolution 720p --duration 6 --max-credits 20 --json

# 先核价、不花钱：上限设 0，gflow 读到报价后拒绝提交
uv run gflow video t2v "同一句提示词" --model omni-1.2-flash --resolution 720p --max-credits 0 --json

# 图生视频（首帧 + 可选尾帧）、生图、看余额
uv run gflow video i2v first.png "她转身走进林子" --end-frame last.png --max-credits 20
uv run gflow image t2i "雪夜里的红狐，电影感"
uv run gflow credits
```

只想在终端里盯着所有入口的进度：

```bash
uv run studio watch
```

输出示意（每行：时间、入口、任务、内容、阶段变化）：

```text
17:28:58  工作台 380095fc-8c16 t2v 一只红狐在极光下回头    排队 → 准备
17:29:05  MCP    5071ce43-d7fe i2v the fox stands         生成中 → 完成
17:29:12  终端   op:d9c07a1f   character 红狐               新任务 · 完成
```

> 命令行发起的生成**不经过**工作台的预算与批准（工作台拦不住终端），所以记得带 `--max-credits`。花掉的点数会在应用里实时看到。

## 用法二：在应用里操作

打开应用，左边是资料库、项目、入口、花费、节奏；中间上方写提示词、下方是作品；右边是实时活动和详情。

| 操作 | 方法 |
|---|---|
| 生成 | 写提示词，点「生成」或 ⌘↩；3 秒内 ⌘Z 撤回 |
| 核价（不花钱） | 「核价」或 ⇧⌘P |
| 首帧 / 尾帧 | 从作品里拖进来、从访达拖进来，或在完成卡片上点「接着拍下一镜」 |
| 速览 | 选中作品按空格；← → 切换 |
| 对比版本 | 「数量」设 2–4，完成后点作品上的「N 个版本」 |
| 收进废纸篓 | 右键作品；⌘Z 恢复 |
| 设置 | 右上角「⚙ 设置」或 ⌘, |
| 命令面板 | ⌘K |
| 日志抽屉 | ⌘L |

## 用法三：让 AI Agent 调用

有两种接法，看你要护栏还是要全权：

| | `studio mcp`（推荐给 Agent） | `gflow mcp run`（上游原版） |
|---|---|---|
| 花积分 | 按「Agent」规则：可一键禁止；单次超门槛要你在工作台按住批准；计入每日上限 | 不受工作台约束 |
| 节奏控制 | ✅ 与工作台共用 | ❌ |
| 在工作台里看到 | ✅ 卡片标「Agent」 | ✅ 卡片标「MCP」 |
| 需要工作台开着 | 是 | 否 |
| 工具 | 7 个精简工具（见下） | gflow 全部工具 |

### 接法 A：`studio mcp`（带护栏）

**Claude Code**

```bash
claude mcp add flow-studio -- /你的路径/flow-workbench/backend/.venv/bin/studio mcp
```

**Cursor / Antigravity / Claude Desktop 等**（JSON 配置）

```json
{
  "mcpServers": {
    "flow-studio": {
      "command": "/你的路径/flow-workbench/backend/.venv/bin/studio",
      "args": ["mcp"]
    }
  }
}
```

工具一览：

| 工具 | 做什么 | 花钱吗 |
|---|---|---|
| `flow_status` | 余额、今日/本月花费与上限、Agent 能不能花、批准门槛、现在能不能提交 | 否 |
| `flow_quote` | 读 Flow 的实时报价 | 否 |
| `flow_generate_video` | 文生 / 图生 / 参考图生视频；没给预估会先自动核价，并把报价设成上限 | 是（受护栏约束） |
| `flow_generate_image` | 生图 | 否 |
| `flow_job` | 查一个请求：状态、Flow 阶段、错误、成片路径 | 否 |
| `flow_media` | 最近的作品与本地文件路径 | 否 |
| `flow_grab_frame` | 从视频里本地抓一帧（末帧或任意秒），可直接当下一镜的首帧 | 否 |

一次典型的 Agent 对话：

> 「先看看今天还能花多少，然后用 720p 生成 6 秒的红狐回头，完成后抓末帧再接一镜。」
>
> Agent：`flow_status` → `flow_generate_video`（自动核价 18 点，低于门槛，直接提交）→ 等待完成 → `flow_grab_frame` → `flow_generate_video(mode="i2v", initial_frame=…)`

如果某一步超过批准门槛，工作台会弹出账单并发系统通知，Agent 那边返回 `awaiting_approval`，你按住批准后它继续。

### 接法 B：上游 `gflow mcp`（全权）

```bash
cd backend
uv run gflow mcp setup --target cursor     # 也支持 claude-desktop、vscode
# 或手动配置：command = backend/.venv/bin/gflow，args = ["mcp", "run"]
```

Agent 拿到 gflow 的全部工具，花钱不经过工作台，但它发起的任务照样实时出现在工作台里。

### 接法 C：让 Agent 直接跑命令行

能执行 shell 的 Agent（如 Claude Code）可以直接跑上面「用法一」的 `gflow` 命令，权限最高。建议在给 Agent 的说明里要求它每条都带 `--max-credits`。

## 预算与风控

所有护栏都在「⚙ 设置」里，改了立即生效：

- **会员档位**：内置 Pro / Ultra / Ultra 20x 的月度点数，用来算每月预算。
- **每日上限**：超过时「要批准」或「直接拦下」；进行中的请求也算在内，几条一起发不会冲破上限。
- **批准门槛**：Agent 单次超过多少点要你按住批准；也可以让工作台自己的请求也走批准。
- **Agent 花积分开关**：一键关闭，Agent 只能生图和查询。
- **节奏**：最少间隔、10 分钟上限（默认 10 次，硬上限 13 次）、Flow 拒绝后自动冷却。
- **记账**：以 gflow 自己报告的「扣没扣点」为准，明确没扣点的失败不记账。

## HTTP 接口

后端也能被你自己的脚本调用（只接受本机请求）：

| 接口 | 说明 |
|---|---|
| `GET /api/state` | 引擎、任务、进行中的请求、节奏、预算 |
| `GET /api/events` | 实时事件流（SSE） |
| `POST /api/generate` | 发起生成：`{kind, args, credits_est, source}` |
| `GET /api/jobs/{id}` | 一个请求的完整状态与成片 |
| `POST /api/jobs/{id}/undo` · `/decision?approve=` | 撤回 · 批准或拒绝 |
| `POST /api/quote` · `GET /api/credits` | 零扣点核价 · 余额 |
| `GET /api/media` · `POST /api/media/{id}/frame` | 作品库 · 本地抓帧 |
| `POST /api/media/{id}/trash` · `/restore` | 收进 Flow 废纸篓 · 恢复（不扣点） |
| `POST /api/uploads?name=` | 上传本地图片或视频（视频可顺手抓帧） |

## 打包桌面应用

```bash
cd desktop
npx @tauri-apps/cli@2 build --bundles app,dmg     # macOS
npx @tauri-apps/cli@2 build --bundles nsis        # Windows
```

每次推送到 `main`，[GitHub Actions](.github/workflows/ci.yml) 会在 Windows / macOS / Linux 上跑后端测试，并在 GitHub 的 Windows x64 云电脑和 macOS 上打出安装包；推送 `v*` 标签时安装包自动发到 Releases。

- 打包前先运行 `bash desktop/scripts/stage-runtime.sh`：把后端源码、`uv.lock`、界面和 uv 放进安装包（CI 会自动做）。装好的应用第一次打开时用这份 uv 按 `uv.lock` 装好环境，放在 `%LOCALAPPDATA%\FlowStudio\runtime`（Windows）或 `~/Library/Application Support/FlowStudio/runtime`（macOS）；应用升级后依赖有变化会自动再同步一次。
- 推送 `v*` 标签时，如果 macOS 打包任务排不上 GitHub 的 Apple 芯片云电脑（失败信息是 "The job was not acquired by Runner"），在 Apple 芯片的 Mac 上检出这个标签，运行 `bash desktop/scripts/release-mac-local.sh v0.2.2`，脚本会在本机打 dmg 并传到对应版本的 Releases。
- 找后端的顺序：环境变量 `FLOW_STUDIO_BACKEND` → 你在启动页选过的仓库 → 打包时的仓库位置 → 用户目录下常见位置（`development/`、`Documents/`、`Desktop/` 里的 `flow-workbench`，都要求 `backend/.venv` 已装好）→ 安装包自带的后端。
- macOS 上后端通过交互式 zsh 启动，能读到 `~/.zshrc` 里的代理设置；日志在 `~/Library/Logs/FlowStudio/backend.log`。Windows 上直接启动、不弹命令行窗口，日志在 `%LOCALAPPDATA%\FlowStudio\Logs\backend.log`。
- 8780 端口上已经有后端（比如开发时手动起的）就直接复用，退出时不会关掉它。

## 项目结构

```text
backend/    Python 包 studio
  engine.py     启停 gflow serve、调用 MCP 工具
  watch.py      只读 gflow.db，转成任务与实时事件
  policy.py     节奏、预算、批准
  api.py        HTTP + SSE 接口（只接受本机来源）
  agent_mcp.py  给 Agent 的 studio mcp
  ai/           导演助手：智能体探测与驱动（ACP / CLI / API）、会话、提示词卡片格式
  cli.py        studio serve / watch / mcp
app/        界面：index.html（交互）+ live.js（接真实数据）+ assistant.js（导演助手）；地址加 ?demo 看演示数据
desktop/    桌面外壳（Tauri v2，macOS / Windows）：拉起后端、系统通知、角标、中文菜单
docs/       规格与截图
tasks/      开发记录：待办、经验教训
```

## 测试

```bash
cd backend && uv run pytest -q        # 154 项，不联网、不扣点；智能体用假脚本模拟
```

## 已知限制

- 进度只能细到 gflow 真实提供的五个阶段。
- 每秒单价没有官方价目表，界面预估来自第三方汇总，以「核价」读到的为准。
- 第一次往 Flow 上传图片时，Flow 会弹一次「上传条款」确认，要你本人在 Flow 网页上同意一次。
- 角色在视频里还不能用 `@名字`（上游限制），工作台会自动改成参考图生视频。
- 从访达拖进来的文件存在 `~/Library/Application Support/flow-studio/uploads/`，不会自动清理。

## 致谢与声明

- 生成能力全部来自 [gflow-cli](https://github.com/ffroliva/gflow-cli)（MIT，作者 Flavio Oliva）。本项目不修改它的代码。
- 本项目与 Google 无关。使用 Google Flow 请遵守其服务条款；自动化操作有被风控的风险，请保持合理的节奏。

## 许可证

[MIT](LICENSE)
