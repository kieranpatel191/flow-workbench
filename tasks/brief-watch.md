# 任务单：只读 gflow 数据库，输出任务快照与事件

## 目标
新建 `backend/src/studio/watch.py`：以只读方式读 gflow-cli 的本地数据库 `gflow.db`，把「队列任务」和「终端直接运行的操作」统一成 `studio.models.TaskView`，并对比前后两次快照产出 `studio.models.Event`。

## 只改这些文件
- 新建 `backend/src/studio/watch.py`
- 新建 `backend/tests/test_watch.py`
不要改 `models.py`、`pyproject.toml`，不要动 `vendor/`、`design/`。不装依赖。

## 背景（务必先读源码核实，不确定的写在交回里）
- gflow-cli 0.109.0 已装在 `backend/.venv`，源码参考 `vendor/gflow-cli/src/gflow_cli/`。
- 数据库路径：`gflow_cli.config.get_settings().resolved_db_path()`，默认 `<GFLOW_CLI_HOME>/gflow.db`；WAL 模式。
- 队列表 `generation_queue`：见 `data/migrations/0007_queue.sql`、`0009_queue_claims.sql`、`0010_queue_abort_states.sql`；检查点结构见 `worker/queue.py` 的 `make_checkpoint_document`（phase: claimed / submit_attempted / remote_started / completed …，may_have_spent，media_ids，catalog_operation_id …）。
- 操作表 `operations`：见 `data/migrations/0001_initial.sql`、`0006_*`、`0008_*`；status: started / succeeded / failed（`data/models.py` 的 OperationStatus）。终端直接运行的 `gflow video t2v` 等会写这里。
- 队列任务执行时也会写 operations。**同一次生成不能出现两次**：请在源码里确认队列行与 operations 行怎么关联（检查点里的 `catalog_operation_id`？`flow_operation_id` 与检查点 `operation_id`？），按确认的方式去重，并在交回里写明依据（文件和行号）。

## 接口（照这个写）
```python
class GflowDbReader:
    def __init__(self, db_path: pathlib.Path, app_task_ids: Callable[[], set[str]] = lambda: set()): ...
        # 以只读打开：sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)，再 PRAGMA query_only=ON
        # 数据库文件不存在时不报错，snapshot() 返回空列表
    def snapshot(self, limit: int = 200) -> list[TaskView]:  # 按 updated_at 倒序
        # 队列行：source = "app" if task_id in app_task_ids() else "mcp"；id = task_id
        # 未被队列关联的 operations 行：source = "term"；id = "op:" + operations.id
    def close(self) -> None

def diff(prev: dict[str, TaskView], cur: dict[str, TaskView], now_iso: str) -> list[Event]:
    # 新出现 → task.created；stage 变了 → task.stage（data 带 from/to）；其他字段变了 → task.updated；消失 → task.removed

class Watcher:
    def __init__(self, reader: GflowDbReader, interval_s: float = 0.5): ...
    async def events(self) -> AsyncIterator[Event]:   # 每隔 interval_s 读一次快照并 diff；第一次只建立基线，不发 created
    def latest(self) -> list[TaskView]
```
阶段映射（写成一个纯函数并单测）：
| gflow 数据 | Stage |
|---|---|
| queue pending | queued |
| queue processing，检查点为空或 phase=claimed | preparing |
| 检查点 phase=submit_attempted | submitted |
| 检查点 phase=remote_started | generating |
| queue completed | done |
| queue failed | failed |
| queue cancelled | cancelled |
| queue indeterminate / abandoned | unknown |
| operations started / succeeded / failed | generating / done / failed |
kind：队列行用 task_type（转成 t2v/i2v/r2v/t2i/i2i/extend… 的短名，按源码里的实际取值）；operations 行用 mode 字段。
prompt_preview：队列 payload 里的 prompt（截 80 字）；operations.prompt（可能被脱敏为空）。不要输出凭据或签名链接。
may_have_spent：检查点的 may_have_spent；operations 行为 None。error：只取类型与 detail 的前 200 字。

## 测试要求
- 用临时目录作 GFLOW_CLI_HOME，**用 gflow_cli 自己的 `DataStore.open()` 建库（跑迁移）**，再用它的 `QueueRepository` / `DataRepository` 或直接 SQL 插入行，不要手写建表语句。
- 覆盖：每一行映射；队列与操作去重；app_task_ids 区分 app/mcp；diff 的四种事件；只读（对 reader 的连接执行写语句必须报错；snapshot 前后数据库文件内容哈希不变）；库不存在时返回空；Watcher 第一次不发 created、之后插入一行能在一个周期内收到 task.created（用 interval_s=0.05，pytest-asyncio）。
- `cd backend && uv run pytest tests/test_watch.py -q` 全绿。

## 交回
实现说明、去重依据（文件:行号）、你不确定的地方。
