# 任务单：项目分组与角色的后端接口

## 目标
给工作台补两组接口：项目（只读）、角色（列出 + 新建）。

## 只改这些文件
- 修改 `backend/src/studio/media.py`：`list()` 的每项增加 `project_id`（Flow 项目 ID）和 `project_title`
- 新建 `backend/src/studio/projects.py`：`ProjectsReader`（只读 gflow.db）
- 修改 `backend/src/studio/api.py`：只**新增**路由，在 `Studio.__init__` 里新增 `self.projects`；角色新建走已有的 `submit()` 流水线（见下），在 `TOOLS` 里加一项、在 `GenerateIn.kind` 里加一个取值，`_run_job` 里同步工具的分支照 `gflow_upscale_video` 的写法扩展到角色新建
- 新建 `backend/tests/test_projects.py`、`backend/tests/test_characters.py`
不要动 `policy*.py`、`watch.py`、`models.py`、`engine.py`、`quote.py`、`app/`、`design/`、`vendor/`。不装依赖。

## 背景（先读源码核实）
- 上游源码：`vendor/gflow-cli/src/gflow_cli/`。表结构：`data/migrations/0001_initial.sql`（`projects` 表：id, profile_name, flow_project_id, title, source, created_at；`operations.flow_project_id`；`assets`、`operation_assets`）。
- 角色文档：`vendor/gflow-cli/docs/CHARACTER.md`；MCP 工具 `gflow_character_list`、`gflow_character_create`（`mcp/character_tools.py`）。角色属于某个 Flow 项目。新建角色会生成参考图（可能扣点或计每日图片配额，需在交回里说明你查到的结论和依据），并驱动 Flow 网页（会弹出 Chrome 窗口）。
- 只读打开数据库的写法照 `watch.py`（mode=ro + query_only）。MCP 调用用 `s.engine.call(tool, args)`。

## 接口
- `GET /api/projects` → `[{"id": flow_project_id, "title": 标题或「未命名项目」, "count": 作品数, "last_at": 最近一条作品时间}]`，按 last_at 倒序。作品数按 operations / assets 关联统计（核实后选一种并写明依据）。
- `GET /api/media` 每项增加 `project_id`、`project_title`（取不到为 null）。超分版本（`d_` 开头）沿用原片的。
- `GET /api/characters?project=<flow_project_id>` → 调 MCP `gflow_character_list`，返回 `[{"id", "name", "image": 头像本地路径或 null, "voice": …}]`（按上游实际返回字段映射，原始字段放 `raw`）。结果按项目缓存 5 分钟；`refresh=true` 跳过缓存。上游报错时返回 `{"items": [], "error": {type, detail}}`，不要抛 500。
- 新建角色：`POST /api/generate`，`kind="character"`，`args={"project", "name", "image", "voice"?, "personality"?}` → 映射到 MCP `gflow_character_create`（同步执行，没有 wait 参数的话照超分的同步分支处理；有 wait 参数就照延长的排队写法）。阶段与结果以 `task.stage` 事件推出，`task.kind="character"`，完成后清掉该项目的角色缓存。`credits_est` 由调用方传；预算与批准照常生效。

## 测试
- `test_projects.py`：临时 GFLOW_CLI_HOME，用 gflow 的 `DataStore.open()` 建库、`DataRepository` 插入 profile/project/operation/asset/local_file；覆盖项目列表（数量、标题缺失、排序）与媒体项带项目字段。
- `test_characters.py`：假引擎，覆盖列表映射、缓存命中与 refresh、上游报错不抛 500、新建角色经流水线调到 `gflow_character_create` 且参数正确、完成后缓存被清。
- `cd backend && uv run pytest -q` 全绿（现有 95 项不能坏）。

## 交回
实现说明；新建角色扣不扣积分的结论与依据（文件:行号）；`gflow_character_list` 是否会弹出浏览器；不确定的地方。
