# Flow 工作台 · 待办

## 第一段：地基（规格见 docs/spec-phase1.md）
- [x] 设计稿 v0.4 定稿（design/workbench.html）
- [x] 后端骨架，gflow-cli 0.109.0 以依赖方式装好
- [ ] policy：节奏、预算、批准（Codex）｜验收：tests/test_policy.py 全绿 + 总管补边界用例
- [ ] watch：只读 gflow.db → 任务与事件（Antigravity）｜验收：tests/test_watch.py 全绿 + 去重依据核实
- [ ] engine：启停 gflow serve、MCP 调用（总管）｜验收：不扣点调用 gflow_list_models 成功
- [ ] api / cli：HTTP + SSE、studio serve / studio watch（总管）｜验收：插入队列行 1 秒内看到事件
- [ ] 真实生成一次（需用户登录、确认点数）

## 第二段：界面（之后）
