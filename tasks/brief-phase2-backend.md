# 任务单：第二段后端接口（设置、核价、媒体库、余额）

## 目标
给工作台界面补齐后端接口。新建两个模块，并在 `api.py` 的 `create_app` 里挂上路由。

## 只改这些文件
- 新建 `backend/src/studio/media.py`（媒体库：只读 gflow.db 的作品、本地文件、缩略图）
- 新建 `backend/src/studio/quote.py`（零扣点核价 + 报价缓存；余额读取 + 缓存）
- 修改 `backend/src/studio/api.py`：只在 `create_app()` 里**新增**路由，在 `Studio.__init__` 里新增 `self.media`、`self.quoter` 两个属性；不要改已有的流水线逻辑（`_run_job`、`on_task_event`、`committed`）
- 新建 `backend/tests/test_media.py`、`backend/tests/test_quote.py`、`backend/tests/test_routes.py`
不要动 `policy.py`、`policy_store.py`、`watch.py`、`models.py`、`engine.py`、`app/`、`design/`、`vendor/`。不装依赖。

## 背景（先读，核实后再写）
- gflow-cli 0.109.0 在 `backend/.venv`，源码参考 `vendor/gflow-cli/src/gflow_cli/`。数据库表见 `data/migrations/*.sql`：`assets`、`local_files`、`operation_assets`、`operations`。本地文件路径在 `local_files`（核实字段名，注意 0011 迁移的 `superseded_at`：被取代的文件不要返回）。
- 已验证的零扣点核价：`gflow video t2v "<prompt>" --model omni-1.2-flash --duration 4 --resolution 360p --aspect 16:9 --max-credits 0 --json` 退出码 45，stdout 是 JSON：`{"status":"fail","error":{"type":".../credit-cap-exceeded","quoted":4,"charged":"no",...}}`。i2v 加 `--initial-frame <路径>`；r2v 用 `--ref <路径>`（可多个）。**绝不能**用大于 0 的 `--max-credits` 去核价。
- 余额：`gflow credits user --json` → `{"status":"ok","credits":25050,...}`（Mac 上会短暂启动无头浏览器，要缓存）。
- gflow 可执行文件用 `studio.engine.gflow_bin()`。子进程环境沿用 `os.environ`（本机有代理设置，不要清掉）。
- 已有接口风格见 `api.py`：`/api/state`、`/api/generate`、`/api/jobs/{id}/undo`、`/api/jobs/{id}/decision`。

## 接口
### 设置（用已有的 `s.policy`）
- `GET /api/settings` → `{"pace": PaceSettings 的 dict, "budget": BudgetSettings 的 dict, "suggestion": policy.suggestion()}`
- `PUT /api/settings/pace`（body = PaceSettings 的 dict）、`PUT /api/settings/budget`（body = BudgetSettings 的 dict）、`POST /api/settings/plan`（body `{"plan": "pro|ultra|ultra20"}`）。校验失败（policy 抛 ValueError）→ 422，`{"detail": 中文原因}`。成功返回最新的 `GET /api/settings` 内容，并 `s.emit("engine.status", settings_changed=True)`。

### 核价 `quote.py`
```python
class Quoter:
    def __init__(self, run: Callable[..., Awaitable[tuple[int, str, str]]] = <调 gflow 子进程>, ttl_s: float = 600): ...
    async def quote(self, kind: Literal["video","image"], args: dict) -> dict
        # 图片：直接返回 {"credits": 0, "source": "free"}，不调 gflow
        # 视频：按 args 拼 `gflow video <mode> ... --max-credits 0 --json`，解析 error.quoted
        #   成功 → {"credits": int, "source": "flow", "at": ISO}；同样参数 ttl_s 内直接返回缓存，source="cache"
        #   读不出报价（其他错误、退出码不是 45、quoted 缺失）→ {"credits": None, "source": "error", "error": {type, detail}}
        #   **若 JSON 里 charged 不是 "no"，或退出码是 0（说明真的提交了）→ 记 error 日志并返回 source="error" 和 charged 原值**
    async def balance(self, *, refresh: bool = False) -> dict   # {"credits": int|None, "at": ISO, "source": "flow|cache|error"}，缓存 ttl 120 秒
```
参数映射（MCP 参数名 → CLI 旗标）：prompt（位置参数）、mode→子命令 t2v/i2v/r2v、model、duration、resolution、aspect、count、initial_frame→--initial-frame、end_frame→--end-frame、reference_images（列表）→ 多个 --ref。未知参数忽略并记日志。
- `POST /api/quote`（body `{"kind": "video", "args": {...}}`）→ 上面的结果
- `GET /api/credits?refresh=false` → balance 结果

### 媒体库 `media.py`
```python
class MediaLibrary:
    def __init__(self, db_path: Path, thumbs_dir: Path): ...   # 只读打开，方式同 watch.py（mode=ro + query_only）
    def list(self, limit: int = 200, kind: str | None = None) -> list[dict]
        # 每项：{"id": assets.id, "media_id": flow_media_id, "kind": "video"|"image", "path": 本地文件路径或 None,
        #        "exists": 文件是否存在, "created_at", "prompt_preview"(≤80 字，脱敏同 watch.py 的 _make_prompt_preview),
        #        "model", "duration_s"(视频，取不到为 None), "operation_id", "command"}
        # 按 created_at 倒序；只返回有本地文件记录的作品
    def file_path(self, asset_id: str) -> Path | None    # 只返回数据库里登记过、且真实存在的文件；防路径穿越
    async def thumb(self, asset_id: str, width: int = 480) -> Path | None
        # 用 ffmpeg 生成 jpg 缩略图（视频取 1 秒处的帧，图片缩放），缓存到 thumbs_dir/<asset_id>_<width>.jpg；没有 ffmpeg 或失败返回 None
```
- `GET /api/media?limit=&kind=` → list
- `GET /api/media/{asset_id}/file` → `FileResponse`；不存在 404
- `GET /api/media/{asset_id}/thumb?w=480` → `FileResponse`（jpg）；失败 404

## 测试
- `test_quote.py`：注入假的 `run`，覆盖：参数映射（t2v/i2v/r2v 各一）、解析 quoted、缓存命中与过期（注入时钟）、退出码 0 或 charged 不是 "no" 时报 error、图片不调子进程、**拼出的命令里 --max-credits 永远是 0**。
- `test_media.py`：用 gflow 的 `DataStore.open()` 在临时 GFLOW_CLI_HOME 建库，用它的 `DataRepository` 插入 assets/local_files/operations；覆盖列表、种类过滤、superseded 的文件不返回、file_path 拒绝未登记路径、缩略图（ffmpeg 在本机可用：用 `ffmpeg -f lavfi -i color=c=red:s=320x180:d=2` 生成测试视频）。
- `test_routes.py`：用 FastAPI TestClient + `Studio(engine=假引擎, policy=内存, reader=假, start_engine=False)`，覆盖设置读写与 422、核价路由（注入假 Quoter）、媒体路由 404。
- `cd backend && uv run pytest -q` 全绿（现有 64 项不能坏）。

## 交回
实现说明；local_files 字段与 superseded 的依据（文件:行号）；不确定的地方。
