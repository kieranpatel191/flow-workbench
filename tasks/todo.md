# Flow 工作台 · 待办

## 第一段：地基（规格见 docs/spec-phase1.md）
- [x] 设计稿 v0.4 定稿（design/workbench.html）
- [x] 后端骨架，gflow-cli 0.109.0 以依赖方式装好
- [x] policy：节奏、预算、批准（Codex 写了存储层后停滞，总管接手）｜27 项测试通过；只读审查进行中
- [x] watch：只读 gflow.db → 任务与事件（Antigravity）｜27 项测试通过，去重依据已核实
- [x] engine：启停 gflow serve、MCP 调用（总管）｜scripts/smoke_engine.py 通过
- [x] api / cli：HTTP + SSE、studio serve / studio watch（总管）｜scripts/smoke_watch.py：最慢 0.31 秒
- [x] 真实生成一次：Omni 1.2 Flash 360p 4 秒，核价 4 点（零扣点核价法：max_credits=0），经工作台排定→预算→节奏→gflow，约 80 秒完成，自动记账 4 点；成片 640×360、4.03 秒（design/runs/first-run.jpg）

## 第二段：界面
- [x] 后端接口：设置读写、零扣点核价（缓存 10 分钟）、媒体库与缩略图、余额（Antigravity，总管验收）
- [x] 前端：app/index.html + app/live.js 接真实接口与事件流；后端在 / 托管界面
- [x] 浏览器验收：真实余额/今日花费/媒体库缩略图/详情里播放；界面核价 4 点（20 秒、无假任务）；生成后 3 秒内撤回不提交、不扣点
- [x] 详情里的真实操作：延长（零扣点核价 4 点已验证，未真实提交）、末帧当首帧与按 F 抓帧（本地 ffmpeg）、超分（1080p 不可用时自动改用 Flow 提供的最高免费档；实测 360p 成片只能到 720p，50 秒、0 点）
- [x] 超分文件进媒体库：按「<原媒体ID>_<清晰度>」扫描 gflow 下载目录（三层以内），挂在原片后面；详情标出原片、显示超分命令；浏览器验收 720p 版本 1280×720 可播放
- [x] Colab 放大到 1080p：远程 Real-ESRGAN 脚本（本机模拟模式 1920×1080 带声音已验证）、开机-上传-放大-下载-必定关机、详情按钮、状态查询；101 项测试
- [ ] Colab 授权（用户在终端运行 colab usage）后，真实跑一次并记录用时与算力消耗
- [ ] 项目分组、首帧核对滑块、分镜一键串联接真实执行
- [ ] 打包为 Mac 应用（Tauri）
