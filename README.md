# Flow 工作台

一个本机运行的 Google Flow 生成工作台。引擎是开源的 [gflow-cli](https://github.com/ffroliva/gflow-cli)（作为依赖安装，不改它的代码）；工作台在它前面加了界面、实时进度、节奏控制和预算批准。

终端里直接运行的 `gflow`、Agent 通过 MCP 发起的生成、在工作台里点的生成，都会出现在同一个任务流里。

## 启动

```bash
cd backend
uv sync                      # 第一次
uv run studio serve          # 启动后端，同时拉起 gflow serve
```

浏览器打开 <http://127.0.0.1:8780>。

第一次使用要登录 Google 账号（只需一次，会弹出 Chrome 窗口）：

```bash
cd backend && uv run gflow auth login --browser chrome
```

只想在终端里看所有入口的任务进度：

```bash
cd backend && uv run studio watch
```

## 能做什么

| 功能 | 说明 |
|---|---|
| 生成 | 文生视频、图生视频（首帧 + 尾帧）、参考图生视频、生图 |
| 核价 | 提交前读取 Flow 的实时报价，不花积分（`--max-credits 0`） |
| 三秒撤回 | 按「生成」后 3 秒内可撤回，不进 Flow、不扣积分 |
| 实时进度 | 右栏状态机：排队 → 准备 → 提交 → 生成中 → 完成；「扣点线」标出何时起无法取消 |
| 节奏控制 | 所有入口共用：最少间隔、10 分钟上限（最多 13 次）、被拒后冷却；设置窗口里可调 |
| 预算与批准 | 每日上限、单次批准门槛、每月预算、Agent 花积分开关；超额时按住批准 |
| 媒体库 | 作品缩略图、详情里直接播放；在终端里做过的 Flow 超分版本会自动挂在原片旁边 |
| 详情操作 | 末帧当首帧、按 F 抓任意帧（本地完成）、延长一段（先核价） |
| 默认画质 | 直接生成 720p（Omni 1.2 Flash 每秒约 3 点，以核价为准）；也可改 360p 省积分 |

## 已知限制

- 不做超分：需要 720p 就直接生成 720p。Flow 不为 360p 成片提供 1080p；Colab 放大方案试过，开机经常分不到 GPU，已放弃。
- 进度只能细到 gflow 真实提供的五个阶段；更细的阶段（占用账号、核价、下载、核对）要等上游加事件出口。
- 每秒单价没有官方价目表，界面上的预估来自第三方汇总；以「核价」读到的为准。
- 分镜、角色、项目分组在设计稿里有，正式界面暂未接通，已隐藏。
- 目前在浏览器里使用；打包成独立 Mac 应用（Tauri）尚未做。

## 目录

```
backend/   后端（Python 包 studio）：engine 接 gflow、watch 读进度、policy 节奏与预算、api 接口
app/       正式界面：index.html（交互）+ live.js（接真实数据）；地址加 ?demo 看演示数据
design/    设计稿
docs/      规格
tasks/     待办与经验
```

## 测试

```bash
cd backend && uv run pytest -q
```
