# 第一段「地基」规格

## 目标
工作台后端（Python 包 `studio`，目录 `backend/`）以 gflow-cli 0.109.0 为引擎，做到：
1. 终端、MCP、工作台三个入口发起的生成，都能在一个事件流里实时看到；
2. 工作台发起的生成，先过「节奏」和「预算/批准」两道闸，再交给 gflow 执行；
3. 全程只走 gflow-cli 的公开面：`gflow … --json`、MCP 工具、只读它的数据库。不改它的代码。

## 不做（本段）
- 界面（第二段）。MCP 代理给外部 Agent 用（第三段）。分镜、超分、Colab（第五段）。
- 不写 gflow 的数据库；不引用 `gflow_cli` 的私有模块做执行（测试里可以用它的 `DataStore` 建测试库）。

## 架构
```
工作台界面 / studio CLI
        │ HTTP + SSE（127.0.0.1）
   studio.api ──► studio.policy（节奏、预算、批准，自己的 studio.db）
        │
   studio.engine ──► 子进程 `gflow serve`（上游自带的 MCP HTTP 服务）
        │                 └─ MCP 工具 gflow_generate_video/image(wait=false) → 上游队列在后台执行
   studio.watch  ──► 只读 gflow.db：generation_queue（含检查点）+ operations（终端直接运行的命令）
```

## 阶段映射（来自上游真实数据）
| 我们的阶段 | 来源 |
|---|---|
| queued | generation_queue.status = pending |
| preparing | status = processing，检查点为空或 phase = claimed |
| submitted | 检查点 phase = submit_attempted |
| generating | 检查点 phase = remote_started；operations.status = started |
| done | status = completed；operations.status = succeeded |
| failed | status = failed；operations.status = failed（带 error_type） |
| cancelled | status = cancelled（提交前取消，未扣点） |
| unknown | status = indeterminate 或 abandoned（可能已扣点） |
细粒度的「占用账号 / 启动浏览器 / 核价 / 下载 / 核对」需要上游加事件出口，第一段先不做，界面上合并为「准备」和「收尾」。

## 共享类型：`backend/src/studio/models.py`（总管已写好，执行者不要改）

## 模块与分工
| 文件 | 内容 | 谁做 |
|---|---|---|
| `models.py` | 共享类型 | 总管 |
| `policy.py`、`policy_store.py` | 节奏、预算、批准的纯逻辑与持久化 | Codex（涉及积分，要严谨） |
| `watch.py` | 只读 gflow.db → TaskView 快照 → 事件 | Antigravity |
| `engine.py` | 启停 `gflow serve`、MCP 调用、版本与能力 | 总管 |
| `api.py`、`cli.py` | HTTP/SSE 接口、`studio serve` / `studio watch` | 总管 |

## 验收（第一段）
1. `uv run pytest` 全绿；policy 的边界用例全覆盖（见任务单）。
2. 在临时 GFLOW_CLI_HOME 里：往 gflow.db 插入队列行和操作行，`studio watch` 1 秒内打印出对应任务和阶段变化。
3. `studio serve` 能拉起 `gflow serve`，通过 MCP 调 `gflow_list_models`、`gflow_auth_status`（不扣点）成功。
4. 真实生成一次 360p、4 秒的 Omni 视频（约 4 点）：需要用户先登录，且报价后经用户同意，单独进行。
