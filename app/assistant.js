/* Flow 工作台 · 导演助手
 * 右栏「✦ 助手」：和本机已登录的智能体（Antigravity / Claude Code / Codex …，或模型 API）对话，
 * 回答里的「提示词卡片」可以一键填入创作区、核价、生成、加入分镜；能看图、看片点评、写下一镜；
 * 打开「动手」后，助手可以自己调用工作台工具（花积分照样要你按住批准）。
 * 后端接口见 backend/src/studio/ai/routes.py。
 */
(function () {
  if (typeof DEMO !== "undefined" && DEMO) return;
  const FS = window.FS; if (!FS) return;
  const pane = $("#paneAI"); if (!pane) return;

  // ---------- 小工具 ----------
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const MODE_ZH = { t2v: "文生视频", i2v: "图生视频", r2v: "参考图生视频", t2i: "生图" };
  const ICON = {
    tools: '<svg viewBox="0 0 16 16"><path d="M10.2 2.4a3.2 3.2 0 0 0-3.9 4.1L2.6 10.2a1.4 1.4 0 0 0 2 2l3.7-3.7a3.2 3.2 0 0 0 4.1-3.9l-1.9 1.9-1.8-.4-.4-1.8z"/></svg>',
    hist: '<svg viewBox="0 0 16 16"><path d="M2.5 8a5.5 5.5 0 1 0 1.6-3.9M2.5 2.8v2.6h2.6M8 5v3.2l2.1 1.3"/></svg>',
    plus: '<svg viewBox="0 0 16 16"><path d="M12.5 8.6V13a1 1 0 0 1-1 1h-8a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h4.4M11.3 2.2l2.5 2.5L8.4 10H5.9V7.6z"/></svg>',
    send: '<svg viewBox="0 0 16 16"><path d="M8 13V3M3.8 7.2L8 3l4.2 4.2"/></svg>',
    stop: '<svg viewBox="0 0 10 10"><rect x="1" y="1" width="8" height="8" rx="1.5"/></svg>',
    clip: '<svg viewBox="0 0 16 16"><path d="M13 7.6l-5 5a3.2 3.2 0 0 1-4.6-4.6l5.4-5.4a2.1 2.1 0 0 1 3 3L6.5 10.9a1 1 0 0 1-1.4-1.4l4.6-4.6"/></svg>',
    gear: '<svg viewBox="0 0 16 16"><path d="M8 5.6a2.4 2.4 0 1 0 0 4.8 2.4 2.4 0 0 0 0-4.8z"/><path d="M6.9 1.8h2.2l.3 1.6 1.2.5 1.3-.9 1.6 1.6-.9 1.3.5 1.2 1.6.3v2.2l-1.6.3-.5 1.2.9 1.3-1.6 1.6-1.3-.9-1.2.5-.3 1.6H6.9l-.3-1.6-1.2-.5-1.3.9-1.6-1.6.9-1.3-.5-1.2-1.6-.3V6.9l1.6-.3.5-1.2-.9-1.3 1.6-1.6 1.3.9 1.2-.5z"/></svg>',
    wrench: '<svg viewBox="0 0 16 16"><path d="M10.2 2.4a3.2 3.2 0 0 0-3.9 4.1L2.6 10.2a1.4 1.4 0 0 0 2 2l3.7-3.7a3.2 3.2 0 0 0 4.1-3.9l-1.9 1.9-1.8-.4-.4-1.8z"/></svg>',
  };
  const AV = { agy: "A", claude: "C", codex: "X", dsh: "D", gemini: "G", kimi: "K", qwen: "Q", opencode: "O", "cursor-agent": "Cu", traecli: "T" };
  const TOOL_ZH = { flow_status: "看额度", flow_quote: "核价", flow_generate_video: "生成视频", flow_generate_image: "生图",
    flow_job: "查进度", flow_media: "翻作品", flow_grab_frame: "抓帧", Read: "看图" };
  // 各家写法不同：mcp__flow-studio__flow_quote（Claude）/ Run mcp_flow-studio_flow_quote（Antigravity）/ flow_quote（Codex）
  const toolName = n => { const raw = String(n || ""), m = raw.match(/flow_(?:status|quote|generate_video|generate_image|job|media|grab_frame)/); const k = m ? m[0] : raw; return TOOL_ZH[k] || k || "工具"; };

  async function api(url, opt) { return FS.call(url, opt); }
  const put = (u, b) => api(u, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(b || {}) });

  // ---------- 状态 ----------
  let cfg = null;               // /api/ai/config
  let session = null;           // {id, title, messages}
  let streaming = null;         // {ctrl, ...}
  let atts = [];                // 待发送的附件 [{kind, id, path, label, look, thumb}]
  const cardJobs = new Map();   // 卡片 → 生成出来的任务

  // ---------- 外壳 ----------
  pane.innerHTML = `<div class="ai-wrap">
    <div class="ai-h">
      <button class="ai-agent" id="aiAgent" aria-haspopup="menu" title="换一个智能体或模型"><span class="ai-av">✦</span><span class="nm">导演助手</span><span class="md"></span><i class="ai-dot"></i><span class="chev">⌄</span></button>
      <span class="sp"></span>
      <button class="ai-ib" id="aiTools" aria-pressed="false" title="让助手动手：自己核价、生成、抓帧（花积分仍需你按住批准）">${ICON.wrench}</button>
      <button class="ai-ib" id="aiHist" aria-haspopup="menu" title="历史对话">${ICON.hist}</button>
      <button class="ai-ib" id="aiNew" title="新对话">${ICON.plus}</button>
    </div>
    <div class="ai-scroll" id="aiScroll"><div class="ai-list" id="aiList"></div></div>
    <button class="ai-jump" id="aiJump">↓ 新内容</button>
    <div class="ai-comp">
      <div class="ai-atts" id="aiAtts"></div>
      <div class="ai-box" id="aiBox">
        <textarea id="aiIn" rows="1" placeholder="想拍什么？一句话就行，也可以拖图片或作品进来"></textarea>
        <div class="ai-row"><button class="ai-ib" id="aiAttach" aria-haspopup="menu" title="附上首帧、选中的作品，或让助手看片">${ICON.clip}</button><span class="ctx" id="aiCtx"></span><span class="sp"></span><button class="ai-send" id="aiSend" disabled title="发送  ↩">${ICON.send}</button></div>
      </div>
      <div class="ai-hint"><kbd>↩</kbd> 发送 · <kbd>⇧↩</kbd> 换行 · 在创作区按 <kbd>⌘J</kbd> 让助手润色</div>
    </div></div>`;
  const list = $("#aiList"), scroller = $("#aiScroll"), input = $("#aiIn"), sendBtn = $("#aiSend");

  // ---------- 配置与当前智能体 ----------
  function curRoute() { return cfg?.config?.route || { kind: "agent", agent: "agy", model: "default" }; }
  function curAgent() { const r = curRoute(); return r.kind === "agent" ? (cfg?.agents || []).find(a => a.id === r.agent) : null; }
  function agentTitle() {
    const r = curRoute();
    if (r.kind === "api") { const a = cfg?.config?.api || {}; const p = (cfg?.presets || []).find(x => x.id === a.provider); return [p?.label || "模型 API", a.model || ""]; }
    const a = curAgent(); return [a?.label || r.agent, r.model && r.model !== "default" ? r.model : ""];
  }
  function renderHead() {
    const [nm, md] = agentTitle(), r = curRoute(), a = curAgent();
    const b = $("#aiAgent");
    b.querySelector(".ai-av").textContent = r.kind === "api" ? "API" : (AV[r.agent] || "✦");
    b.querySelector(".nm").textContent = nm; b.querySelector(".md").textContent = md;
    const dot = b.querySelector(".ai-dot");
    const ok = r.kind === "api" ? (cfg?.has_key || (cfg?.config?.api?.provider === "ollama")) : a && a.installed && a.auth !== "failed";
    dot.className = "ai-dot " + (ok ? "ok" : a && !a.installed ? "bad" : "warn");
    dot.title = r.kind === "api" ? (ok ? "已配置密钥" : "还没填密钥") : !a ? "" : !a.installed ? "这台电脑上没找到" : a.auth === "verified" ? "测试通过" : a.auth === "failed" ? "上次测试失败" : "看起来已登录";
    const tb = $("#aiTools"); tb.setAttribute("aria-pressed", String(!!cfg?.config?.tools)); tb.hidden = !cfg?.tools_available;
    renderCtx();
  }
  async function loadConfig() { try { cfg = await api("/api/ai/config"); } catch (e) { cfg = null; } renderHead(); return cfg; }

  // 输入框下面那行：当前会带上的创作区设置
  function renderCtx() {
    const m = MODELS[st.model];
    const c = st.mode === "t2i" ? "生图 · 不扣点" : `${MODE_ZH[st.mode] || st.mode} · ${m?.n || st.model} · ${st.dur} 秒 · ${m?.res ? st.res : (m?.fixed || "")}`;
    $("#aiCtx").textContent = "带上创作区：" + c;
  }

  function context() {
    const models = Object.entries(MODELS).filter(([, m]) => !m.avail || m.avail()).map(([id, m]) => ({
      id, label: m.n, modes: m.ref ? "t2v / i2v / r2v" : "t2v / i2v", durations: `${m.dur[0]}–${m.dur[1]} 秒`,
      res: m.res ? "360p / 720p" : (m.fixed || "720p"), price: typeof m.pl === "function" ? m.pl() : m.pl }));
    const S = FS.S();
    return {
      composer: { mode: st.mode, model: st.model, duration: st.dur, aspect: st.ar, resolution: st.res, count: st.n, prompt: $("#prompt").value.slice(0, 600) },
      models, characters: (FS.characters() || []).map(c => c.name).filter(Boolean),
      budget: S ? { today: S.budget.today, cap: S.budget.settings.daily_cap, balance: typeof balance !== "undefined" ? balance : null } : undefined,
    };
  }

  // ---------- 渲染：Markdown（安全的小子集）+ 卡片 ----------
  function inline(s) {
    return esc(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  }
  function mdBlock(src) {
    const out = []; let listT = null;
    const close = () => { if (listT) { out.push(`</${listT}>`); listT = null; } };
    const lines = src.split("\n");
    for (let i = 0; i < lines.length; i++) {
      const ln = lines[i];
      const fence = ln.match(/^```(\w*)\s*$/);
      if (fence) { close(); const buf = []; i++; while (i < lines.length && !/^```\s*$/.test(lines[i])) buf.push(lines[i++]); out.push(`<pre>${esc(buf.join("\n"))}</pre>`); continue; }
      const h = ln.match(/^#{1,6}\s+(.*)/); if (h) { close(); out.push(`<h4>${inline(h[1])}</h4>`); continue; }
      if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(ln)) { close(); out.push('<hr>'); continue; }
      const li = ln.match(/^\s*(?:[-*•]|(\d+)[.)])\s+(.*)/);
      if (li) { const t = li[1] ? "ol" : "ul"; if (listT !== t) { close(); out.push(`<${t}>`); listT = t; } out.push(`<li>${inline(li[2])}</li>`); continue; }
      if (!ln.trim()) { close(); continue; }
      close(); out.push(`<p>${inline(ln)}</p>`);
    }
    close();
    return out.join("").replace(/<\/p><p>/g, "<br>");
  }
  // 把回答切成：普通文字 / 完整卡片 / 正在写的卡片
  function segments(text) {
    const segs = []; const re = /```flow\s*\n?([\s\S]*?)```/g; let last = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > last) segs.push({ t: "md", s: text.slice(last, m.index) });
      let card = null; try { card = JSON.parse(m[1]); } catch (e) { }
      segs.push(card ? { t: "card", card } : { t: "md", s: "```\n" + m[1] + "```" });
      last = re.lastIndex;
    }
    const rest = text.slice(last), open = rest.indexOf("```flow");
    if (open >= 0) { if (open) segs.push({ t: "md", s: rest.slice(0, open) }); segs.push({ t: "skel" }); }
    else if (rest) segs.push({ t: "md", s: rest });
    return segs;
  }

  function estCost(c) {
    if (c.mode === "t2i" || c.type === "rewrite") return 0;
    const m = MODELS[c.model] || MODELS[st.model]; if (!m) return null;
    const p = m.price(c.duration || st.dur, c.resolution || st.res); return p == null ? null : p * (c.count || 1);
  }

  function cardEl(c, msgId, idx) {
    const key = `${msgId}:${idx}`;
    if (c.type === "storyboard") return storyEl(c, key);
    const el = document.createElement("div"); el.className = "fcard"; el.dataset.key = key;
    const cost = estCost(c);
    const isRw = c.type === "rewrite";
    el.innerHTML = `<div class="hd"><span class="mode">${isRw ? "改写" : esc(MODE_ZH[c.mode] || c.mode || "视频")}</span><span class="tt">${esc(c.title || (isRw ? "润色后的提示词" : "镜头"))}</span>${isRw ? "" : `<span class="cost" title="估算，以核价为准">${cost == null ? "待核价" : cost ? "约 " + cost + " 点" : "不扣点"}</span>`}</div>
      <div class="pt" title="点一下可以直接改">${esc(c.prompt || "")}</div>
      ${c.prompt_zh ? `<div class="lang"><button class="on" data-l="en">英文（给 Flow）</button><button data-l="zh">中文意思</button></div>` : ""}
      ${isRw ? "" : `<div class="meta">${[MODELS[c.model]?.n || c.model, c.duration && `${c.duration} 秒`, c.aspect, c.resolution, (c.count || 1) > 1 && `×${c.count}`].filter(Boolean).map(x => `<span>${esc(x)}</span>`).join("")}</div>`}
      ${c.why ? `<div class="why">${esc(c.why)}</div>` : ""}
      <div class="acts2">${isRw
        ? `<button class="btn pri" data-a="replace">替换原文</button><button class="btn" data-a="fill">填入创作区</button><button class="btn" data-a="copy">复制</button>`
        : `<button class="btn" data-a="fill">填入</button>${c.mode === "t2i" ? "" : `<button class="btn" data-a="quote">核价</button>`}<button class="btn" data-a="story">＋分镜</button><span class="sp"></span><button class="btn pri" data-a="gen">生成</button>`}</div>`;
    const pt = el.querySelector(".pt");
    let lang = "en";
    pt.onclick = () => { if (lang !== "en") return; pt.contentEditable = "true"; pt.focus(); };
    pt.onblur = () => { pt.contentEditable = "false"; c.prompt = pt.textContent.trim(); };
    el.querySelectorAll(".lang button").forEach(b => b.onclick = () => {
      if (pt.isContentEditable) pt.blur();
      lang = b.dataset.l; el.querySelectorAll(".lang button").forEach(x => x.classList.toggle("on", x === b));
      pt.textContent = lang === "en" ? c.prompt : c.prompt_zh;
    });
    el.querySelectorAll("[data-a]").forEach(b => b.onclick = () => cardAct(b.dataset.a, c, el));
    if (cardJobs.has(key)) watchJob(el, cardJobs.get(key));
    return el;
  }

  function storyEl(c, key) {
    const el = document.createElement("div"); el.className = "fcard sbc"; el.dataset.key = key;
    const shotsC = c.shots || [];
    const tot = shotsC.reduce((a, s) => a + (s.duration || 6), 0);
    const cost = shotsC.reduce((a, s) => a + (estCost({ model: "omni-1.2-flash", duration: s.duration || 6, resolution: c.resolution || st.res }) || 0), 0);
    el.innerHTML = `<div class="hd"><span class="mode">分镜</span><span class="tt">${esc(c.title || "分镜")}</span><span class="cost">${shotsC.length} 镜 · ${tot} 秒 · 约 ${cost} 点</span></div>
      <div class="shots">${shotsC.map((s, i) => `${i ? `<div class="lk ${s.link === "cut" ? "" : "cont"}">${s.link === "cut" ? "✂ 硬切" : "⟶ 接上一镜末帧"}</div>` : ""}
        <div class="sh"><span class="no">${i + 1}</span><span class="tx"><b>${esc(s.title || `第 ${i + 1} 镜`)}</b><span title="${esc(s.prompt || "")}">${esc(s.prompt_zh || s.prompt || "")}</span></span><span class="d">${s.duration || 6} 秒</span></div>`).join("")}</div>
      <div class="acts2"><button class="btn" data-a="copy">复制全部</button><span class="sp"></span><button class="btn pri" data-a="storyAll">放进分镜时间轴</button></div>`;
    el.querySelectorAll("[data-a]").forEach(b => b.onclick = () => cardAct(b.dataset.a, c, el));
    return el;
  }

  // ---------- 卡片动作 ----------
  function fill(c) {
    if (c.type === "rewrite") { $("#prompt").value = c.prompt || ""; sync(); return true; }
    const mode = MODE_ZH[c.mode] ? c.mode : "t2v";
    FS.setExtend?.(null);
    setView("create");
    if (st.mode !== mode) setMode(mode);
    if (c.model && MODELS[c.model] && (!MODELS[c.model].avail || MODELS[c.model].avail())) st.model = c.model;
    if (c.duration) st.dur = +c.duration;
    if (c.aspect === "16:9" || c.aspect === "9:16") st.ar = c.aspect;
    if (c.resolution === "360p" || c.resolution === "720p") st.res = c.resolution;
    if (c.count) st.n = Math.max(1, Math.min(4, +c.count));
    st.quoted = null;
    $("#prompt").value = c.prompt || "";
    sync(); renderCtx();
    const comp = $("#comp .card") || $("#comp"); comp?.classList.remove("comp-flash"); void comp?.offsetWidth; comp?.classList.add("comp-flash");
    return true;
  }
  async function cardAct(a, c, el) {
    if (a === "copy") {
      const t = c.type === "storyboard" ? (c.shots || []).map((s, i) => `${i + 1}. ${s.prompt}`).join("\n") : c.prompt;
      navigator.clipboard?.writeText(t || ""); return toast("已复制");
    }
    if (a === "replace") {
      const ta = $("#prompt"), r = polishRange;
      if (r && ta.value.slice(r[0], r[1]) === r[2]) ta.value = ta.value.slice(0, r[0]) + c.prompt + ta.value.slice(r[1]); else ta.value = c.prompt;
      polishRange = null; sync(); setView("create"); ta.focus(); return toast("已替换创作区里的提示词");
    }
    if (a === "fill") { fill(c); return toast("已填入创作区，可以再改改"); }
    if (a === "quote") { fill(c); $("#quote").click(); return; }
    if (a === "story") {
      shots.push({ p: c.prompt, d: c.duration || 6, seed: Math.floor(Math.random() * 997) });
      FS.renderStory?.();
      return FS.toastAct(`已加入分镜（第 ${shots.length} 镜）`, "去看看", () => setView("story"));
    }
    if (a === "storyAll") {
      const start = shots.length;
      (c.shots || []).forEach((s, i) => {
        if (start + i > 0) links[start + i - 1] = s.link !== "cut";
        shots.push({ p: s.prompt, d: s.duration || 6, seed: Math.floor(Math.random() * 997) });
      });
      if (c.aspect === "16:9" || c.aspect === "9:16") st.ar = c.aspect;
      if (c.resolution === "360p" || c.resolution === "720p") st.res = c.resolution;
      const h2 = $(".sb-h h2"); if (h2 && c.title) h2.textContent = "分镜 · " + c.title;
      setView("story"); FS.renderStory?.();
      return toast(`已放进分镜时间轴：${(c.shots || []).length} 镜。检查一下，点「一键串联生成」开拍`);
    }
    if (a === "gen") {
      fill(c);
      if ((c.mode === "i2v" || c.mode === "r2v") && !$("#wA")._it?.path) {
        $("#wA").classList.add("drop"); setTimeout(() => $("#wA").classList.remove("drop"), 1400);
        return toast("这是图生视频：先放一张首帧（从作品拖进来，或用「写下一镜」）");
      }
      FS.keepPane = true; pendingCard = el;
      try { await submit(); } finally { FS.keepPane = false; setTimeout(() => { pendingCard = null; }, 500); }
    }
  }

  // 卡片上实时跟进它生成出来的任务
  let pendingCard = null;
  FS.onJob = t => { if (!pendingCard) return; cardJobs.set(pendingCard.dataset.key, t); watchJob(pendingCard, t); pendingCard = null; };
  function watchJob(el, t) {
    let live = el.querySelector(".live");
    if (!live) { live = document.createElement("div"); live.className = "live"; el.querySelector(".acts2").before(live); }
    clearInterval(el._iv);
    const ZH = { queued: "排队", preparing: "准备", submitted: "已提交", generating: "生成中", done: "完成", failed: "失败", unknown: "结果不明", cancelled: "已取消" };
    const tick = () => {
      let c = t; while (c.retriedBy) c = c.retriedBy;
      const end = c.end;
      live.className = "live" + (end === "done" ? " ok" : end && end !== "undo" ? " bad" : "");
      const prog = end ? 1 : c.pending ? .03 : ({ queued: .08, preparing: .2, submitted: .35, generating: .35 + .6 * (c.prog || 0) }[c.stage] || .05);
      const txt = c.pending ? `${c.pendLeft ?? 3} 秒后进入队列` : end === "undo" ? "已撤回，没有扣点" : end === "rejected" ? "没有提交（看右侧原因）" : end ? (ZH[end] || end) : c.approval ? "等你批准" : c.waiting ? `节奏控制，还要等 ${c.waiting} 秒` : `${ZH[c.stage] || "排队"} · 已 ${c.sec} 秒`;
      const bad = end && end !== "done";
      live.innerHTML = `<span>${esc(txt)}</span>${bad ? '<span style="flex:1"></span>' : `<span class="bar"><i style="width:${Math.round(prog * 100)}%"></i></span>`}${c.pending ? '<button data-x="undo">撤回</button>' : end === "done" ? '<button data-x="see">看片</button><button data-x="review">点评</button>' : '<button data-x="show">进度</button>'}`;
      live.querySelector('[data-x="undo"]')?.addEventListener("click", () => undo(c));
      live.querySelector('[data-x="show"]')?.addEventListener("click", () => { openId = c.id; setRP("act"); renderFeed(); });
      live.querySelector('[data-x="see"]')?.addEventListener("click", () => { const x = items.find(i => (c.mediaIds || []).includes(i.flowId)); if (x) { const tl = [...$$("#wall .tile")].find(b => b._it === x); if (tl) { select(tl, true); quicklook(tl); } } });
      live.querySelector('[data-x="review"]')?.addEventListener("click", () => { const x = items.find(i => (c.mediaIds || []).includes(i.flowId)); if (x) FSA.review(x); });
      if (end && end !== "undo" && !c.pending) clearInterval(el._iv);
    };
    tick(); el._iv = setInterval(tick, 1000);
  }

  // ---------- 消息 ----------
  function attHTML(a) {
    const src = a.thumb || (a.kind === "media" && a.id ? `/api/media/${a.id}/thumb?w=96` : "");
    return `<span class="att${a.look ? " look" : ""}">${src ? `<img src="${esc(src)}" alt="">` : ""}<span>${esc(a.label || "附件")}</span></span>`;
  }
  function userEl(m) {
    const el = document.createElement("div"); el.className = "msg mu";
    el.innerHTML = `${(m.attachments || []).length ? `<div class="atts">${m.attachments.map(attHTML).join("")}</div>` : ""}<div class="bub"></div>`;
    el.querySelector(".bub").textContent = m.content; return el;
  }
  function asstEl(m) {
    const el = document.createElement("div"); el.className = "msg ma"; el.dataset.id = m.id || "";
    el.innerHTML = `<div class="who"><span class="ai-av">✦</span><b>${esc(m.agent || "助手")}</b>${m.tools_on ? " · 可动手" : ""}</div>
      <details class="think" hidden><summary><span class="chev">▸</span><span class="lb">思考过程</span></summary><div class="tx"></div></details>
      <div class="tools"></div><div class="body"></div><div class="tail"></div>
      <div class="mfoot"><button data-f="copy">复制</button><button data-f="retry">重新回答</button><span class="tm"></span></div>`;
    el.querySelector('[data-f="copy"]').onclick = () => { navigator.clipboard?.writeText(el._text || ""); toast("已复制"); };
    el.querySelector('[data-f="retry"]').onclick = () => retry(el);
    paintAsst(el, m, true);
    return el;
  }
  function paintAsst(el, m, final) {
    el._text = m.content || "";
    const th = el.querySelector(".think");
    if (m.think) {
      th.hidden = false; th.querySelector(".tx").textContent = m.think;
      th.querySelector(".lb").innerHTML = final ? (m.thinkSec ? `思考了 ${m.thinkSec} 秒` : "思考过程") : `<span class="shim">正在思考${m.thinkSec ? " · " + m.thinkSec + " 秒" : "…"}</span>`;
    }
    const tl = el.querySelector(".tools");
    tl.innerHTML = (m.tools || []).map(t => `<div class="tool ${t.status}"><svg viewBox="0 0 16 16">${t.status === "running" ? '<circle cx="8" cy="8" r="5.5" stroke-dasharray="20 14"/>' : '<path d="M10.2 2.4a3.2 3.2 0 0 0-3.9 4.1L2.6 10.2a1.4 1.4 0 0 0 2 2l3.7-3.7a3.2 3.2 0 0 0 4.1-3.9l-1.9 1.9-1.8-.4-.4-1.8z"/>'}</svg>${esc(toolName(t.name))}<span class="tst">${{ running: "进行中", done: "完成", failed: "失败" }[t.status] || ""}</span></div>`).join("");
    const body = el.querySelector(".body");
    body.innerHTML = "";
    // 卡片按内容缓存：流式重画时复用同一个节点，入场动画只播一次，卡片上的编辑和生成进度也不会丢
    const prev = el._cards || {}, next = {};
    segments(m.content || "").forEach((sg, i) => {
      if (sg.t === "md") { const d = document.createElement("div"); d.innerHTML = mdBlock(sg.s); body.append(...d.childNodes); }
      else if (sg.t === "card") {
        const k = i + ":" + JSON.stringify(sg.card);
        let node = prev[k];
        if (node) node.classList.remove("born");   // 重新插回 DOM 会让动画从头播，复用的就不再播
        else { node = cardEl(sg.card, m.id || "live", i); node.classList.add("born"); node.addEventListener("animationend", () => node.classList.remove("born"), { once: true }); }
        next[k] = node; body.append(node);
      }
      else { const sk = document.createElement("div"); sk.className = "fcard skel"; sk.innerHTML = `<span class="lab shim">正在写提示词卡片…</span><div class="ln" style="width:92%"></div><div class="ln" style="width:76%"></div><div class="ln" style="width:58%"></div>`; body.append(sk); }
    });
    el._cards = next;
    if (!final && !(m.content || "").trim() && !m.think && !(m.tools || []).length) body.innerHTML = `<p><span class="shim">${esc(m.agent || "助手")} 正在连上…</span></p>`;
    if (!final) { const last = body.lastElementChild; if (last && !last.classList.contains("fcard")) { const c = document.createElement("span"); c.className = "caret"; last.append(c); } }
    const tail = el.querySelector(".tail");
    tail.innerHTML = m.error ? `<div class="err"><span></span><div class="row"><button class="btn" data-x="retry">再试一次</button><button class="btn" data-x="set">换一个智能体</button></div></div>` : m.stopped ? `<div class="stopped">已停止</div>` : "";
    if (m.error) {
      tail.querySelector(".err span").textContent = m.error;
      tail.querySelector('[data-x="retry"]').onclick = () => retry(el);
      tail.querySelector('[data-x="set"]').onclick = () => prefsOpen("ai");
    }
    el.querySelector(".tm").textContent = final && m.ms ? `${(m.ms / 1000).toFixed(1)} 秒` : "";
  }

  function emptyState() {
    const [nm] = agentTitle();
    list.innerHTML = `<div class="ai-empty"><div class="ai-orb">✦</div><h3>导演助手</h3>
      <p>用 ${esc(nm)} 帮你写提示词、拆分镜、看片点评。回答里的卡片能直接填入、核价、生成。</p>
      <div class="ai-sugg">
        <button data-s="一句话变镜头"><i>🎬</i><b>一句话变镜头</b><span>说个画面，写成 Flow 能拍好的提示词</span></button>
        <button data-s="拆分镜"><i>🎞️</i><b>拆成分镜</b><span>讲个小故事，拆成能接上的 3–5 镜</span></button>
        <button data-s="润色"><i>✍️</i><b>润色创作区</b><span>把创作区那句改写得更专业</span></button>
        <button data-s="看片"><i>👀</i><b>看片点评</b><span>选中一条成片，让它挑毛病、给下一版</span></button>
      </div></div>`;
    list.querySelectorAll("[data-s]").forEach(b => b.onclick = () => suggest(b.dataset.s));
  }
  function suggest(k) {
    if (k === "一句话变镜头") { input.value = "雪夜里，一只红狐停下脚步回头看镜头"; autosize(); input.focus(); input.setSelectionRange(0, input.value.length); return; }
    if (k === "拆分镜") { input.value = "帮我拆成 4 镜：清晨的渔村，老人推船出海，海鸥掠过，最后船消失在雾里"; autosize(); input.focus(); return; }
    if (k === "润色") return polish();
    if (k === "看片") { const it = sel?._it; if (it?.mediaId && it.d) return FSA.review(it); toast("先在作品里选中一条视频"); }
  }

  function renderSession() {
    list.innerHTML = "";
    if (!session || !session.messages.length) return emptyState();
    session.messages.forEach(m => list.append(m.role === "user" ? userEl(m) : asstEl(m)));
    scrollEnd(true);
  }

  // ---------- 滚动 ----------
  let stick = true;
  scroller.addEventListener("scroll", () => { stick = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 60; $("#aiJump").classList.toggle("on", !stick && !!streaming); });
  function scrollEnd(force) { if (force || stick) { scroller.scrollTop = scroller.scrollHeight; } }
  $("#aiJump").onclick = () => { stick = true; scrollEnd(true); $("#aiJump").classList.remove("on"); };

  // ---------- 发送（POST + 流式读取 SSE） ----------
  function autosize() { input.style.height = "auto"; input.style.height = Math.min(160, input.scrollHeight) + "px"; sendBtn.disabled = !streaming && !input.value.trim(); }
  input.addEventListener("input", autosize);
  input.addEventListener("keydown", e => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!streaming) send(); }
    if (e.key === "Escape" && streaming) { e.preventDefault(); stop(); }
  });
  sendBtn.onclick = () => streaming ? stop() : send();

  function setStreaming(on) {
    sendBtn.classList.toggle("stop", on); sendBtn.innerHTML = on ? ICON.stop : ICON.send; sendBtn.title = on ? "停止  Esc" : "发送  ↩";
    sendBtn.disabled = !on && !input.value.trim();
  }

  async function send(textArg, opts = {}) {
    const text = (textArg ?? input.value).trim();
    if (!text || streaming) return;
    if (!cfg) await loadConfig();
    const useAtts = opts.atts || atts.slice();
    if (textArg == null) { input.value = ""; autosize(); }
    atts = []; renderAtts();
    if (!session || !session.messages.length) list.innerHTML = "";
    const um = { role: "user", content: text, attachments: useAtts.map(a => ({ label: a.label, kind: a.kind, id: a.id, look: a.look, thumb: a.thumb })) };
    list.append(userEl(um)); stick = true; scrollEnd(true);
    const m = { id: "live", role: "assistant", content: "", think: "", tools: [], agent: agentTitle().filter(Boolean).join(" · "), tools_on: !!cfg?.config?.tools };
    const el = asstEl(m); paintAsst(el, m, false); list.append(el); scrollEnd(true);
    const ctrl = new AbortController(); streaming = { ctrl, el, m };
    setStreaming(true);
    const t0 = Date.now(); let thinkStart = 0, thinkEnd = 0, finished = false;
    const thinkSecs = () => thinkStart ? Math.max(1, Math.round(((thinkEnd || Date.now()) - thinkStart) / 1000)) : 0;
    let raf = 0; const repaint = () => { if (raf || finished) return; raf = requestAnimationFrame(() => { raf = 0; if (finished) return; m.thinkSec = thinkSecs(); paintAsst(el, m, false); scrollEnd(); }); };
    const thinkTimer = setInterval(() => { if (m.think && !m.content) repaint(); }, 1000);
    try {
      const r = await fetch("/api/ai/chat", { method: "POST", headers: { "content-type": "application/json" }, signal: ctrl.signal,
        body: JSON.stringify({ text, session_id: session?.id || null, context: context(),
          attachments: useAtts.map(a => ({ kind: a.kind, id: a.id, path: a.path, label: a.label, look: !!a.look })) }) });
      if (!r.ok) { const b = await r.json().catch(() => ({})); throw new Error(b.detail || r.statusText); }
      const reader = r.body.getReader(), dec = new TextDecoder(); let buf = "";
      for (;;) {
        const { value, done } = await reader.read(); if (done) break;
        buf += dec.decode(value, { stream: true }).replace(/\r\n/g, "\n");
        let i;
        while ((i = buf.indexOf("\n\n")) >= 0) {
          const block = buf.slice(0, i); buf = buf.slice(i + 2);
          let ev = "message", data = "";
          block.split("\n").forEach(l => { if (l.startsWith("event:")) ev = l.slice(6).trim(); else if (l.startsWith("data:")) data += l.slice(5).trim(); });
          if (!data) continue;
          const d = JSON.parse(data);
          if (ev === "session") { if (!session || session.id !== d.id) session = { id: d.id, title: d.title, messages: session?.messages || [] }; session.messages.push(d.user); m.agent = d.agent; FS.store.set("ai.session", d.id); }
          else if (ev === "ai") {
            if (d.t === "text") { m.content += d.d; if (thinkStart && !thinkEnd) thinkEnd = Date.now(); }
            else if (d.t === "think") { if (!thinkStart) thinkStart = Date.now(); m.think += d.d; }
            else if (d.t === "tool") { const o = m.tools.find(x => x.id === d.id); o ? (o.status = d.status) : m.tools.push({ id: d.id, name: d.name, status: d.status }); if (d.status !== "running") FS.refreshState?.(); }
            else if (d.t === "error") m.error = d.message;
            repaint();
          } else if (ev === "saved") { m.id = d.id; m.ms = d.ms; }
        }
      }
    } catch (e) {
      if (e.name === "AbortError") m.stopped = true; else m.error = "没连上助手：" + e.message;
    } finally {
      finished = true; cancelAnimationFrame(raf); clearInterval(thinkTimer);
      m.thinkSec = thinkSecs();
      m.ms = m.ms || (Date.now() - t0);
      if (m.id === "live") m.id = "l" + Date.now();
      el.dataset.id = m.id; paintAsst(el, m, true); scrollEnd();
      if (session) session.messages.push({ ...m });
      streaming = null; setStreaming(false); $("#aiJump").classList.remove("on");
      if (!m.error && !m.stopped && document.hidden === false && !$("#paneAI").offsetParent) toast("导演助手回答好了");
    }
  }
  function stop() { streaming?.ctrl.abort(); }
  function retry(el) {
    if (streaming) return;
    const idx = [...list.children].indexOf(el);
    const prevUser = [...list.children].slice(0, idx).reverse().find(x => x.classList.contains("mu"));
    const text = prevUser?.querySelector(".bub")?.textContent;
    if (text) send(text);
  }

  // ---------- 附件 ----------
  function renderAtts() {
    const box = $("#aiAtts"); box.innerHTML = atts.map((a, i) => attHTML(a).replace(/<\/span>$/, `<button class="x" data-i="${i}" aria-label="移除">×</button></span>`)).join("");
    box.querySelectorAll(".x").forEach(b => b.onclick = () => { atts.splice(+b.dataset.i, 1); renderAtts(); });
  }
  function addAtt(a) {
    if (atts.length >= 4) return toast("一次最多带 4 个附件");
    if (atts.some(x => x.kind === a.kind && x.id === a.id && x.path === a.path && !!x.look === !!a.look)) return;
    atts.push(a); renderAtts();
  }
  const attFromItem = (it, look) => it.mediaId
    ? { kind: "media", id: it.mediaId, label: (look ? "看片 · " : it.d ? "末帧 · " : "") + (it.t || "作品").slice(0, 10), look: !!look, thumb: it.thumb }
    : it.path ? { kind: "path", path: it.path, label: (it.t || "图片").slice(0, 10), thumb: null } : null;
  function attachMenu(anchor) {
    const w = $("#wA")._it, s = sel?._it;
    popover(anchor, [
      { h: "附上" },
      { l: "创作区的首帧", s: w ? (w.t || "").slice(0, 8) : "还没放", dis: !w, f: () => addAtt(attFromItem(w.mediaId ? w : { ...w, mediaId: null }, false) || {}) },
      { l: "选中的作品", s: s ? (s.t || "").slice(0, 8) : "先在作品里选一条", dis: !s?.mediaId, f: () => addAtt(attFromItem(s, false)) },
      { l: "看片：选中的视频（抽 3 帧）", s: "", dis: !(s?.mediaId && s.d), f: () => addAtt(attFromItem(s, true)) },
      { hr: 1 },
      { l: "从访达选文件…", s: "也可以直接拖进来", f: () => pickFile() },
    ]);
  }
  function pickFile() {
    const fi = document.createElement("input"); fi.type = "file"; fi.accept = "image/*,video/*";
    fi.onchange = () => fi.files?.length && FSA.dropFiles(fi.files); fi.click();
  }
  $("#aiAttach").onclick = e => attachMenu(e.currentTarget);
  // 从作品墙拖一条进来
  const box = $("#aiBox");
  pane.addEventListener("dragover", e => { if (typeof dragIt !== "undefined" && dragIt) { e.preventDefault(); box.classList.add("drop"); } });
  pane.addEventListener("dragleave", e => { if (!pane.contains(e.relatedTarget)) box.classList.remove("drop"); });
  pane.addEventListener("drop", e => { box.classList.remove("drop"); if (typeof dragIt !== "undefined" && dragIt) { e.preventDefault(); const a = attFromItem(dragIt, false); if (a) addAtt(a); dragIt = null; input.focus(); } });

  // ---------- 弹出菜单 ----------
  let popEl = null;
  function popover(anchor, rows) {
    closePop();
    const p = document.createElement("div"); p.className = "ai-pop"; p.setAttribute("role", "menu");
    rows.forEach(r => {
      if (r.h) { const h = document.createElement("h6"); h.textContent = r.h; p.append(h); return; }
      if (r.hr) { p.append(document.createElement("hr")); return; }
      const b = document.createElement("button"); b.setAttribute("role", "menuitem"); b.disabled = !!r.dis; if (r.on) b.classList.add("on");
      b.innerHTML = `${r.icon || ""}<span class="t"><span></span>${r.sub ? "<small></small>" : ""}</span>${r.s ? '<span class="s"></span>' : ""}`;
      b.querySelector(".t > span").textContent = r.l; if (r.sub) b.querySelector("small").textContent = r.sub; if (r.s) b.querySelector(".s").textContent = r.s;
      b.onclick = () => { closePop(); r.f && r.f(); };
      p.append(b);
    });
    document.body.append(p);
    const a = anchor.getBoundingClientRect(), pr = p.getBoundingClientRect();
    let left = Math.min(a.left, innerWidth - pr.width - 10), top = a.bottom + 6;
    if (top + pr.height > innerHeight - 10) top = Math.max(10, a.top - pr.height - 6);
    Object.assign(p.style, { left: Math.max(10, left) + "px", top: top + "px" });
    popEl = p; setTimeout(() => p.querySelector("button:not(:disabled)")?.focus(), 30);
    setTimeout(() => document.addEventListener("pointerdown", outside, true), 0);
  }
  function outside(e) { if (popEl && !popEl.contains(e.target)) closePop(); }
  function closePop() { popEl?.remove(); popEl = null; document.removeEventListener("pointerdown", outside, true); }
  document.addEventListener("keydown", e => { if (e.key === "Escape" && popEl) { e.stopPropagation(); closePop(); } }, true);

  $("#aiAgent").onclick = async e => {
    const anchor = e.currentTarget; await loadConfig();
    const r = curRoute(), rows = [{ h: "本机智能体（用你已登录的账号，免密钥）" }];
    (cfg?.agents || []).filter(a => a.installed).forEach(a => rows.push({
      l: a.label, sub: a.auth === "verified" ? `测试通过 · ${(a.last_test?.ms / 1000 || 0).toFixed(1)} 秒` : a.auth === "failed" ? "上次测试失败" : "看起来已登录",
      on: r.kind === "agent" && r.agent === a.id, f: () => setRoute({ kind: "agent", agent: a.id, model: "default" }) }));
    const cur = curAgent();
    if (r.kind === "agent" && cur && (cur.models || []).length > 1) {
      rows.push({ hr: 1 }, { h: `${cur.label} 的模型` });
      cur.models.slice(0, 12).forEach(md => rows.push({ l: md === "default" ? "跟随默认" : md, on: (r.model || "default") === md, f: () => setRoute({ ...r, model: md }) }));
    }
    const a = cfg?.config?.api || {}, p = (cfg?.presets || []).find(x => x.id === a.provider);
    rows.push({ hr: 1 }, { h: "模型 API" }, { l: `${p?.label || "API"} · ${a.model || ""}`, sub: cfg?.has_key || a.provider === "ollama" ? "已配置" : "还没填密钥", on: r.kind === "api",
      dis: !(cfg?.has_key || a.provider === "ollama"), f: () => setRoute({ kind: "api", model: "default" }) });
    rows.push({ hr: 1 }, { l: "管理智能体与 API…", icon: "", f: () => prefsOpen("ai") });
    popover(anchor, rows);
  };
  async function setRoute(route) { try { cfg = await put("/api/ai/config", { route }); renderHead(); if (!session?.messages?.length) emptyState(); toast(`现在由 ${agentTitle()[0]} 回答`); } catch (e) { toast(e.message); } }

  $("#aiTools").onclick = async () => {
    const on = !cfg?.config?.tools;
    try { cfg = await put("/api/ai/config", { tools: on }); renderHead(); toast(on ? "助手现在可以动手：核价、生成、抓帧。花积分照样要你按住批准" : "助手不再动手，只出主意"); } catch (e) { toast(e.message); }
  };
  $("#aiNew").onclick = () => { if (streaming) stop(); session = null; FS.store.set("ai.session", null); atts = []; renderAtts(); emptyState(); input.focus(); };
  $("#aiHist").onclick = async e => {
    const anchor = e.currentTarget; let ss = [];
    try { ss = await api("/api/ai/sessions"); } catch (err) { }
    const fmt = t => { const d = new Date(t * 1000), n = new Date(); return d.toDateString() === n.toDateString() ? d.toTimeString().slice(0, 5) : `${d.getMonth() + 1}/${d.getDate()}`; };
    const rows = [{ h: ss.length ? "最近的对话" : "还没有对话" }];
    ss.slice(0, 20).forEach(x => rows.push({ l: x.title, sub: x.preview.replace(/```flow[\s\S]*/, "（卡片）") || `${x.count} 条`, s: fmt(x.updated), on: session?.id === x.id, f: () => openSession(x.id) }));
    if (session?.id) rows.push({ hr: 1 }, { l: "删除当前对话", f: async () => { try { await api(`/api/ai/sessions/${session.id}`, { method: "DELETE" }); } catch (err) { } $("#aiNew").click(); toast("已删除"); } });
    popover(anchor, rows);
  };
  async function openSession(id) {
    if (streaming) stop();
    try { session = await api(`/api/ai/sessions/${id}`); FS.store.set("ai.session", id); renderSession(); }
    catch (e) { session = null; emptyState(); }
  }

  // ---------- 对外：看片、写下一镜、用图写一镜、润色、拖文件 ----------
  function openAI(focus = true) {
    if (rState !== "open") showR(true);
    if (!isNarrow?.(860) && rw < 400) { rw = 420; applyR(); }
    setRP("ai"); if (focus) setTimeout(() => input.focus(), 80);
  }
  let polishRange = null;
  function polish() {
    const ta = $("#prompt"); let a = ta.selectionStart, b = ta.selectionEnd;
    if (a === b) { a = 0; b = ta.value.length; }
    const text = ta.value.slice(a, b).trim();
    openAI(false);
    if (!text) { toast("创作区还没有提示词：先写一句，再按 ⌘J"); input.focus(); return; }
    polishRange = [a, b, ta.value.slice(a, b)];
    send(`把下面这段改写成能让 Flow 稳定出好效果的英文提示词，保留我的意图，补上镜头、光线和动作细节。用 rewrite 卡片给我：\n\n${text}`);
  }
  window.FSA = {
    open: openAI,
    review(it) {
      openAI(false);
      atts = []; addAtt(attFromItem(it, true));
      send(`看看这条成片（抽了开头、中间、结尾 3 帧）。先说哪里好、哪里要改（构图、动作、连贯、光线），再给一张改进后的卡片。${it.p ? "\n原提示词：" + it.p : ""}`);
    },
    nextShot(it) {
      openAI(false);
      FS.setWell("a", it, "末帧");
      atts = []; addAtt(attFromItem(it, false));
      send(`这是上一镜的末帧，已经放进创作区当首帧。接着往下拍一镜：写一张图生视频（i2v）卡片，动作要和上一镜自然接上。${it.p ? "\n上一镜的提示词：" + it.p : ""}`);
    },
    fromImage(it) {
      openAI(false);
      FS.setWell("a", it, null);
      atts = []; addAtt(attFromItem(it, false));
      send("用这张图做首帧写一镜图生视频（i2v）：描述从这张图开始发生什么。给我两个不同方向的卡片。");
    },
    polish,
    async dropFiles(files) {
      openAI();
      for (const f of [...files].slice(0, 4)) {
        if (!/\.(png|jpe?g|webp|mp4|mov|m4v|webm)$/i.test(f.name)) { toast("只收图片和视频"); continue; }
        const vid = /\.(mp4|mov|m4v|webm)$/i.test(f.name);
        try {
          const r = await fetch(`/api/uploads?name=${encodeURIComponent(f.name)}${vid ? "&frame=last" : ""}`, { method: "POST", body: f });
          const up = await r.json(); if (!r.ok) throw new Error(up.detail || r.statusText);
          const fr = vid ? up.frame : up;
          addAtt({ kind: "path", path: fr.path, label: (vid ? "末帧 · " : "") + f.name.slice(0, 12), thumb: fr.url });
        } catch (e) { toast("没放进来：" + e.message); }
      }
    },
  };

  // ⌘J：在创作区里 = 润色；其它地方 = 打开 / 收起助手
  document.addEventListener("keydown", e => {
    const mod = e.metaKey || e.ctrlKey;
    if (!(mod && (e.key === "j" || e.key === "J"))) return;
    e.preventDefault();
    if (document.activeElement === $("#prompt")) return polish();
    const on = !$("#paneAI").hidden && rState === "open";
    if (on && document.activeElement === input) setRP("act"); else openAI();
  });
  window.onRP = v => {
    setTimeout(() => $("#rpSeg")._place?.(), 60);   // 面板刚显示时宽度会变，滑块要重新对齐
    if (v === "ai") { renderCtx(); if (!cfg) loadConfig(); }
  };
  CMDS.push({ n: "打开导演助手", c: "和本机智能体对话写提示词", k: "⌘J", f: () => openAI() });
  CMDS.push({ n: "让助手润色创作区的提示词", c: "改写成更专业的英文提示词", k: "", f: () => polish() });

  // 创作区设置变了，输入框下面那行跟着变
  const _sync = sync; sync = function () { _sync(); renderCtx(); };

  // ======================= 设置：AI 助手 =======================
  const _renderPrefs = renderPrefs;
  let testing = {};
  renderPrefs = function () {
    if (pfTab !== "ai") return _renderPrefs();
    $$("#pfTabs button").forEach(b => b.classList.toggle("on", b.dataset.t === "ai"));
    $("#pfTitle").textContent = "AI 助手";
    const B = $("#pfBody");
    if (!cfg) { B.innerHTML = '<div class="note">正在读取…</div>'; loadConfig().then(() => pfTab === "ai" && renderPrefs()); return; }
    const C = cfg.config, r = C.route, a = C.api;
    const agents = cfg.agents || [];
    const pill = ag => !ag.installed ? '<span class="pill mute">没装</span>' : ag.auth === "verified" ? `<span class="pill ok">可用 · ${(ag.last_test.ms / 1000).toFixed(1)} 秒</span>` : ag.auth === "failed" ? '<span class="pill bad">测试失败</span>' : ag.auth === "ready" ? '<span class="pill warn">看起来已登录</span>' : '<span class="pill mute">没测过</span>';
    const sorted = [...agents].sort((x, y) => (y.installed - x.installed));
    B.innerHTML = `
      <div class="pg"><h5>谁来回答</h5><div class="box">${prRow("默认用", "本机智能体用你已登录的账号，不用填密钥；模型 API 要自己填密钥", `<div class="seg" id="aiKind"><span class="thumb"></span><button data-v="agent" class="${r.kind === "agent" ? "on" : ""}">本机智能体</button><button data-v="api" class="${r.kind === "api" ? "on" : ""}">模型 API</button></div>`)}
        ${prRow("让助手动手", "打开后，助手可以自己核价、生成、抓帧、查进度。花积分照样要你在工作台里按住批准，也受每日上限约束", swHTML("aiToolsSw", C.tools, !cfg.tools_available))}
        ${prRow("思考强度", "只对 Antigravity、Claude Code、Codex 有效；高一点更周到，但更慢", `<div class="seg" id="aiEffort"><span class="thumb"></span>${["", "low", "medium", "high"].map(v => `<button data-v="${v}" class="${(r.effort || "") === v ? "on" : ""}">${{ "": "默认", low: "低", medium: "中", high: "高" }[v]}</button>`).join("")}</div>`)}</div></div>
      <div class="pg"><h5>这台电脑上的智能体 · 走 ACP / 命令行，用你已登录的账号</h5><div class="box ai-agents">${sorted.map(ag => `
        <div class="row${ag.installed ? "" : " off"}" data-id="${ag.id}"><span class="ai-av">${esc(AV[ag.id] || ag.label[0])}</span>
          <div><div class="nm">${esc(ag.label)} ${pill(ag)} ${r.kind === "agent" && r.agent === ag.id ? '<span class="pill def">默认</span>' : ""}</div>
            <div class="ds">${esc(ag.note)}</div><div class="ai-test" id="t_${ag.id}">${ag.last_test && !ag.last_test.ok ? esc(ag.last_test.error || "") : ""}</div></div>
          <div class="ops">${ag.installed ? `<button class="btn" data-t="${ag.id}">${testing[ag.id] ? '<span class="spin"></span>' : "测试"}</button>${r.kind === "agent" && r.agent === ag.id ? "" : `<button class="btn" data-d="${ag.id}">设为默认</button>`}` : `<a class="note" href="${esc(ag.website)}" target="_blank" rel="noopener">怎么装</a>`}</div></div>`).join("")}</div></div>
      <div class="pg"><h5>模型 API · OpenAI 兼容接口</h5><div class="box">
        <div class="ai-presets">${cfg.presets.map(p => `<button data-p="${p.id}" class="${a.provider === p.id ? "on" : ""}" title="${esc(p.desc)}">${esc(p.label)}</button>`).join("")}</div>
        <div class="ai-field"><label>接口地址</label><input id="aiBase" value="${esc(a.base_url)}" spellcheck="false"></div>
        <div class="ai-field"><label>模型</label><input id="aiModel" value="${esc(a.model)}" spellcheck="false"></div>
        <div class="ai-field"><label>密钥 ${cfg.has_key ? `<span class="note">已保存 ${esc(cfg.api_key)}，留空表示不改</span>` : `<span class="note">只存在这台电脑上（权限 0600）</span>`}</label><input id="aiKey" type="password" placeholder="${cfg.has_key ? "••••••••（不改就留空）" : "粘贴 API 密钥"}" autocomplete="off"></div>
        ${prRow("能看图", "看片点评需要视觉模型", swHTML("aiVision", a.vision))}
        <div class="pr"><span class="ai-test" id="t_api"></span><span style="flex:1"></span><button class="btn" id="aiApiTest">测试</button><button class="btn pri" id="aiApiSave">保存</button></div></div></div>
      <div class="note" style="padding:0 4px">对话记录存在这台电脑的工作台目录里。助手只读你附上的图片和创作区设置，不会翻你的其它文件。</div>`;
    segInit($("#aiKind"), v => save({ route: { kind: v, model: "default" } }));
    segInit($("#aiEffort"), v => save({ route: { effort: v } }));
    const sw = $("#aiToolsSw"); if (sw) sw.onclick = () => save({ tools: !C.tools });
    const vs = $("#aiVision"); vs.onclick = () => { vs.setAttribute("aria-checked", String(vs.getAttribute("aria-checked") !== "true")); };
    B.querySelectorAll("[data-d]").forEach(b => b.onclick = () => save({ route: { kind: "agent", agent: b.dataset.d, model: "default" } }));
    B.querySelectorAll("[data-t]").forEach(b => b.onclick = async () => {
      const id = b.dataset.t; testing[id] = true; renderPrefs();
      try { const res = await api(`/api/ai/agents/${id}/test`, { method: "POST" }); toast(res.ok ? `${id} 可用：回了「${res.reply}」，${(res.ms / 1000).toFixed(1)} 秒` : `${id} 测试失败：${res.error || "没有回复"}`); }
      catch (e) { toast(e.message); }
      testing[id] = false; await loadConfig(); if (pfTab === "ai") renderPrefs();
    });
    B.querySelectorAll("[data-p]").forEach(b => b.onclick = () => {
      const p = cfg.presets.find(x => x.id === b.dataset.p);
      $("#aiBase").value = p.base_url; $("#aiModel").value = p.model; $("#aiVision").setAttribute("aria-checked", String(p.vision));
      B.querySelectorAll("[data-p]").forEach(x => x.classList.toggle("on", x === b)); B._provider = p.id;
    });
    const apiBody = () => {
      const body = { api: { provider: B._provider || a.provider, base_url: $("#aiBase").value.trim(), model: $("#aiModel").value.trim(), vision: $("#aiVision").getAttribute("aria-checked") === "true" } };
      if ($("#aiKey").value.trim()) body.api_key = $("#aiKey").value.trim();
      return body;
    };
    $("#aiApiSave").onclick = () => save(apiBody(), "已保存模型 API");
    $("#aiApiTest").onclick = async () => {
      await save(apiBody(), null);
      const t = $("#t_api"); t.className = "ai-test"; t.innerHTML = '<span class="spin"></span> 正在测试…';
      try { const res = await api("/api/ai/api/test", { method: "POST" }); t.className = "ai-test " + (res.ok ? "ok" : "bad"); t.textContent = res.ok ? `可用：回了「${res.reply}」，${(res.ms / 1000).toFixed(1)} 秒` : (res.error || "没有回复"); }
      catch (e) { t.className = "ai-test bad"; t.textContent = e.message; }
    };
  };
  async function save(body, msg = "已保存") {
    try { cfg = await put("/api/ai/config", body); renderHead(); if (msg) toast(msg); if (pfTab === "ai" && $("#prefsWrap").classList.contains("on")) renderPrefs(); }
    catch (e) { toast("没保存：" + e.message); }
  }

  // ---------- 开场 ----------
  loadConfig().then(() => {
    const last = FS.store.get("ai.session", null);
    if (last) openSession(last); else emptyState();
  });
  autosize();
})();
