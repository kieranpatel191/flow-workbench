# Flow 工作台 · 待办

## 第一段：地基（规格见 docs/spec-phase1.md）
- [x] 设计稿 v0.4 定稿（design/workbench.html）
- [x] 后端骨架，gflow-cli 0.109.0 以依赖方式装好
- [x] policy：节奏、预算、批准（Codex 写了存储层后停滞，总管接手）｜27 项测试通过；只读审查进行中
- [x] watch：只读 gflow.db → 任务与事件（Antigravity）｜27 项测试通过，去重依据已核实
- [x] engine：启停 gflow serve、MCP 调用（总管）｜scripts/smoke_engine.py 通过
- [x] api / cli：HTTP + SSE、studio serve / studio watch（总管）｜scripts/smoke_watch.py：最慢 0.31 秒
- [x] 真实生成一次：Omni 1.2 Flash 360p 4 秒，核价 4 点（零扣点核价法：max_credits=0），经工作台排定→预算→节奏→gflow，约 80 秒完成，自动记账 4 点；成片 640×360、4.03 秒（design/runs/first-run.jpg）

## 第二段：界面（之后）
