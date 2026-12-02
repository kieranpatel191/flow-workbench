/* Flow 工作台 · 真实数据层
 * 设计稿（index.html）里的交互全部保留；这里把演示数据换成后端接口与实时事件。
 * 后端：studio serve（同源）。接口见 backend/src/studio/api.py。
 */
(function () {
  if (DEMO) return;

  // ---------- 小工具 ----------
  // 在桌面应用里：外壳注入的标记，或 Tauri 的通道（Windows 上标记可能晚一步才加上）
  const inApp = () => document.documentElement.classList.contains("in-app") || !!window.__TAURI_INTERNALS__;
  async function call(url, opt) {
    const r = await fetch(url, opt);
    const body = await r.json().catch(() => ({}));
    if (!r.ok) { const e = new Error(body.detail || r.statusText); e.status = r.status; e.body = body; throw e; }
    return body;
  }
  const post = (u, b) => call(u, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(b || {}) });
  const put = (u, b) => call(u, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(b || {}) });
  const hashSeed = s => { let h = 0; for (const c of String(s)) h = (h * 31 + c.charCodeAt(0)) | 0; return Math.abs(h) % 997; };
  const ZH = { queued: "排队", preparing: "准备", submitted: "已提交", generating: "生成中", done: "完成", failed: "失败", cancelled: "已取消", unknown: "结果不明" };

  // ---------- 状态机：只画 gflow 真实提供的阶段 ----------
  NODES.splice(0, NODES.length,
    ["排队", "pending"], ["准备", "processing · 占用账号、启动浏览器、核价"], ["提交", "submit_attempted"], ["生成中", "remote_started"], ["完成", "completed"]);
  const L_SUBMIT = 2, L_GEN = 3, L_DONE = 4;
  const STAGE_I = { queued: 0, preparing: 1, submitted: 2, generating: 3, done: 4 };
  const EXPECT_S = { video: 70, image: 25 };   // 生成中的预估时长，只用来画进度环，会标注「估计」

  BR.rejected = { c: "bad", t: "", i: '<circle cx="8" cy="8" r="6"/><path d="M4 12L12 4"/>' };
  BR.failed = { c: "bad", t: "", i: '<circle cx="8" cy="8" r="6"/><path d="M8 5v3.5M8 11v.01"/>' };
  BR.cancelled = { c: "info", t: "提交前取消，没有扣点。", i: '<path d="M4 7l-2 2 2 2M2 9h8a4 4 0 0 0 0-8"/>' };

  tcHTML = function (t) {
    return `<button class="tc-h" aria-expanded="${openId === t.id}"><span class="src ${t.src}">${SRCI[t.src]}</span><span class="t">${esc(t.label)}</span><span class="c">${t.creditsShow}</span><span class="s"></span><span class="mode">${t.headed ? "弹出 Chrome" : "后台"}</span><div class="dots">${NODES.map(() => "<i></i>").join("")}</div></button>
 <div class="tc-b"><div>${t.pending ? `<div class="undo-pill"><svg viewBox="0 0 18 18"><circle cx="9" cy="9" r="7" stroke-dashoffset="0"/></svg><span class="ul">3 秒后进入队列</span><button>撤回 ⌘Z</button></div>` : ""}
 <div class="sm"><div class="rail"></div><div class="rail-f"></div><div class="comet"></div><div class="zone">提交前 · 随时可撤回 · 不扣点</div>
 ${NODES.map((n, i) => `${i === L_SUBMIT ? '<div class="line"><span class="coin"></span>扣点线 · 之后无法取消</div>' : ""}<div class="nd" data-i="${i}"><span class="dot"><svg viewBox="0 0 10 10"><path d="M2 5.2l2 2 4-4.4"/></svg></span><span class="lb"><b>${n[0]}</b><code>${n[1]}</code></span><span class="tm"></span>${i === L_GEN ? '<svg class="ring" viewBox="0 0 26 26"><circle cx="13" cy="13" r="11.5" stroke-dashoffset="72"/></svg>' : ""}</div>`).join("")}
 </div>${t.cmd ? `<div class="tc-foot"><span class="minicode" style="flex:1;min-width:0">${esc(t.cmd)}</span></div>` : ""}</div></div>`;
  };

  const _paint = paint;
  paint = function (t) {
    if (!t.live) return _paint(t);
    if (t.onTick) t.onTick();   // 分镜靠它更新镜头卡片的进度条
    const el = $(`#feed [data-id="${t.id}"]`); if (!el) return;
    const ci = t.end ? null : t.pending ? null : (STAGE_I[t.stage] ?? 0);
    const reached = t.reached ?? 0;
    const dots = [...el.querySelectorAll(".dots i")];
    dots.forEach((d, i) => { d.className = (t.end === "done" || i < (ci ?? reached + 1)) && i !== ci ? "d" : (i === ci ? "n" : ""); });
    if (t.end && t.end !== "done" && t.end !== "undo") dots[t.failAt ?? 0].className = t.end === "cancelled" ? "w" : "f";
    const S = el.querySelector(".tc-h .s"); S.className = "s";
    if (t.pending) S.textContent = `${t.pendLeft} 秒后进入队列`;
    else if (t.end === "done") { S.textContent = t.sec ? `完成 · 用时 ${fmtSec(t.sec)}` : "完成"; S.classList.add("okc"); }
    else if (t.end === "undo") { S.textContent = "已撤回 · 未扣点"; S.classList.add("okc"); }
    else if (t.end === "rejected") { S.textContent = "没有提交 · 未扣点"; S.classList.add("badc"); }
    else if (t.end) { S.textContent = `${ZH[t.end] || t.end}${t.why ? " · " + t.why : ""}${t.spent === false ? " · 未扣点" : t.spent ? " · 可能已扣点" : ""}`; S.classList.add(t.end === "cancelled" ? "warnc" : "badc"); }
    else if (t.approval) { S.textContent = "等你批准"; S.classList.add("warnc"); }
    else if (t.waiting) { S.textContent = `节奏控制 · 还要等 ${t.waiting} 秒`; S.classList.add("warnc"); }
    else {
      const left = typeof etaLeft === "function" ? etaLeft(t) : null;
      S.textContent = t.step ? `${t.step} · ${t.sec} 秒` : `${ZH[t.stage] || "排队"}${left != null ? ` · 约 ${fmtSec(left)}后完成` : ""} · 已 ${t.sec} 秒`;
    }
    if (!el.classList.contains("open")) return;
    const nds = [...el.querySelectorAll(".nd")], sm = el.querySelector(".sm");
    nds.forEach((nd, i) => {
      const was = nd.classList.contains("done");
      nd.classList.remove("now", "fail", "warnn", "skip");
      const isDone = t.end === "done" ? true : (ci != null ? i < ci : i <= reached && !t.end) || (t.end && i < (t.failAt ?? 0));
      nd.classList.toggle("done", isDone);
      if (isDone && !was) { nd.classList.remove("pop"); void nd.offsetWidth; nd.classList.add("pop"); }
      if (ci === i) nd.classList.add("now");
      nd.querySelector(".tm").textContent = t.stamps?.[i] || "";
      const r = nd.querySelector(".ring circle"); if (r) r.style.strokeDashoffset = ci === L_GEN ? 72 * (1 - t.prog) : (isDone ? 0 : 72);
    });
    if (t.end && t.end !== "done" && t.end !== "undo") nds[t.failAt ?? 0].classList.add(t.end === "cancelled" ? "warnn" : "fail");
    const notes = [...(t.notes || [])];
    if (t.waitNote) notes.push({ at: 0, c: "warn", text: t.waitNote, wait: true });
    const bk = notes.map(n => n.c + n.at + n.text.length).join();
    if (sm._bk !== bk) {
      sm._bk = bk; sm.querySelectorAll(".br").forEach(b => b.remove());
      notes.forEach(n => { const d = document.createElement("div"); d.className = "br " + n.c; d.innerHTML = `<svg viewBox="0 0 16 16">${n.wait ? '<circle cx="8" cy="8" r="6"/><path d="M8 5v3.5l2 1.2"/>' : (BR[n.k] || BR.failed).i}</svg><span></span>`; d.querySelector("span").textContent = n.text; nds[n.at].after(d); });
    }
    const smR = sm.getBoundingClientRect(), top = n => nds[n].getBoundingClientRect().top - smR.top + nds[n].offsetHeight / 2;
    const rail = sm.querySelector(".rail"), rf = sm.querySelector(".rail-f"), cm = sm.querySelector(".comet");
    rail.style.top = top(0) + "px"; rail.style.height = (top(L_DONE) - top(0)) + "px"; rf.style.top = top(0) + "px";
    const reach = t.end === "done" ? L_DONE : (ci ?? t.failAt ?? reached);
    rf.style.height = Math.max(0, top(reach) - top(0)) + "px";
    rf.style.background = t.end && t.end !== "done" && t.end !== "undo" ? "var(--bad)" : "var(--ok)";
    if (ci != null && !t.end) { cm.classList.remove("stop"); cm.style.top = (top(ci) - 6) + "px"; } else cm.classList.add("stop");
  };

  // 让「生成中」的进度环按时间估计走（gflow 不报百分比）
  setInterval(() => tasks.forEach(t => {
    if (t.live && !t.end && t.stage === "generating") { t.genSec = (t.genSec || 0) + 1; const est = typeof etaTotal === "function" ? etaTotal(t) : (EXPECT_S[t.kindGroup] || 60); t.prog = Math.min(0.95, t.sec / est); }
  }), 1000);

  // ---------- 任务卡：来自工作台的请求 + gflow 数据库里的任务 ----------
  const byJob = new Map(), byTask = new Map();
  function liveTask(o) {
    const t = Object.assign({ live: true, hist: [], steps: NODES.map((_, n) => ({ n })), pos: 0, branches: [], notes: [], stamps: {}, sec: 0, prog: 0, reached: 0, headed: false }, o);
    t.id = o.id || ("x" + Math.random().toString(36).slice(2, 8));
    tasks.unshift(t); renderFeed(t.id); return t;
  }
  function setStage(t, stage, extra) {
    if (!t) return;
    if (extra?.step) t.step = extra.step;
    if (extra?.media_ids?.length) t.mediaIds = extra.media_ids;   // 分镜靠它找到这一镜的成片
    const prev = t.stage; t.stage = stage;
    if (stage === "done" && extra?.step && prev !== "done") t.notes.push({ at: L_DONE, c: "ok", k: "cancelled", text: "完成：" + extra.step });
    const i = STAGE_I[stage];
    if (i != null) { t.reached = Math.max(t.reached, i); t.pos = i; if (!t.stamps[i]) t.stamps[i] = t.sec + "s"; }
    if (["done", "failed", "unknown", "cancelled"].includes(stage)) {
      t.end = stage; t.failAt = stage === "done" ? undefined : t.reached;
      if (extra?.may_have_spent !== undefined) t.spent = extra.may_have_spent;
      if (stage !== "done" && prev !== stage) {
        const ex = stage === "cancelled" ? null : explain(extra?.error, t, stage, extra?.may_have_spent);
        if (ex) t.why = ex.short;
        const raw = extra?.error?.detail || extra?.error?.type || "";
        t.notes.push({ at: t.reached, c: stage === "cancelled" ? "info" : "bad", k: stage === "cancelled" ? "cancelled" : "failed",
          text: stage === "cancelled" ? "提交前取消，没有扣点。" : `${ex.text}${extra?.may_have_spent === false ? " 没有扣点。" : extra?.may_have_spent ? " 可能已扣点，不会自动重新提交。" : ""}${raw ? `（原文：${String(raw).slice(0, 120)}）` : ""}` });
        if (ex) addFixBar(t, ex.acts);
      }
      if (stage === "done" && prev && prev !== "done") { onDone(t); }   // 只在亲眼看到完成时才飞入、震动
    }
    if (prev !== stage) log(t.src, `#${shortId(t)} ${ZH[prev] || "新任务"} → ${ZH[stage] || stage}`, stage === "done" ? "ok" : ["failed", "unknown"].includes(stage) ? "bad" : "");
    t.pending = false; paint(t); feedSummary(); renderMini();
  }
  const shortId = t => (t.taskId || t.id).slice(0, 6);
  const kindLabel = k => ({ t2v: "文生视频", i2v: "图生视频", r2v: "参考图生视频", t2i: "生图", i2i: "以图生图", extend: "延长", edit: "改视频", upscale: "超分", video: "视频", image: "生图" }[k] || k);

  function fromTaskView(tv, isNew, fromHistory) {
    let t = byTask.get(tv.id);
    if (!t) {
      if (tv.source === "app" && !fromHistory) return;       // 工作台自己的新请求由 job 事件建卡；打开页面时的历史照常列出
      const group = ["t2i", "i2i"].includes(tv.kind) ? "image" : "video";
      t = liveTask({ src: tv.source, label: `${kindLabel(tv.kind)}${tv.prompt_preview ? " · " + tv.prompt_preview.slice(0, 14) : ""}`, creditsShow: "—", taskId: tv.id, kindGroup: group,
        cmd: tv.source === "term" ? `终端：gflow ${tv.kind} …` : `MCP：gflow_generate_${group}(mode="${tv.kind}")` });
      byTask.set(tv.id, t);
      if (isNew) log(tv.source, `#${shortId(t)} 新任务：${kindLabel(tv.kind)}`);
    }
    setStage(t, tv.stage, tv);
    if (fromHistory && tv.stage === "done") addNextShot(t);   // 历史里完成的视频也能直接接着拍
  }

  async function onDone(t) {
    t.sec = t.sec || 0;
    if (typeof recordDuration === "function") recordDuration(t);
    await loadMedia(true);
    if (typeof addNextShot === "function") addNextShot(t);
    const card = $(`#feed [data-id="${t.id}"] .src`), tile = $("#wall .tile");
    if (card && tile && tile._it) flyIn(card, tile, tile._it.seed);
    if (card) { const r = card.getBoundingClientRect(); haptic(r.left + r.width / 2, r.top + r.height / 2, "任务完成"); }
    refreshState(); loadCredits(true);
  }

  // 「等价命令」里用真实的首帧、尾帧路径（设计稿里是占位路径）
  const _renderMirror = renderMirror;
  renderMirror = function () {
    _renderMirror();
    const a = $("#wA")?._it?.path, b = st.wB?.path, m = $("#mirror");
    if (!m) return;
    let h = m.innerHTML;
    if (a) h = h.split("~/flow/首帧.png").join(esc(a)).split("~/flow/参考1.png").join(esc(a));
    if (b) h = h.split("~/flow/尾帧.png").join(esc(b));
    m.innerHTML = h;
  };

  // 延长没有价目表：没核价前不显示生成的预估价
  const _renderCost = renderCost;
  renderCost = function () {
    _renderCost();
    if (typeof extendCtx !== "undefined" && extendCtx && st.quoted == null) {
      $("#costBig").textContent = "—"; $("#costTag").innerHTML = '<span class="tag est">延长要先核价</span>';
    }
  };

  // ---------- 延长：创作卡进入「接着拍」状态 ----------
  let extendCtx = null;
  function setExtend(it) {
    extendCtx = it;
    $("#extChip")?.remove();
    if (!it) { $("#prompt").placeholder = "描述画面。按 / 随时回到这里"; sync(); return; }
    const c = document.createElement("button"); c.id = "extChip"; c.className = "chip"; c.setAttribute("aria-pressed", "true");
    c.innerHTML = `<i style="background:var(--accent)"></i>延长：${esc(it.t.slice(0, 12))} <span aria-hidden="true">✕</span>`; c.title = "点一下取消延长";
    c.onclick = () => setExtend(null);
    $(".comp-top").insertBefore(c, $("#modeHint"));
    $("#modeHint").textContent = "写接下来发生什么；3–10 秒；先核价";
    $("#prompt").value = ""; $("#prompt").placeholder = "接下来发生什么？例如：狐狸转身走进林子，镜头跟上";
    st.dur = Math.min(10, Math.max(3, st.dur)); st.quoted = null; renderCost(); $("#prompt").focus();
  }

  // 工作台发起：覆盖设计稿的 submit / undo
  function buildArgs() {
    const img = st.mode === "t2i", m = mm();
    const prompt = $("#prompt").value.trim();
    if (!prompt) throw new Error("先写一句提示词");
    if (extendCtx) return { kind: "extend", args: { source: extendCtx.flowId, prompt, duration: Math.min(10, Math.max(3, st.dur)), aspect: st.ar } };
    if (img) return { kind: "image", args: { prompt, model: st.imodel, aspect: st.ar, count: st.n } };
    const args = { prompt, mode: st.mode, aspect: st.ar, model: st.model, duration: st.dur, count: st.n, max_credits: st.cap };
    if (m.res) args.resolution = st.res;
    const a = $("#wA")._it, b = st.wB;
    if (st.mode === "i2v") { if (!a?.path) throw new Error("图生视频要一张首帧：从作品里拖一张进来"); args.initial_frame = a.path; if (b?.path) args.end_frame = b.path; }
    // 角色：视频里还不支持 @名字（上游：exit 29），改成参考图生视频并传角色 ID；提示词里去掉 @
    const known = (typeof characters !== "undefined" ? characters : []).filter(c => c.id && c.name && prompt.includes("@" + c.name));
    if (known.length) {
      args.mode = "r2v";
      args.reference_entities = known.map(c => c.id);
      args.reference_entity_names = known.map(c => c.name);
      args.prompt = known.reduce((p, c) => p.split("@" + c.name).join(c.name), prompt);
      delete args.initial_frame; delete args.end_frame;
      if (a?.path) args.reference_images = [a.path];
      if (args.resolution && st.model !== "omni-1.2-flash") delete args.resolution;
      return { kind: "video", args };
    }
    if (st.mode === "r2v") { if (!a?.path) throw new Error("参考图生视频要至少一张参考图"); args.reference_images = [a.path]; }
    return { kind: "video", args };
  }
  submit = async function () {
    let req; try { req = buildArgs(); } catch (e) { return toast(e.message); }
    const c = st.mode === "t2i" ? 0 : (st.quoted ?? (extendCtx ? null : cost()));
    if (c != null && c > st.cap) { toast(`预计 ${c} 点，超过上限 ${st.cap} 点。调高上限或降低规格`); openFold("#fQ"); return; }
    const label = extendCtx ? `延长 · ${extendCtx.t.slice(0, 10)}` : `${kindLabel(st.mode)} × ${st.n}`;
    const cmd = extendCtx ? `gflow video extend ${extendCtx.flowId} "${req.args.prompt.slice(0, 24)}…" --duration ${req.args.duration}` : $("#mirror").innerText.split("\n# 出片后")[0].replace(/\s+/g, " ").trim();
    await startJob(req, label, c, cmd);
    if (extendCtx) setExtend(null);
  };
  async function startJob(req, label, c, cmd) {
    if (window.FS?.needLogin?.()) return null;
    try {
      const job = await post("/api/generate", { ...req, credits_est: c });
      if (req.args?.prompt) pushHistory(req.args.prompt);
      const t = liveTask({ id: "j" + job.id, src: "app", label, creditsShow: c == null ? "待核价" : c ? c + " 点" : "0 点", pending: true, pendLeft: 3, jobId: job.id,
        kindGroup: req.kind === "image" ? "image" : req.kind === "upscale" ? "upscale" : "video", res: req.args?.resolution || "", cmd, req, costEst: c });
      byJob.set(job.id, t); openId = t.id; showR(true); if (!window.FS?.keepPane) setRP("act"); renderFeed(); pendingT = t;
      window.FS?.onJob?.(t);   // 导演助手：卡片上跟进这条任务的进度
      const ring = $(`#feed [data-id="${t.id}"] .undo-pill circle`); requestAnimationFrame(() => { if (ring) ring.style.strokeDashoffset = "44"; });
      t.timer = setInterval(() => { t.pendLeft = Math.max(0, t.pendLeft - 1); const ul = $(`#feed [data-id="${t.id}"] .ul`); if (ul) ul.textContent = t.pendLeft + " 秒后进入队列"; paint(t); if (!t.pendLeft) clearInterval(t.timer); }, 1000);
      log("app", `#${job.id.slice(0, 6)} 已排定，3 秒后进入队列（⌘Z 撤回）`);
      return t;
    } catch (e) { toast("没有提交：" + e.message); return null; }
  };
  $("#go").onclick = () => submit();
  undo = async function (t) {
    t = t || pendingT;
    if (!t || !t.pending) { if (lastTrashed?.length) { const l = lastTrashed; lastTrashed = null; return restoreItems(l); } return toast("没有可撤回的任务"); }
    try { await post(`/api/jobs/${t.jobId}/undo`); } catch (e) { return toast("已经过了撤回时间"); }
    clearInterval(t.timer); t.pending = false; t.end = "undo"; t.failAt = 0; t.notes.push({ at: 0, c: "info", k: "cancelled", text: "你撤回了，任务没有进入 Flow，没有扣点。" });
    $(`#feed [data-id="${t.id}"] .undo-pill`)?.remove(); pendingT = null; paint(t); feedSummary(); toast("已撤回，没有扣点");
  };

  // 核价：零扣点（后端用 --max-credits 0 读 Flow 报价）
  $("#quote").onclick = async () => {
    if (st.mode === "t2i") return toast("生图不扣积分，不用核价");
    let req; try { req = buildArgs(); } catch (e) { return toast(e.message); }
    const q = $("#quote"); q.classList.add("busy"); log("app", "核价：读取 Flow 页面上的报价（不提交、不扣点）");
    try {
      const r = await post("/api/quote", req.kind === "extend" ? { kind: "video", args: { ...req.args, mode: "extend" } } : req);
      if (r.credits == null) { toast("没读到报价：" + (r.error?.detail || "稍后再试")); log("app", "核价失败", "bad"); }
      else { st.quoted = r.credits; renderCost(); renderSumQ(); toast(`Flow 报价 ${r.credits} 点${r.source === "cache" ? "（10 分钟内的同款报价）" : ""}`); log("app", `核价结果 ${r.credits} 点`, "ok"); }
    } catch (e) { toast("核价接口不可用：" + e.message); }
    q.classList.remove("busy");
  };

  // 批准：后端要求批准时，落下表单，按住批准 / 拒绝
  function askLive(t, reasons, credits) {
    t.approval = true; paint(t);
    const decide = async ok => {
      try { await post(`/api/jobs/${t.jobId}/decision?approve=${ok}`); t.approval = false; addFixBar(t, []); paint(t); }
      catch (e) { toast(e.message); }
    };
    approveOwn(credits ?? 0, (reasons || []).join("；") || "按你的设置需要批准", () => decide(true));
    // 弹窗里写清是谁要花：工作台自己，还是 Agent
    const who = $("#sheet .who");
    if (who) {
      who.querySelector(".src").className = `src ${t.src}`; who.querySelector(".src").innerHTML = SRCI[t.src] || SRCI.app;
      who.querySelector(":scope > div > span").textContent = `${t.src === "mcp" ? "Agent（MCP）" : "工作台"} · ${(t.prompt || t.label || "").slice(0, 24)}`;
    }
    const deny = $("#deny"); if (deny) deny.onclick = () => { $("#sheetWrap").classList.remove("on"); decide(false); };
    // 按 Esc 关掉弹窗也不会丢：卡片上留着「批准 / 拒绝」
    addFixBar(t, [{ l: "查看并批准", f: () => askLive(t, reasons, credits) }, { l: "拒绝", f: () => decide(false) }]);
  }

  // ---------- 实时事件 ----------
  function connect() {
    const es = new EventSource("/api/events");
    const on = (type, fn) => es.addEventListener(type, e => { try { fn(JSON.parse(e.data)); } catch (err) { console.error(type, err); } });
    on("job.scheduled", ev => {
      let t = byJob.get(ev.task_id);
      // Agent 经 studio mcp 发起的请求：工作台里没有对应的卡片，在这里建一张
      if (!t && ev.data.source === "mcp") {
        const c = ev.data.credits_est;
        t = liveTask({ id: "j" + ev.task_id, src: "mcp", label: `Agent · ${kindLabel(ev.data.kind)}${ev.data.label ? " · " + ev.data.label.slice(0, 14) : ""}`,
          prompt: ev.data.label, creditsShow: c == null ? "待核价" : c + " 点", jobId: ev.task_id, kindGroup: ev.data.kind === "image" ? "image" : "video",
          cmd: `studio mcp · flow_generate_${ev.data.kind === "image" ? "image" : "video"}` });
        byJob.set(ev.task_id, t); log("mcp", `#${ev.task_id.slice(0, 6)} Agent 发起：${kindLabel(ev.data.kind)}${c != null ? `，约 ${c} 点` : ""}`);
      }
      if (t) t.pendLeft = Math.max(0, Math.round(ev.data.undo_until - Date.now() / 1000));
    });
    on("job.undone", ev => { const t = byJob.get(ev.task_id); if (t && !t.end) { t.end = "undo"; t.failAt = 0; paint(t); } });
    on("pace.wait", ev => { const t = byJob.get(ev.task_id); if (!t) return; t.pending = false; t.waiting = ev.data.wait_s; t.waitNote = ev.data.reason; paint(t); renderMini(); });
    on("spend.approval", ev => { const t = byJob.get(ev.task_id); if (!t) return; t.pending = false; askLive(t, ev.data.reasons, ev.data.credits); });
    on("job.rejected", ev => { const t = byJob.get(ev.task_id); if (!t) return; t.pending = false; t.end = "rejected"; t.failAt = 0; t.approval = false; t.notes.push({ at: 0, c: "bad", k: "rejected", text: (ev.data.reasons || []).join("；") + "。没有扣点。" });
      const rs = (ev.data.reasons || []).join(""); if (!/拒绝/.test(rs)) addFixBar(t, [{ l: "打开积分设置", f: () => prefsOpen("credit") }, ...(t.req ? [{ l: "调好后再来一次", f: () => retryCard(t) }] : [])]); paint(t); feedSummary(); log("app", `#${ev.task_id.slice(0, 6)} 没有提交：${(ev.data.reasons || []).join("；")}`, "bad"); });
    on("job.error", ev => { const t = byJob.get(ev.task_id); if (!t) return; t.pending = false; t.end = "failed"; t.failAt = 0; t.why = "没交给 gflow"; t.notes.push({ at: 0, c: "bad", k: "failed", text: "工作台没能把任务交给 gflow（引擎没启动或刚重启），没有扣点：" + String(ev.data.error).slice(0, 160) }); addFixBar(t, t.req ? [{ l: "再来一次", f: () => retryCard(t) }] : []); paint(t); log("app", "交给 gflow 时出错", "bad"); });
    on("job.retry", ev => {
      const old = byJob.get(ev.data.retry_of); if (!old) return;
      const t = liveTask({ id: "j" + ev.task_id, src: "app", label: old.label.replace(/（重试）$/, "") + "（重试）", creditsShow: old.creditsShow,
        jobId: ev.task_id, kindGroup: old.kindGroup, cmd: old.cmd, req: old.req, costEst: old.costEst, res: old.res });
      byJob.set(ev.task_id, t); old.retriedBy = t; old.notes.push({ at: old.reached || 0, c: "info", k: "cancelled", text: ev.data.reason });
      paint(old); log("app", `#${ev.data.retry_of.slice(0, 6)} ${ev.data.reason}`, "warn");
    });
    on("job.dispatched", ev => { const t = byJob.get(ev.task_id); if (!t) return;
      // 数据库里可能先看到这条任务（当时还没标成工作台发起，被当成 MCP 建了一张卡）：去掉那张重复的
      const dup = byTask.get(ev.data.task_id); if (dup && dup !== t) { const i = tasks.indexOf(dup); if (i >= 0) tasks.splice(i, 1); $(`#feed [data-id="${dup.id}"]`)?.remove(); } t.taskId = ev.data.task_id; t.waiting = 0; t.waitNote = null; byTask.set(ev.data.task_id, t); setStage(t, "queued"); log("app", `#${ev.task_id.slice(0, 6)} 已交给 gflow`); });
    const taskEv = isNew => ev => { const tv = ev.data.task; if (tv) fromTaskView(tv, isNew); };
    on("task.created", taskEv(true)); on("task.stage", taskEv(false)); on("task.updated", taskEv(false));
    on("pace.cooldown", () => refreshState());
    on("engine.status", ev => { if (ev.data.settings_changed) loadSettings(); });
    on("auth.status", ev => window.FS?.setAuth?.(ev.data));
    on("credits.changed", () => loadCredits(true));
    es.onopen = () => { $(".offline")?.remove(); };
    es.onerror = () => { if (!$(".offline")) { const d = document.createElement("div"); d.className = "offline"; d.textContent = "和后端的连接断了，正在重连…"; win.append(d); } };
  }

  // ---------- 侧栏：节奏、预算、余额 ----------
  let S = null;
  govRender = function () {
    if (!S) return; const p = S.pace, s = p.settings, tier = s.tiers[s.tier], n = p.heat;
    $("#heatTxt").textContent = `${n} / ${tier.max_per_10min} 次`; $("#heatFill").style.width = Math.min(100, n / 14 * 100) + "%";
    $("#heatFill").style.background = n >= tier.max_per_10min ? "var(--bad)" : n >= tier.max_per_10min * .7 ? "var(--warn)" : "var(--ok)";
    $("#heatTick").style.left = (tier.max_per_10min / 14 * 100) + "%";
    const nx = p.next, ns = $("#nextSlot"); ns.classList.toggle("wait", !nx.ok); ns.querySelector("span").textContent = nx.ok ? "现在可以提交" : `下一次可提交：${nx.wait_s} 秒后`;
    $("#paceTxt").textContent = `每次提交间隔至少 ${tier.min_gap_s} 秒，10 分钟最多 ${tier.max_per_10min} 次`;
    const c = $("#cool"); c.classList.toggle("on", !!nx.cooling); if (nx.cooling) $("#coolT").textContent = `${Math.floor(nx.wait_s / 60)}:${String(nx.wait_s % 60).padStart(2, "0")}`;
    const sg = $("#paceSeg"); sg.querySelectorAll("button").forEach(b => b.classList.toggle("on", b.dataset.v === s.tier)); sg._place && sg._place();
  };
  budRender = function () {
    if (!S) return; const b = S.budget, bs = b.settings;
    $("#todayTxt").textContent = `${nf(b.today)} / ${nf(bs.daily_cap)}`;
    const p = Math.min(100, b.today / Math.max(1, bs.daily_cap) * 100); $("#todayFill").style.width = p + "%"; $("#todayFill").style.background = p >= 100 ? "var(--bad)" : p >= 80 ? "var(--warn)" : "var(--accent)";
    $("#usedSide").textContent = nf(b.month); $("#monthCap").textContent = nf(bs.monthly_cap);
    $("#gateSw").setAttribute("aria-checked", bs.agent_spend_allowed); $("#gateTxt").textContent = bs.agent_spend_allowed ? `MCP 单次超过 ${bs.approve_over} 点要你批准` : "已关闭：Agent 只能生图和查询";
    BUD.today = b.today; renderGauge();
  };
  function syncLocalFromServer() {
    const s = S.pace.settings, b = S.budget.settings;
    GOV.mode = s.tier; GOV.coolMin = s.cooldown_min; GOV.coolMode = s.cooldown_mode === "downgrade" ? "safe" : "queue"; GOV.doubleOnRepeat = s.double_on_repeat;
    for (const [k, v] of Object.entries(s.tiers)) GOV.modes[k] = { n: v.name, gap: v.min_gap_s, max: v.max_per_10min };
    Object.assign(BUD, { daily: b.daily_cap, approve: b.approve_over, monthly: b.monthly_cap, over: b.over_daily, applyApp: b.apply_to_app, warnTerm: b.warn_terminal, today: S.budget.today });
    plan = b.plan; agentGate = b.agent_spend_allowed;
  }
  async function refreshState() {
    try {
      const prevBud = JSON.stringify(S?.budget);
      S = await call("/api/state"); syncLocalFromServer(); govRender(); budRender(); $(".offline")?.remove();
      if (JSON.stringify(S.budget) !== prevBud) renderCost();   // 额度变了，费用旁的提醒跟着变
      if (S.auth) window.FS?.setAuth?.(S.auth); else window.FS?.renderConn?.();
    }
    catch (e) { /* 断线提示由事件流负责 */ }
  }
  // 余额：读不到（引擎刚启动、Flow 页面忙）就隔一会儿再读，直到读到为止
  let credRetry = null, credTries = 0;
  async function loadCredits(refresh) {
    clearTimeout(credRetry);
    // 没登录时不读余额（读也读不到，还会让 gflow 白白启动浏览器）；登录成功后会自动再读
    if (window.FS?.needsLogin?.()) { $("#bal").textContent = "登录后显示"; $("#balTop").textContent = "—"; return; }
    let ok = false;
    try { const r = await call(`/api/credits?refresh=${!!refresh}`); if (r.credits != null) { ok = true; credTries = 0; balance = r.credits; $("#bal").textContent = nf(r.credits); $("#balTop").textContent = nf(r.credits); }
      else if (/auth-required|no-profile|auth|login/.test(r.error?.type || "")) { ok = true; $("#bal").textContent = "登录后显示"; $("#balTop").textContent = "—"; } } catch (e) {}
    if (!ok) credRetry = setTimeout(() => loadCredits(false), [5, 15, 30, 60][Math.min(credTries++, 3)] * 1000);
  }
  // 定时刷新余额：15 分钟一次，页面在后台时不读（每读一次 gflow 可能要开一次浏览器；任务结束后另会刷新）
  setInterval(() => { if (!document.hidden) loadCredits(false); }, 15 * 60 * 1000);
  async function loadSettings() { await refreshState(); }

  // 设置窗口：关闭时把改动写回后端
  async function pushSettings() {
    if (!S) return;
    const tiers = {}; for (const [k, v] of Object.entries(GOV.modes)) tiers[k] = { name: v.n, min_gap_s: v.gap, max_per_10min: v.max };
    const pace = { tier: GOV.mode, tiers, cooldown_min: GOV.coolMin, cooldown_mode: GOV.coolMode === "safe" ? "downgrade" : "queue", double_on_repeat: GOV.doubleOnRepeat };
    const budget = { plan, daily_cap: BUD.daily, over_daily: BUD.over, approve_over: BUD.approve, apply_to_app: BUD.applyApp, warn_terminal: BUD.warnTerm, monthly_cap: BUD.monthly, agent_spend_allowed: agentGate };
    try { await put("/api/settings/pace", pace); await put("/api/settings/budget", budget); log("app", "设置已保存", "ok"); }
    catch (e) { toast("设置没保存：" + e.message); }
    refreshState();
  }
  // 设置里的节奏建议：用后端按真实提交与被拒记录算出来的（设计稿里是示例数据）
  suggestion = function () {
    const g = S?.pace?.suggestion; if (!g) return { m: "std", t: "建议保持「标准」，被拒后冷却 30 分钟", r: "还没读到后端数据。", cool: 30 };
    const name = (GOV.modes[g.tier] || {}).n || g.tier;
    return { m: g.tier, t: `建议${g.tier === GOV.mode ? "保持" : "切到"}「${name}」，被拒后冷却 ${g.cooldown_min} 分钟`, r: g.reason, cool: g.cooldown_min };
  };
  const _close = prefsClose; prefsClose = function () { _close(); pushSettings(); };
  $("#pfClose").onclick = () => prefsClose();
  $("#prefsWrap").addEventListener("click", e => { if (e.target.id === "prefsWrap") pushSettings(); });
  const _open = prefsOpen; prefsOpen = async function (tab) { await refreshState(); _open(tab); };
  $("#tPrefs").onclick = () => prefsOpen(); $("#paceMore").onclick = () => prefsOpen("pace"); $("#budMore").onclick = () => prefsOpen("credit");
  // 侧栏的档位切换、Agent 开关、结束冷却：直接写后端
  (function () {
    const old = $("#paceSeg"), seg = old.cloneNode(true); old.replaceWith(seg);
    segInit(seg, async v => { GOV.mode = v; await pushSettings(); toast(`节奏已切到「${GOV.modes[v].n}」`); });
    const sw = $("#gateSw"), sw2 = sw.cloneNode(true); sw.replaceWith(sw2);
    sw2.onclick = async () => { agentGate = !agentGate; sw2.setAttribute("aria-checked", agentGate); await pushSettings(); toast(agentGate ? "已允许 Agent 花积分" : "已禁止 Agent 花积分"); };
    $("#coolSkip").onclick = async () => { try { await post("/api/pace/end-cooldown"); toast("已结束冷却"); refreshState(); } catch (e) { toast(e.message); } };
  })();

  // ---------- 媒体库 ----------
  const _tileEl = tileEl;
  tileEl = function (it, born) {
    const b = _tileEl(it, born);
    if (it.thumb) { const im = new Image(); im.className = "art thumb"; im.loading = "lazy"; im.alt = ""; im.src = it.thumb; im.onerror = () => im.remove(); b.querySelector(".art").replaceWith(im); }
    if (it.variant) {
      const v = document.createElement("span"); v.className = "vstack"; v.style.cssText = "left:6px;right:auto;background:var(--accent)"; v.textContent = it.variant.toUpperCase().replace("P", "p");
      b.append(v); b.setAttribute("aria-label", b.getAttribute("aria-label") + `，超分版本 ${it.variant}`);
    }
    return b;
  };
  const _renderDet = renderDet;
  renderDet = function (it) {
    _renderDet(it);
    if (!it.mediaId) return;
    const pv = $("#pv");
    if (it.d) { pv.outerHTML = `<video id="pv" src="/api/media/${it.mediaId}/file" poster="${it.thumb || ""}" controls playsinline preload="metadata" style="width:100%;aspect-ratio:16/9;border-radius:11px;background:#000"></video>`; }
    else if (it.thumb) { pv.querySelector(".art").outerHTML = `<img class="art" src="/api/media/${it.mediaId}/file" alt="" style="width:100%;height:100%;object-fit:cover">`; }
    $("#wipe")?.parentElement?.previousElementSibling?.remove(); $("#wipe")?.parentElement?.remove();   // 首帧核对要等第二段后半实现
    // 真实操作
    const act = k => $(`#det .act[data-a="${k}"]`);
    if (it.variant) {
      const parent = items.find(x => x.mediaId === it.parentId);
      $("#det .prov").innerHTML = `<span class="src app">${SRCI.app}</span>超分版本 ${esc(it.variant)} · 原片：${parent ? `<button class="more" id="toParent">${esc(parent.t)}</button>` : "已不在媒体库"}`;
      $("#toParent")?.addEventListener("click", () => { const tl = [...$$("#wall .tile")].find(x => x._it === parent); if (tl) { select(tl); tl.scrollIntoView({ block: "nearest", behavior: "smooth" }); } });
      const spec = $("#det .kv dd:nth-of-type(2)"); if (spec) spec.textContent = `${it.variant} · 约 ${it.d} 秒`;
      act("ext")?.remove(); act("up1080")?.remove();   // 延长、超分都针对 Flow 上的原片，超分出来的副本不适用
      const upCmd = `gflow video upscale ${parent?.flowId || "<原片媒体ID>"} --scale ${it.variant}`;
      const mc = $("#det .minicode"); if (mc) mc.textContent = upCmd;
      const cp = $("#copyDet"); if (cp) cp.onclick = () => { navigator.clipboard?.writeText(upCmd); toast("命令已复制"); };
    }
    if (act("ext")) { act("ext").querySelector("span").textContent = "接着拍 3–10 秒，先核价"; act("ext").onclick = () => setExtend(it); }
    act("up1080")?.remove();   // 不做超分：需要 720p 就直接生成 720p
    if (act("finder")) { act("finder").querySelector("span").textContent = it.path ? it.path.split("/").slice(-2).join("/") : "原文件"; act("finder").onclick = () => {
      if (!it.path) return toast("这条在本机没有文件");
      if (inApp()) { location.href = "flowstudio://reveal?path=" + encodeURIComponent(it.path); return; }   // Mac 应用：直接在访达里选中
      navigator.clipboard?.writeText(it.path); toast("文件路径已复制（在 Mac 应用里会直接在访达中显示）");
    }; }
    if (act("first")) act("first").onclick = () => setWell("a", it, null, act("first"));
    if (window.FSA && it.mediaId && !it.variant && !$("#det .ai-acts")) {
      const box = document.createElement("div"); box.className = "ai-acts";
      box.innerHTML = it.d
        ? `<button class="btn" data-x="review">✦ 让助手看片点评</button><button class="btn" data-x="next">✦ 写下一镜</button>`
        : `<button class="btn" data-x="i2v">✦ 用这张图写一镜</button>`;
      box.querySelectorAll("button").forEach(b => b.onclick = () => window.FSA[{ review: "review", next: "nextShot", i2v: "fromImage" }[b.dataset.x]](it));
      const anchor = $("#det .acts"); anchor ? anchor.after(box) : $("#det").append(box);
    }
  };
  async function loadMedia(born) {
    try {
      const list = await call("/api/media?limit=200");
      const known = new Set(items.map(i => i.mediaId));
      items = list.filter(m => m.exists).reverse().map(m => ({
        mediaId: m.id, flowId: m.variant ? null : m.media_id, variant: m.variant || null, parentId: m.parent_id || null, seed: hashSeed(m.id), t: m.prompt_preview ? m.prompt_preview.slice(0, 16) : (m.kind === "video" ? "视频" : "图片"),
        d: m.kind === "video" ? Math.max(1, Math.round(m.duration_s || 4)) : 0, src: (m.command || "").startsWith("worker") ? "mcp" : "term", proj: m.project_id || "none",
        p: m.prompt_preview || "", model: m.model || "—", res: m.kind === "video" ? "" : "图片", c: null, created: m.created_at, path: m.path, thumb: `/api/media/${m.id}/thumb?w=480`, born: born && !known.has(m.id), op: m.variant ? null : m.operation_id }));
      const byOp = {}; items.forEach(i => { if (i.op) (byOp[i.op] = byOp[i.op] || []).push(i); });
      Object.values(byOp).forEach(g => { if (g.length > 1) g.forEach((i, n) => { i.grp = "op:" + i.op; i.v = n + 1; }); });
      renderWall();
      $("#nAll").textContent = items.length;
    } catch (e) { if (e.status !== 404) toast("媒体库读不出来：" + e.message); }
  }
  // 首帧格子：记住拖进来的作品（带本地路径）
  // 首帧 / 尾帧：图片直接用原文件；视频在本地抓帧（「末帧」「@0:03.2」或拖进来时取第 0 秒）
  const _setWell = setWell;
  setWell = async function (k, it, label, from) {
    const well = k === "a" ? $("#wA") : $("#wB");
    if (!it || !it.mediaId) { _setWell(k, it, label, from); well._it = it; return; }
    let frame = { path: it.path, url: `/api/media/${it.mediaId}/file` };
    if (it.d) {
      const at = label === "末帧" ? "last" : (label && label.startsWith("@") ? String(parseFloat(label.slice(1).replace(/^0:0?/, ""))) : "0");
      try { frame = await post(`/api/media/${it.mediaId}/frame?at=${encodeURIComponent(at)}`); log("app", `已在本地抓帧（${at === "last" ? "末帧" : at + " 秒"}），不花积分`, "ok"); }
      catch (e) { return toast("抓帧失败：" + e.message); }
    }
    if (st.mode !== "i2v" && st.mode !== "r2v") setMode("i2v");
    const framed = { ...it, path: frame.path };
    well._it = framed;
    _setWell(k, it, label, from);
    // 设计稿的飞入动画约 0.65 秒后才把格子写好，要等它写完再换成抓到的帧，否则会被覆盖回原视频
    const finalize = () => {
      well._it = framed;
      const art = well.querySelector(".art"); if (art) art.outerHTML = `<img class="art" src="${frame.url}" alt="" style="width:100%;height:100%;object-fit:cover">`;
      if (k === "b") st.wB = framed;
      renderMirror();
    };
    if (from && !reduce) setTimeout(finalize, 720); else finalize();
  };

  // ---------- 打磨：正式界面只露出真能用的东西 ----------
  // 默认直接生成 720p（原生画质；不做超分）。出片后超分这一行收起，也不计入预估
  st.up = "none";
  st.res = "720p";
  $("#bal").textContent = "读取中"; $("#balTop").textContent = "—";   // 设计稿的占位余额不显示，等 Flow 的真实数
  st.n = 1;                                   // 默认出一条；要对比版本时再加
  $("#prompt").value = "";                    // 设计稿里的示例提示词不带进正式界面（↑ 可以翻出自己写过的）
  const _renderQ = renderQ;
  renderQ = function () { _renderQ(); $("#upSeg")?.closest(".rowf")?.remove(); renderSumQ(); };
  const _renderSumQ = renderSumQ;
  renderSumQ = function () { _renderSumQ(); const s = $("#sumQ"); if (s) s.innerHTML = s.innerHTML.replace(/出片后 [^·<]+· /, ""); };
  sync();   // 设计稿在本文件加载前已画过一次，按新规则重画
  // 侧栏：分镜、角色、收藏、项目、试装新版都还没接真实功能，先不显示
  ["#navStory"].forEach(sel => { const el = $(sel); if (el) el.hidden = true; });
  $$(".nv").forEach(n => { const t = n.textContent.trim(); if (/^(角色|收藏)/.test(t)) n.hidden = true; });
  $$(".grp").forEach(g => { if (g.querySelector(".nv[data-proj='p1']")) g.hidden = true; });
  const engUp = $("#engUp"); if (engUp) engUp.hidden = true;
  const demoBtn = $("#demoBtn"); if (demoBtn) demoBtn.hidden = true;
  const sbTitle = $(".sb-h h2"); if (sbTitle) sbTitle.textContent = "分镜";   // 设计稿里是示例片名   // 「演示分支」只在 ?demo 里有意义
  const engRow = $("#engVer")?.closest(".gate")?.querySelector("small"); if (engRow) engRow.textContent = "工作台正在使用";
  const lh = $(".logd .lh span"); if (lh) lh.innerHTML = "和终端里 <code>studio watch</code> 的输出一致";
  // 入口：按近期任务统计，不写死「在线」
  function renderSources() {
    const n = { term: 0, mcp: 0, app: 0 }; tasks.forEach(t => { if (t.live && n[t.src] != null) n[t.src]++; });
    const rows = $$(".nv .live"); const keys = ["term", "mcp", "mcp"];
    rows.forEach((el, i) => { const c = n[keys[i]]; el.classList.toggle("idle", !c); el.innerHTML = `<i></i>${c ? "近期 " + c + " 个" : "暂无"}`; });
    if (rows[2]) rows[2].closest(".nv").hidden = true;   // MCP 统计不分 Claude / Antigravity，合成一行
    const mcpRow = rows[1]?.closest(".nv"); if (mcpRow) mcpRow.childNodes.forEach(nd => { if (nd.nodeType === 3 && nd.textContent.trim()) nd.textContent = "Agent（MCP）"; });
  }
  setInterval(renderSources, 3000);
  // 命令面板：只留真实操作
  const keep = new Set(["生成", "撤回刚提交的任务", "核价，不花积分", "文生视频", "图生视频", "生图", "查看积分余额", "禁止 Agent 花积分", "显示事件日志", "复制等价命令"]);
  for (let i = CMDS.length - 1; i >= 0; i--) if (!keep.has(CMDS[i].n)) CMDS.splice(i, 1);
  const bal = CMDS.find(c => c.n === "查看积分余额"); if (bal) bal.f = async () => { await loadCredits(true); toast("余额 " + nf(balance) + " 点，刚读取"); };
  CMDS.push({ n: "延长选中的视频", c: "gflow video extend <media-id>", k: "", f: () => { const b = $('#det .act[data-a="ext"]'); b ? b.click() : toast("先在作品里选中一条原片视频"); } });

  // ---------- 分镜：逐镜生成，上一镜的末帧自动成为下一镜的首帧 ----------
  const navStory = $("#navStory"); if (navStory) { navStory.hidden = false; const n = navStory.querySelector(".n"); if (n) n.textContent = ""; }
  shots.length = 0;
  const shotCost = s => MODELS["omni-1.2-flash"].price(s.d, st.res);
  const _renderStory = renderStory;
  renderStory = function () {
    _renderStory();
    const tot = shots.reduce((a, s) => a + s.d, 0), c = shots.reduce((a, s) => a + shotCost(s), 0);
    $("#sbMeta").textContent = shots.length ? `${shots.length} 镜 · ${tot} 秒 · 预估 ${c} 点（Omni 1.2 Flash · ${st.res}，以核价为准）` : "还没有镜头：点「添加镜头」，或在作品上右键「加入分镜」";
    $("#sbCmd").innerHTML = "上一镜完成后在本地抓末帧，作为下一镜的首帧（图生视频）；连线设为「硬切」的镜头单独文生视频。每一镜都照常走撤回、预算、节奏与核价上限，任何一镜失败就停下。";
    $$("#sbTrack .shot").forEach(el => {
      const i = +el.dataset.i, s = shots[i], span = el.querySelector(".no span");
      if (!span || sbRunning) return;
      span.style.cursor = "pointer"; span.title = "点一下换时长";
      span.onclick = e => { e.stopPropagation(); const opts = [4, 6, 8, 10]; s.d = opts[(opts.indexOf(s.d) + 1) % opts.length] || 6; renderStory(); };
    });
    $$("#sbTrack .shot").forEach(el => {
      const s = shots[+el.dataset.i]; const frs = el.querySelectorAll(".fr .art");
      if (s.fromThumb && frs[0]) frs[0].outerHTML = `<img class="art" src="${s.fromThumb}" alt="" style="width:100%;height:100%;object-fit:cover">`;
      if (s.outThumb && frs[1]) frs[1].outerHTML = `<img class="art" src="${s.outThumb}" alt="" style="width:100%;height:100%;object-fit:cover">`;
    });
    $("#sbRun").disabled = sbRunning || !shots.length;
    if (!sbRunning) {
      const doneN = shots.filter(s => s.done).length;
      $("#sbRun").textContent = doneN && doneN < shots.length ? `从第 ${shots.findIndex(s => !s.done) + 1} 镜继续` : doneN === shots.length && doneN ? "重新生成全部" : "一键串联生成";
    }
  };
  // 等这一镜结束；如果自动重试了，就等重试那张卡的结果
  const waitEnd = t => new Promise(res => { const iv = setInterval(() => { let c = t; while (c.retriedBy) c = c.retriedBy; if (c.end && !c.retriedBy) { clearInterval(iv); res({ end: c.end, card: c }); } }, 800); });
  async function runStory() {
    if (sbRunning || !shots.length) return;
    if (shots.some(s => !s.p || s.p.startsWith("新镜头"))) return toast("每一镜都要写提示词：点镜头卡片里的文字直接改");
    let startAt = shots.findIndex(s => !s.done);
    if (startAt < 0) startAt = 0;                                  // 全部做完了：从头再来
    shots.slice(startAt).forEach(s => { s.done = false; s.prog = 0; s.outAsset = null; s.outThumb = null; });
    sbRunning = true; $("#sbRun").textContent = "串联生成中…";
    log("app", `分镜串联开始：${shots.length} 镜，预估 ${shots.reduce((a, s) => a + shotCost(s), 0)} 点`);
    let prevAsset = startAt > 0 ? shots[startAt - 1].outAsset : null, ok = true;
    if (startAt > 0) log("app", `从第 ${startAt + 1} 镜接着跑，前 ${startAt} 镜已完成，不重做`);
    for (let i = startAt; i < shots.length && ok; i++) {
      const s = shots[i]; s.run = true; renderStory();
      const args = { prompt: s.p, aspect: st.ar, model: "omni-1.2-flash", duration: s.d, resolution: st.res, count: 1, max_credits: Math.max(st.cap, shotCost(s)) };
      const seedAsset = i > 0 && links[i - 1] ? prevAsset : s.fromAsset;
      if (seedAsset) {
        try { const fr = await post(`/api/media/${seedAsset}/frame?at=last`); args.mode = "i2v"; args.initial_frame = fr.path; s.fromThumb = fr.url; }
        catch (e) { toast(`第 ${i + 1} 镜抓首帧失败：${e.message}`); ok = false; break; }
      } else args.mode = "t2v";
      renderStory();
      const t = await startJob({ kind: "video", args }, `分镜 第 ${i + 1} 镜`, shotCost(s), `gflow video ${args.mode} "${s.p.slice(0, 20)}…" --duration ${s.d} --resolution ${st.res}`);
      if (!t) { ok = false; break; }
      t.onTick = () => { s.prog = t.end ? 1 : ({ queued: .05, preparing: .2, submitted: .35, generating: .35 + .6 * (t.prog || 0) }[t.stage] || 0); const b = $(`#sbTrack .shot[data-i="${i}"] .bar i`); if (b) b.style.width = s.prog * 100 + "%"; };
      const { end, card } = await waitEnd(t);
      s.run = false;
      if (end !== "done") { ok = false; log("app", `第 ${i + 1} 镜没有完成（${ZH[end] || end}），分镜停在这里，后面的不再生成`, "bad"); break; }
      await loadMedia(false);
      const out = items.find(x => !x.variant && (card.mediaIds || []).includes(x.flowId));
      if (!out) { ok = false; log("app", `第 ${i + 1} 镜完成了，但在媒体库里没找到成片，后面的不再生成`, "bad"); break; }
      s.done = true; s.outAsset = out.mediaId; s.outThumb = out.thumb; prevAsset = out.mediaId;
      if (i < shots.length - 1 && links[i]) log("app", `第 ${i + 1} 镜末帧交给第 ${i + 2} 镜做首帧`, "ok");
      renderStory();
    }
    sbRunning = false; renderStory();
    if (ok) { toast("分镜全部完成"); haptic(innerWidth / 2, innerHeight / 2, "分镜完成"); }
  }
  $("#sbRun").onclick = runStory;
  // 作品右键「加入分镜」：以这条的末帧作为新镜头的首帧，提示词留空等你写
  const _push = shots.push.bind(shots);
  shots.push = function (...xs) {
    xs.forEach(x => {
      if (!x.p || x.p.startsWith("新镜头")) return;            // 「添加镜头」新建的空镜头
      const it = items.find(i => i.mediaId && i.seed === x.seed && i.p === x.p);
      if (it) { x.fromAsset = it.mediaId; x.fromThumb = it.thumb; x.p = ""; }
    });
    return _push(...xs);
  };

  // ======================= 贴心小功能（第一批） =======================
  const store = {
    get(k, d) { try { const v = localStorage.getItem("fs." + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem("fs." + k, JSON.stringify(v)); } catch (e) {} },
  };
  function fmtSec(n) { n = Math.max(1, Math.round(n)); return n < 60 ? `${n} 秒` : `${Math.floor(n / 60)} 分${n % 60 ? ` ${n % 60} 秒` : ""}`; }

  // ② 预计完成时间：按本机历史用时（同类任务的中位数）估计；没有历史时用保守默认值
  const etaKey = t => `${t.kindGroup || "video"}|${t.res || ""}`;
  function etaTotal(t) {
    const hist = store.get("durations", []).filter(h => h.key === etaKey(t)).map(h => h.secs).sort((a, b) => a - b);
    if (hist.length >= 2) return hist[Math.floor(hist.length / 2)];
    return { image: 25, video: 85 }[t.kindGroup] || 85;
  }
  function etaLeft(t) {
    if (t.pending || t.end || t.approval || t.waiting || t.step) return null;
    if (!["queued", "preparing", "submitted", "generating"].includes(t.stage)) return null;
    return Math.max(3, etaTotal(t) - t.sec);
  }
  function recordDuration(t) {
    if (!t.live || !t.sec || t.sec < 5 || t.kindGroup === "upscale") return;
    const h = store.get("durations", []); h.push({ key: etaKey(t), secs: t.sec, at: Date.now() });
    store.set("durations", h.slice(-60));
  }

  // ① 完成卡片上直接「接着拍下一镜」：抓这条的末帧填进首帧，光标落到提示词
  function addNextShot(t) {
    if (t.kindGroup !== "video" || !t.mediaIds?.length) return;
    const el = $(`#feed [data-id="${t.id}"] .tc-b > div`); if (!el || el.querySelector(".next-shot")) return;
    const it = () => items.find(x => !x.variant && t.mediaIds.includes(x.flowId));
    const bar = document.createElement("div"); bar.className = "tc-foot next-shot";
    bar.innerHTML = `<button class="btn pri" data-a="next">接着拍下一镜</button><button class="btn" data-a="show">在作品里看</button><button class="btn" data-a="review" title="把这条成片抽 3 帧交给导演助手点评">✦ 让助手看片</button>`;
    bar.querySelector('[data-a="review"]').onclick = e => { e.stopPropagation(); const x = it(); if (!x) return toast("还没在媒体库里找到这条成片，稍等几秒再点"); window.FSA?.review(x); };
    bar.querySelector('[data-a="next"]').onclick = async e => {
      e.stopPropagation(); const x = it(); if (!x) return toast("还没在媒体库里找到这条成片，稍等几秒再点");
      setView("create"); await setWell("a", x, "末帧", e.currentTarget);
      const p = $("#prompt"); p.value = ""; p.placeholder = "接下来发生什么？"; p.focus(); renderMirror();
      toast("已把末帧放进首帧，写下一镜就行");
    };
    bar.querySelector('[data-a="show"]').onclick = e => {
      e.stopPropagation(); const x = it(); setView("create");
      const tl = [...$$("#wall .tile")].find(b => b._it === x); if (tl) { select(tl); tl.scrollIntoView({ block: "center", behavior: "smooth" }); }
    };
    el.append(bar);
  }

  // ③ 空格速览：从缩略图原位放大，直接播放真视频（图片显示原图）；← → 切换沿用设计稿的键位
  const _quicklook = quicklook;
  quicklook = function (b) {
    const wasOpen = !!ql; _quicklook(b);
    if (wasOpen || !ql || !b?._it?.mediaId) return;
    const it = b._it, art = ql.q.querySelector(".art"); if (!art) return;
    const src = `/api/media/${it.mediaId}/file`;
    art.outerHTML = it.d
      ? `<video class="art" src="${src}" poster="${it.thumb || ""}" autoplay loop playsinline style="width:100%;height:100%;object-fit:contain;background:#000"></video>`
      : `<img class="art" src="${src}" alt="" style="width:100%;height:100%;object-fit:contain;background:#000">`;
    const cap = ql.q.querySelector(".qc span"); if (cap) cap.textContent = it.p ? it.p.slice(0, 60) : it.t;
  };

  // ⑥ 提示词历史：↑ ↓ 翻以前写过的（光标在开头或框里为空时才翻，不打扰正常编辑）
  let histIdx = -1, histDraft = "";
  const pushHistory = p => { p = (p || "").trim(); if (!p) return; const h = store.get("prompts", []).filter(x => x !== p); h.unshift(p); store.set("prompts", h.slice(0, 50)); histIdx = -1; };
  $("#prompt").addEventListener("input", () => { histIdx = -1; });   // 自己动手改了，就从这一版重新开始翻
  $("#prompt").addEventListener("keydown", e => {
    if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
    const ta = e.target, h = store.get("prompts", []);
    if (!h.length) return;
    const atStart = ta.selectionStart === 0 && ta.selectionEnd === 0, atEnd = ta.selectionStart === ta.value.length;
    if (e.key === "ArrowUp" && !(atStart || !ta.value)) return;
    if (e.key === "ArrowDown" && (histIdx < 0 || !atEnd)) return;
    e.preventDefault();
    if (histIdx < 0) histDraft = ta.value;
    histIdx = e.key === "ArrowUp" ? Math.min(h.length - 1, histIdx + 1) : histIdx - 1;
    ta.value = histIdx < 0 ? histDraft : h[histIdx];
    ta.selectionStart = ta.selectionEnd = e.key === "ArrowUp" ? 0 : ta.value.length;
    renderMirror(); $("#pcount").textContent = histIdx < 0 ? `${ta.value.length} / 2000` : `历史 ${histIdx + 1} / ${h.length}`;
  });

  // ⑨ 今日额度温和提醒：用到八成时余额变橙，并给出 360p 的替代方案
  let warned80 = false;
  const _budRender2 = budRender;
  budRender = function () {
    _budRender2();
    if (!S) return;
    const used = S.budget.today, cap = S.budget.settings.daily_cap, ratio = cap ? used / cap : 0;
    $("#todayTxt").style.color = ratio >= 1 ? "var(--bad)" : ratio >= 0.8 ? "var(--warn)" : "";
    if (ratio >= 0.8 && !warned80) { warned80 = true; const r = $("#todayTxt").getBoundingClientRect(); haptic(r.left + r.width / 2, r.top + r.height / 2, "今日额度用到八成"); }
  };
  const _renderCost2 = renderCost;
  renderCost = function () {
    _renderCost2();
    if (!S || st.mode === "t2i") return;
    const cap = S.budget.settings.daily_cap, used = S.budget.today, c = st.quoted ?? cost();
    if (c == null || !cap || used + c < cap * 0.8) return;
    const left = Math.max(0, cap - used), one360 = MODELS["omni-1.2-flash"].price(st.dur, "360p") * st.n;
    const n360 = Math.floor(left / one360);
    const tip = left < c && (st.res === "360p" || !mm().res || !n360) ? `今天还剩 ${left} 点，不够这一次 · 要继续可在设置里调高每日上限`
      : st.res === "360p" || !mm().res ? `今天还剩 ${left} 点`
      : `今天还剩 ${left} 点 · 改 360p 每次只要 ${one360} 点，还能出 ${n360} 次`;
    $("#costTag").insertAdjacentHTML("beforeend", `<span class="note" style="margin-left:6px;color:var(--warn)">${tip}</span>`);
  };

  // ---------- 项目分组：侧栏列出真实的 Flow 项目，点击按项目筛选作品 ----------
  let projects = [];
  async function loadProjects() {
    try { projects = await call("/api/projects"); } catch (e) { projects = []; }
    // 重名的项目（gflow 默认都叫 gflow-cli video）后面加上编号末四位，免得分不清
    const seen = {}; projects.forEach(p => { seen[p.title] = (seen[p.title] || 0) + 1; });
    projects.forEach(p => { if (seen[p.title] > 1) p.title = `${p.title} · ${p.id.slice(-4)}`; });
    const grp = $$(".grp").find(g => g.querySelector(".grp-h")?.textContent.trim().startsWith("项目"));
    if (!grp) return;
    const box = grp.querySelector(".grp-b > div");
    grp.hidden = !projects.length;
    box.innerHTML = projects.map(p => `<button class="nv" data-proj="${esc(p.id)}"><svg viewBox="0 0 16 16"><path d="M2 4.5h4l1.5 1.5H14v6.5H2z"/></svg><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(p.title)}</span><span class="n">${p.count}</span></button>`).join("");
    box.querySelectorAll(".nv").forEach(n => n.onclick = () => {
      filt.proj = n.dataset.proj; setView("create"); applyFilter();
      $$(".nv[data-proj]").forEach(x => x.classList.toggle("on", x === n));
    });
  }
  const _applyFilter = applyFilter;
  applyFilter = function () {
    _applyFilter();
    if (filt.proj !== "all" && $("#story").hidden) {
      const p = projects.find(x => x.id === filt.proj);
      $("#ttlB").textContent = p ? p.title : "项目";
      $("#ttlS").textContent = items.filter(i => i.proj === filt.proj).length + " 个作品";
    }
  };
  const allNav = $('.nv[data-proj="all"]'); if (allNav) allNav.onclick = () => { filt.proj = "all"; setView("create"); applyFilter(); $$(".nv[data-proj]").forEach(x => x.classList.toggle("on", x === allNav)); };

  // ---------- 角色：列出、新建，提示词里 @ 引用真实角色 ----------
  let characters = [];
  const curProject = () => (filt.proj !== "all" ? filt.proj : projects[0]?.id) || null;
  async function loadCharacters(refresh) {
    const pid = curProject(); if (!pid) { characters = []; return { items: [] }; }
    try {
      const r = await call(`/api/characters?project=${encodeURIComponent(pid)}${refresh ? "&refresh=true" : ""}`);
      characters = Array.isArray(r) ? r : (r.items || []);
      return r;
    } catch (e) { characters = []; return { items: [], error: { detail: e.message } }; }
  }
  const charNav = $$(".nv").find(n => n.textContent.trim().startsWith("角色"));
  if (charNav) { charNav.hidden = false; const n = charNav.querySelector(".n"); if (n) n.textContent = ""; charNav.onclick = () => openCharacters(); }
  async function openCharacters() {
    const W = $("#sheetWrap");
    $("#sheet").innerHTML = `<div class="who"><span class="src app" style="width:34px;height:34px;border-radius:10px">${SRCI.app}</span><div><h3 id="shT">角色</h3><span>同一项目里，提示词写 @名字，脸和声音保持一致</span></div></div>
      <div id="charList" class="note">正在从 Flow 读取角色（可能会短暂弹出 Chrome 窗口）…</div>
      <div class="row"><button class="btn" id="chClose">关闭 <kbd>Esc</kbd></button><button class="btn" id="chRefresh">刷新</button><span class="sp" style="flex:1"></span><button class="btn pri" id="chNew">用选中的图片新建角色</button></div>`;
    W.classList.add("on");
    const close = () => { W.classList.remove("on"); document.removeEventListener("keydown", escH, true); };
    const escH = e => { if (e.key === "Escape") { e.stopPropagation(); close(); } }; document.addEventListener("keydown", escH, true);
    $("#chClose").onclick = close;
    const paint_ = r => {
      const L = $("#charList");
      if (r.error) { L.innerHTML = `<span style="color:var(--bad)">没读到角色：${esc(r.error.detail || r.error.type || "")}</span>`; return; }
      L.innerHTML = characters.length ? characters.map(c => `<div class="row" style="gap:10px;padding:4px 0"><span class="ava" style="width:28px;height:28px;background:var(--fill2)"></span><b>@${esc(c.name)}</b><span class="note">${esc(c.voice || "")}</span></div>`).join("") : "这个项目还没有角色。";
    };
    paint_(await loadCharacters(false));
    $("#chRefresh").onclick = async () => { $("#charList").textContent = "刷新中…"; paint_(await loadCharacters(true)); };
    $("#chNew").onclick = async () => {
      const it = sel?._it;
      if (!it || it.d || !it.path) return toast("先在作品里选中一张图片（不是视频），用它当角色头像");
      const pid = curProject(); if (!pid) return toast("还没有 Flow 项目");
      const name = (prompt("角色名字（提示词里写 @名字 引用）") || "").trim();
      if (!name) return;
      close();
      await startJob({ kind: "character", args: { project: pid, name, image: it.path } }, `新建角色 @${name}`, 0, `gflow character create --name "${name}" --image …`);
      log("app", `新建角色 @${name}：会在 Flow 里生成参考图，可能弹出 Chrome 窗口`);
    };
  }
  // 提示词里的 @：用真实角色名单（设计稿里是示例名单）
  CHARS.length = 0;
  const refreshChars = async () => { await loadCharacters(false); CHARS.length = 0; characters.forEach(c => CHARS.push([c.name, c.voice || "角色", "#8e9efc"])); };

  // ======================= 贴心小功能（第二批） =======================
  // 带按钮的提示条：撤销、重试这类「后悔药」
  function toastAct(text, label, fn, ms = 8000) {
    const d = document.createElement("div"); d.className = "toast";
    d.style.cssText = "pointer-events:auto;animation:none;display:flex;gap:12px;align-items:center";
    d.innerHTML = `<span></span><button style="border:0;background:none;color:#7cc4ff;font:inherit;font-weight:700;cursor:pointer;padding:0"></button>`;
    d.querySelector("span").textContent = text; d.querySelector("button").textContent = label;
    d.querySelector("button").onclick = () => { d.remove(); fn(); };
    $("#toasts").append(d); setTimeout(() => d.remove(), ms);
  }

  // ⑤ 失败说人话：把 gflow 的错误类型翻成一句话，并给出能一键做的对策
  async function retryCard(t, patch) {
    if (!t.req) return toast("这条不是工作台发起的：回到原来的终端或 Agent 里重跑");
    const req = JSON.parse(JSON.stringify(t.req)); let c = t.costEst;
    if (patch) c = patch(req) ?? c;
    setView("create");
    await startJob(req, t.label.replace(/（重试）$/, "") + "（重试）", c, t.cmd);
  }
  function refill(t) {
    setView("create");
    const p = $("#prompt"); if (t.req?.args?.prompt) p.value = t.req.args.prompt;
    p.focus(); renderMirror(); toast("提示词已放回输入框，改好再生成");
  }
  function explain(err, t, stage, spent) {
    const type = String(err?.type || "").toLowerCase().split("/").pop(), detail = String(err?.detail || "");
    const s = type + " " + detail.toLowerCase();
    const has = (...ks) => ks.some(k => s.includes(k));
    const noCharge = err?.charged === "no" || spent === false;
    const again = t.req ? [{ l: noCharge ? "再来一次" : "再来一次（会重新扣点）", f: () => retryCard(t) }] : [];
    const R = (short, text, acts) => ({ short, text, acts: acts || [], known: true });
    if (stage === "unknown" || has("indeterminate")) return R("结果不明", "Flow 可能已经开始生成，但没拿到确认。为避免重复扣点，不会自动重提；过一会儿刷新作品看看。",
      [{ l: "刷新作品", f: () => loadMedia(true) }]);
    if (has("credit-cap", "creditcap", "exceeding the maximum")) {
      const q = +(detail.match(/quoted\s+(\d+)\s+credits?/i) || [])[1];
      return R("超过单次上限", q ? `Flow 报价 ${q} 点，超过了你设的单次上限，所以没有提交。` : "这次的报价超过了你设的单次上限，所以没有提交。",
        q && t.req ? [{ l: `上限调到 ${q} 点再试`, f: () => { st.cap = Math.max(st.cap, q); renderQ(); retryCard(t, r => { r.args.max_credits = q; return q; }); } }]
          : [{ l: "去调单次上限", f: () => { setView("create"); openFold("#fQ"); } }]);
    }
    if (has("insufficient-credits", "insufficient credits")) return R("积分不够", "账户里的积分不够这一次。", [{ l: "刷新余额", f: async () => { await loadCredits(true); toast("余额 " + nf(balance) + " 点"); } }]);
    if (has("waf", "rate-limit", "rate limit", "recaptcha", "http 429", "status 429")) return R("Flow 嫌太快", "Flow 暂时拒绝了提交，通常是提交太频繁。工作台已自动冷却，冷却结束后再来就行。",
      [{ l: "切到稳妥节奏", f: async () => { GOV.mode = "safe"; await pushSettings(); toast("节奏已切到「稳妥」"); } }, ...again]);
    if (has("upload-terms", "dialog opened")) return R("要点一次同意", "Flow 弹出了上传条款确认（每个账号只出现一次），需要你本人在 Flow 页面上点同意。点过之后再来一次就行。",
      [{ l: "打开 Flow", f: () => window.open("https://labs.google/fx/tools/flow", "_blank") }, ...again]);
    if (has("media-upload", "upload")) return R("上传没响应", "图片上传到 Flow 时没有回应。这是 Flow 偶发的问题，再来一次通常就好。", again);
    if (has("content-policy", "policy", "safety")) return R("内容政策", "Flow 认为提示词或画面不符合内容政策，没有出片。换个说法再试。", t.req ? [{ l: "改提示词", f: () => refill(t) }] : []);
    if (has("auth", "no-profile", "no-default-profile", "account-chooser", "aisandbox", "profile-access", "login"))
      return R("登录失效", "保存的 Google 登录失效了，重新登录一次就好。会打开一个浏览器窗口，在里面登录你自己的账号。",
        [{ l: "重新登录 Google", f: () => window.FS?.login?.() }]);
    if (has("model-mode", "model-selection", "bad-parameter", "ui-mode-unavailable", "incompatib"))
      return R("组合不支持", "这个模型不支持当前的模式、分辨率或时长组合。换个模型或改短一点再试。", t.req ? [{ l: "改提示词与设置", f: () => refill(t) }] : []);
    if (has("reference-not-found", "media-attribution", "frame-extraction", "not found"))
      return R("素材找不到", "引用的图片、角色或视频在 Flow 上找不到了。重新选一张再试。", t.req ? [{ l: "改提示词与设置", f: () => refill(t) }] : []);
    if (has("extend-unavailable")) return R("不能延长", "这条视频在 Flow 上不支持延长（比如不是 Flow 生成的，或已经太长）。", []);
    if (has("browser", "relaunch", "selector-drift", "flow-app", "agent-ui", "profile-locked", "session-closed"))
      return R("浏览器出错", "控制 Flow 页面的浏览器出了问题（窗口被关掉、页面改版或账号被占用）。再来一次通常可以；反复出现就看看 gflow 有没有新版本。", again);
    if (has("timeout", "network", "rpc-response", "api-error", "transport"))
      return R("网络没回应", "和 Flow 之间的网络没有回应。", again);
    if (has("cancel")) return R("已取消", "任务被取消了。", again);
    return { short: "", text: stage === "failed" ? "没有生成出来。" : `${ZH[stage] || stage}。`, acts: noCharge ? again : [], known: false };
  }
  function addFixBar(t, acts) {
    t.fixActs = acts;
    const el = $(`#feed [data-id="${t.id}"] .tc-b > div`); if (!el) return;
    el.querySelector(".fix-bar")?.remove();
    if (!acts?.length) return;
    const bar = document.createElement("div"); bar.className = "tc-foot fix-bar";
    acts.forEach((a, i) => {
      const b = document.createElement("button"); b.className = "btn" + (i === 0 ? " pri" : ""); b.textContent = a.l;
      b.onclick = async e => { e.stopPropagation(); b.disabled = true; try { await a.f(); } finally { b.disabled = false; } };
      bar.append(b);
    });
    el.append(bar);
  }

  // ④ 从访达拖文件进来：图片直接当首帧；视频在本地抓末帧当首帧。拖到「尾帧」格子上就当尾帧
  const css = document.createElement("style");
  css.textContent = `body.filedrag .well:not([hidden]){border-color:var(--accent);background:var(--accent-soft)}
  .filedrop-hint{position:fixed;left:50%;top:calc(12px + env(safe-area-inset-top,0px));transform:translate(-50%,-6px);z-index:70;background:var(--accent);color:#fff;padding:6px 14px;border-radius:999px;font-size:12.5px;font-weight:600;pointer-events:none;opacity:0;transition:opacity .2s,transform .3s var(--spring)}
  body.filedrag .filedrop-hint{opacity:1;transform:translate(-50%,0)}`;
  document.head.append(css);
  const hint = document.createElement("div"); hint.className = "filedrop-hint"; hint.textContent = "松手放进首帧 · 拖到「尾帧」格子上就是尾帧"; document.body.append(hint);
  const hasFiles = e => [...(e.dataTransfer?.types || [])].includes("Files");
  let dragDepth = 0;
  const endDrag = () => { dragDepth = 0; document.body.classList.remove("filedrag"); $$(".well.drop").forEach(w => w.classList.remove("drop")); };
  window.addEventListener("dragenter", e => { if (!hasFiles(e)) return; dragDepth++; document.body.classList.add("filedrag"); });
  window.addEventListener("dragleave", e => { if (!hasFiles(e)) return; if (--dragDepth <= 0) endDrag(); });
  window.addEventListener("dragover", e => { if (hasFiles(e)) e.preventDefault(); });
  window.addEventListener("drop", e => {
    if (!hasFiles(e)) return;
    e.preventDefault(); e.stopPropagation(); endDrag();
    if (window.FSA && e.target.closest?.("#paneAI")) return window.FSA.dropFiles(e.dataTransfer.files);
    const k = e.target.closest?.("#wB") && !$("#wB").hidden ? "b" : "a";
    dropFiles(e.dataTransfer.files, k);
  }, true);
  async function dropFiles(files, k) {
    const ok = [...files].filter(f => /\.(png|jpe?g|webp|mp4|mov|m4v|webm)$/i.test(f.name));
    if (!ok.length) return toast("只收图片（png / jpg / webp）和视频（mp4 / mov / m4v / webm）");
    const f = ok[0], isVid = /\.(mp4|mov|m4v|webm)$/i.test(f.name);
    setView("create");
    const well = k === "a" ? $("#wA") : $("#wB"); well.classList.add("drop");
    log("app", `从访达拖入 ${f.name}${isVid ? "：在本地抓末帧" : ""}（不花积分）`);
    try {
      const r = await fetch(`/api/uploads?name=${encodeURIComponent(f.name)}${isVid ? "&frame=last" : ""}`, { method: "POST", body: f });
      const up = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(up.detail || r.statusText);
      const fr = isVid ? up.frame : { path: up.path, url: up.url };
      if (st.mode !== "i2v" && st.mode !== "r2v") setMode("i2v");
      const it = { t: f.name.replace(/\.[^.]+$/, ""), seed: hashSeed(f.name), path: fr.path, local: true };
      _setWell(k, it, isVid ? "末帧" : null);
      well._it = it; if (k === "b") st.wB = it;
      const art = well.querySelector(".art"); if (art) art.outerHTML = `<img class="art" src="${fr.url}" alt="" style="width:100%;height:100%;object-fit:cover">`;
      renderMirror();
      toast(`${isVid ? "已抓末帧，" : ""}放进${k === "a" ? (st.mode === "r2v" ? "参考图" : "首帧") : "尾帧"}了${ok.length > 1 ? `（一次只用一个文件，用的是 ${f.name}）` : ""}`);
      const rr = well.getBoundingClientRect(); haptic(rr.left + rr.width / 2, rr.top + rr.height / 2, "文件放进来了");
    } catch (e) { toast("没放进来：" + e.message); log("app", "拖入失败：" + e.message, "bad"); }
    well.classList.remove("drop");
  }

  // ⑦ 同一次生成出的多个版本：叠成一张，并排对比（真视频、同步拖动），留下想要的，其余收进 Flow 废纸篓（可恢复）
  let lastTrashed = null;   // ⌘Z 在没有可撤回的任务时，撤销最近一次收进废纸篓
  async function trashItems(list, why) {
    const done = [], failed = [];
    for (const it of list) {
      if (!it.mediaId || it.variant) { failed.push([it, "这是本机派生的文件，不在 Flow 上"]); continue; }
      try { await post(`/api/media/${it.mediaId}/trash`); done.push(it); log("app", `gflow media trash ${it.flowId}（收进 Flow 废纸篓，不扣点，可恢复）`); }
      catch (e) { failed.push([it, e.message]); }
    }
    if (failed.length) toast(`有 ${failed.length} 个没收进去：${failed[0][1]}`);
    await loadMedia(false); if (sel && !items.includes(sel._it)) { sel = null; }
    if (done.length) { lastTrashed = done; toastAct(`${why || "已收进 Flow 废纸篓"} ${done.length} 个`, "撤销 ⌘Z", () => { lastTrashed = null; restoreItems(done); }, 15000); }
    return done;
  }
  async function restoreItems(list) {
    let n = 0;
    for (const it of list) { try { await post(`/api/media/${it.mediaId}/restore`); n++; log("app", `gflow media restore ${it.flowId}`, "ok"); } catch (e) { toast("恢复失败：" + e.message); } }
    await loadMedia(false); if (n) toast(`已恢复 ${n} 个`);
  }
  window.liveTrash = list => trashItems(list);
  window.hasTrashUndo = () => !!lastTrashed?.length;   // 右键菜单「收进废纸篓」用

  const fmtT = x => `${Math.floor(x / 60)}:${(x % 60).toFixed(1).padStart(4, "0")}`;
  const _openCompare = openCompare;
  openCompare = function (g) {
    _openCompare(g);
    const vs = grpItems(g);
    $("#cmpT").textContent = `${vs[0].p ? vs[0].p.slice(0, 18) : vs[0].t} · ${vs.length} 个版本`;
    $(".cmp-h span").textContent = "在任意一个画面上横扫，所有版本同步走到同一时刻；点画面同时播放";
    const cvs = $$("#cmpGrid .cv").map((cv, i) => {
      const fresh = cv.cloneNode(true); cv.replaceWith(fresh);   // 去掉设计稿的假画面动效
      fresh.dataset.s = String(i);
      const it = vs[i], art = fresh.querySelector(".art");
      art.outerHTML = it.d
        ? `<video class="art" src="/api/media/${it.mediaId}/file" poster="${it.thumb || ""}" muted loop playsinline preload="auto" style="inset:0;width:100%;height:100%;object-fit:cover;transform:none"></video>`
        : `<img class="art" src="/api/media/${it.mediaId}/file" alt="" style="inset:0;width:100%;height:100%;object-fit:cover;transform:none">`;
      fresh.querySelector(".tc2").textContent = it.d ? "0:00.0" : "图片";
      fresh.querySelector(".keep").onclick = e => { e.stopPropagation(); toggleKeep(fresh); };
      return fresh;
    });
    const vids = () => $$("#cmpGrid video");
    let raf = 0;
    cvs.forEach(cv => {
      cv.addEventListener("mousemove", e => {
        const r = cv.getBoundingClientRect(), x = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
        cancelAnimationFrame(raf);
        raf = requestAnimationFrame(() => {
          vids().forEach(v => { if (!v.paused) v.pause(); if (v.duration) v.currentTime = x * v.duration; });
          $$("#cmpGrid .cv").forEach(o => { o.querySelector(".head").style.left = x * 100 + "%"; const v = o.querySelector("video"); if (v) o.querySelector(".tc2").textContent = fmtT(x * (v.duration || 0)); });
        });
      });
      cv.addEventListener("click", e => {
        if (e.target.closest(".keep")) return;
        const vv = vids(); if (!vv.length) return;
        if (vv.some(v => !v.paused)) vv.forEach(v => v.pause());
        else { const t0 = vv[0].currentTime; vv.forEach(v => { v.currentTime = t0; v.play().catch(() => {}); }); }
      });
    });
    // 播放时进度线跟着走
    vids().forEach(v => v.addEventListener("timeupdate", () => {
      if (v.paused || !v.duration) return; const cv = v.closest(".cv");
      cv.querySelector(".head").style.left = (v.currentTime / v.duration) * 100 + "%"; cv.querySelector(".tc2").textContent = fmtT(v.currentTime);
    }));
    $("#cmpGo").onclick = async () => {
      const goneCv = $$("#cmpGrid .cv").filter(cv => !kept.has(+cv.dataset.s));
      if (!goneCv.length || !kept.size) return;
      vids().forEach(v => v.pause());
      const btn = $("#cmpGo"); btn.disabled = true; btn.textContent = "正在收进 Flow 废纸篓…";
      const list = goneCv.map(cv => vs[+cv.dataset.s]);
      const tb = $("#trashbin").getBoundingClientRect();
      goneCv.forEach(cv => { const r = cv.getBoundingClientRect(); cv.style.setProperty("--tx", (tb.left + tb.width / 2 - (r.left + r.width / 2)) + "px"); cv.style.setProperty("--ty", (tb.top + tb.height / 2 - (r.top + r.height / 2)) + "px"); cv.classList.add("trashing"); });
      setTimeout(() => { $("#trashbin").classList.add("gulp"); setTimeout(() => $("#trashbin").classList.remove("gulp"), 400); }, 450);
      const done = await trashItems(list, "留下了你选的版本，其余收进 Flow 废纸篓");
      goneCv.forEach((cv, i) => { if (!done.includes(list[i])) cv.classList.remove("trashing"); });
      if (done.length === list.length) cmpClose(); else { btn.disabled = false; updCmp(); }
    };
  };
  const _cmpClose = cmpClose;
  cmpClose = function () { $$("#cmpGrid video").forEach(v => v.pause()); _cmpClose(); };
  $("#cmpX").onclick = () => cmpClose();

  // ---------- Windows：快捷键写成 Ctrl / Alt / Shift，不画苹果的红绿灯 ----------
  if (/Windows/.test(navigator.userAgent)) {
    document.documentElement.classList.add("os-win");
    const st_ = document.createElement("style"); st_.textContent = ".os-win .lights{display:none}"; document.head.append(st_);
    const MAP = [[/⌘\s?/g, "Ctrl+"], [/⌥\s?/g, "Alt+"], [/⇧\s?/g, "Shift+"], [/⌫/g, "Backspace"], [/访达/g, "资源管理器"]];
    const fix = t => MAP.reduce((x, [re, to]) => x.replace(re, to), t);
    const walk = root => {
      if (root.nodeType === 3) { if (/[⌘⌥⇧⌫]|访达/.test(root.nodeValue)) root.nodeValue = fix(root.nodeValue); return; }
      if (root.nodeType !== 1) return;
      for (const at of ["title", "placeholder", "aria-label"]) { const v = root.getAttribute?.(at); if (v && /[⌘⌥⇧⌫]|访达/.test(v)) root.setAttribute(at, fix(v)); }
      root.childNodes.forEach(walk);
    };
    walk(document.body);
    new MutationObserver(ms => ms.forEach(m => { m.addedNodes.forEach(walk); if (m.type === "characterData") walk(m.target); if (m.type === "attributes") walk(m.target); }))
      .observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["title", "placeholder", "aria-label"] });
  }

  // ---------- Google 登录：没登录时顶栏变红，创作区上方给一键登录 ----------
  let AUTH = { state: "checking" }, authWas = null;
  const authBar = document.createElement("div"); authBar.className = "authbar"; authBar.hidden = true; authBar.setAttribute("role", "status");
  $("#comp")?.before(authBar);
  const authNeed = () => AUTH.state === "none" || AUTH.state === "expired";
  async function login() {
    try { const r = await post("/api/auth/login", {}); setAuth(r); if (!r.login_running && r.login_error) toast(r.chrome ? r.login_error : "还没找到 Google Chrome，装好后再试"); }
    catch (e) { toast("没能打开登录窗口：" + e.message); }
  }
  async function cancelLogin() { try { setAuth(await post("/api/auth/cancel", {})); } catch (e) {} }
  function renderConn() {
    const conn = $("#conn"), lbl = $("#conn .lbl"); if (!conn || !lbl) return;
    const eng = !!S?.engine?.running;
    const [txt, bad] = !eng ? ["gflow 未运行 ·", true] : AUTH.login_running ? ["正在登录 Google ·", true] : authNeed() ? ["未登录 Google ·", true] : ["gflow 已连接 ·", false];
    lbl.textContent = txt; conn.classList.toggle("off", bad);
    conn.title = AUTH.state === "ok" ? `已登录 ${AUTH.email || "Google"}` : authNeed() ? "点这里登录 Google" : "连接状态";
  }
  function renderAuth() {
    renderConn();
    const busy = !!AUTH.login_running, need = authNeed();
    authBar.hidden = !(busy || need);
    if (authBar.hidden) return;
    const icon = '<svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="7" r="3.2"/><path d="M3.8 16.5c1-3 3.4-4.5 6.2-4.5s5.2 1.5 6.2 4.5"/></svg>';
    if (busy) {
      authBar.className = "authbar busy";
      authBar.innerHTML = `<span class="ab-ic"><i class="spin"></i></span><div class="ab-t"><b>在弹出的浏览器窗口里登录 Google</b><span>登录完成后窗口会自己关掉，这里随即变好。没看到窗口？它可能在其他窗口后面。</span></div><button class="ab-b ghost" data-a="cancel">取消</button>`;
    } else {
      const title = AUTH.state === "expired" ? "Google 登录已失效" : "先登录 Google 账号";
      const body = AUTH.chrome
        ? "登录后才能生成作品、读取积分余额。会打开一个 Chrome 窗口，你在里面登录自己的账号，工作台不经手密码。"
        : "登录要用 Google Chrome（Google 会拦截其他浏览器的自动登录），这台电脑还没装。装好后回来点「已装好，登录」。";
      const btns = AUTH.chrome ? `<button class="ab-b" data-a="login">登录 Google</button>`
        : `<button class="ab-b ghost" data-a="login">已装好，登录</button><button class="ab-b" data-a="chrome">下载 Chrome</button>`;
      authBar.className = "authbar";
      authBar.innerHTML = `<span class="ab-ic">${icon}</span><div class="ab-t"><b>${title}</b><span>${body}</span>`
        + (AUTH.login_error && !(AUTH.chrome === false && /Chrome/.test(AUTH.login_error)) ? `<span class="ab-e"></span>` : "") + `</div><div class="ab-bs">${btns}</div>`;
      const e = authBar.querySelector(".ab-e"); if (e) e.textContent = "上次没登录成功：" + AUTH.login_error;
    }
    authBar.querySelector('[data-a="chrome"]')?.addEventListener("click", () => openExternal("https://www.google.com/chrome/"));
    authBar.querySelector('[data-a="login"]')?.addEventListener("click", login);
    authBar.querySelector('[data-a="cancel"]')?.addEventListener("click", cancelLogin);
  }
  // 桌面应用里交给系统浏览器打开（外壳拦下非本机地址的跳转转给系统）；浏览器里开新标签
  function openExternal(url) {
    if (inApp()) location.href = url; else window.open(url, "_blank", "noopener");
  }
  function setAuth(a) {
    if (!a) return;
    const key = JSON.stringify([a.state, a.email, a.login_running, a.login_error, a.chrome]);
    AUTH = a;
    if (key === authWas) { renderConn(); return; }
    const before = authWas && JSON.parse(authWas)[0]; authWas = key;
    const wasNeed = before === "none" || before === "expired";
    if (a.state === "ok" && wasNeed) { toast(`已登录 Google${a.email ? "：" + a.email : ""}`); loadCredits(true); }   // 真的刚登录上
    else if (a.state === "ok" && before !== "ok") loadCredits(false);   // 打开时确认登录有效（不是新登录，不弹提示）
    if (authNeed()) loadCredits(false);                                  // 没登录：停掉重试，显示「登录后显示」
    renderAuth();
  }
  function needLogin() {
    if (!authNeed()) return false;
    toast(AUTH.state === "expired" ? "Google 登录已失效，先重新登录" : "先登录 Google 账号再生成");
    authBar.classList.remove("nudge"); void authBar.offsetWidth; authBar.classList.add("nudge");
    return true;
  }
  $("#conn") && ($("#conn").onclick = () => authNeed() ? login() : AUTH.login_running ? toast("登录窗口已经打开，在那里登录") :
    toast(AUTH.state === "ok" ? `已登录 ${AUTH.email || "Google"} · 余额在任务结束后自动刷新` : "正在确认 Google 登录状态…"));

  // ---------- 给导演助手（assistant.js）用的接口 ----------
  window.FS = {
    call, post, startJob, setWell, setExtend, loadMedia, refreshState, toastAct, kindLabel, fmtSec, store, shotCost, renderStory,
    S: () => S, characters: () => characters, refreshChars,
    login, setAuth, renderConn, needLogin, needsLogin: () => authNeed(),
  };

  // ---------- 开场 ----------
  loadProjects().then(refreshChars);
  clearWell("a");
  refreshState(); loadCredits(false); loadMedia(false);
  call("/api/state").then(s => {
    const recent = s.tasks.slice(0, 12).reverse();
    recent.forEach(tv => fromTaskView(tv, false, true));
    // 刷新页面或重开应用时，还在等你批准的请求（常见于 Agent 发起的）要重新摆出来，不然没人批
    (s.jobs || []).filter(j => j.state === "awaiting_approval" && !byJob.has(j.id)).forEach(j => {
      const src = j.source === "mcp" ? "mcp" : "app", kind = j.tool === "gflow_generate_image" ? "image" : "video";
      const t = liveTask({ id: "j" + j.id, src, label: `${src === "mcp" ? "Agent · " : ""}${kindLabel(kind)}${j.label ? " · " + j.label.slice(0, 14) : ""}`,
        prompt: j.label, creditsShow: j.credits_est == null ? "待核价" : j.credits_est + " 点", jobId: j.id, kindGroup: kind });
      byJob.set(j.id, t);
      askLive(t, [j.reason || "按你的设置需要批准"], j.credits_est);
    });
    log("app", `已连接工作台后端 · gflow ${s.engine.running ? "运行中" : "未运行"} · 近期任务 ${s.tasks.length} 个`, s.engine.running ? "ok" : "bad");
  }).catch(() => log("app", "连不上工作台后端", "bad"));
  connect();
  setInterval(refreshState, 3000);
})();
