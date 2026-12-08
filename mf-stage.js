/* ============================================================
   漫流 · 自动化遥控器 (mf-stage.js)  v7
   ------------------------------------------------------------
   · 仅当网页被总控台以 ?mfStage=1..5 打开时激活，人工操作零影响
   · 总控台 = 遥控器，只发「加载技能 + 生成 / 停止 / 算力」指令
   · 本网页 = 真实作业现场：用原网页自带的 loadSkill / sendMessage
     真实流式吐字；正文留在原网页 chatBox 里
   · v7 关键修复：指令必须写进原网页 userInput 再调 sendMessage()
     ——sendMessage 的参数是「已附带文字」，不是指令；旧版把提示词
       塞进参数、却把输入框清空，导致阶段①空输入报错。
   · v7 新增：阶段②③自动把上阶段产物载入「+载入文件TXT」；
     阶段②生成前弹画风闸门（参考图 / 27 种预选画风二选一）。
   · v6 沿用：算力档位双向同步（打开时套用总控台档位，手动切即上报）。
   ============================================================ */
(function () {
  "use strict";
  if (window.__MF_STAGE_UI__) return;
  var qs = new URLSearchParams(location.search);
  var stage = parseInt(qs.get("mfStage") || "0", 10);
  if (!stage) return;
  window.__MF_STAGE_UI__ = true;

  var runId = qs.get("mfRun") || "";
  var parentWin = (window.parent && window.parent !== window) ? window.parent : null;
  var paused = false, stopped = false, finished = false;
  var watchTimer = null, doneSent = false, gateTimer = null, pendingStart = null;
  var TITLES = {
    1: "项目1 · 剧本正文", 2: "项目2 · 美术资产提示词", 3: "项目3 · 全剧生视频提示词",
    4: "导演画布 · 生图与生视频", 5: "AI剪辑台 · 视频上轨道"
  };
  var isText = stage === 1 || stage === 2 || stage === 3;
  var BUSS = 'mf_auto_bus';

  /* 本页属于哪个原网页：决定算力档位的读取/应用方式 */
  var PAGE = /canvas(?:\.html)?$/i.test(location.pathname) ? "canvas"
    : /editor(?:\.html)?$/i.test(location.pathname) ? "editor" : "creative";
  var LABEL = { manflow: "漫流算力（占位·不可运行）", local: "本机算力", api: "第三方API" };
  var MODE_KEYS = { creative: "computeMode_index", canvas: "computeMode_canvas", editor: "computeMode_editor" };
  var ED_MODE = { manflow: "manflow", local: "local", api: "third_party" };

  /* 跨标签页总线 */
  var bus = null;
  try { if (window.BroadcastChannel) bus = new BroadcastChannel(BUSS); } catch (e) {}
  function signal(type, payload) {
    var m = { __mfStage: 1, from: 'child', type: type, stage: stage, runId: runId };
    if (payload) for (var k in payload) m[k] = payload[k];
    if (bus) { try { bus.postMessage(m); } catch (e) {} }
    try { localStorage.setItem('mf_auto_bus_msg', JSON.stringify(m)); } catch (e) {}
    if (parentWin) { try { parentWin.postMessage(m, "*"); } catch (e) {} }
  }

  /* 调用原网页词法作用域里的函数：顶层 classic 脚本声明，window.eval 可见 */
  function callPage(expr) {
    try { return window.eval(expr); } catch (e) { return undefined; }
  }

  /* ================= 算力档位：读取 / 应用 / 上报 / 下发 ================= */
  function normalizeMode(m) {
    m = String(m || "").trim();
    if (m === "comfyui") return "local";
    if (m === "third_party" || m === "third-party") return "api";
    return (m === "manflow" || m === "local" || m === "api") ? m : "";
  }
  function readMode() {
    var expr = PAGE === "creative"
      ? 'typeof computeMode!=="undefined"?computeMode:""'
      : PAGE === "canvas"
        ? 'typeof cvGlobalEngine==="function"?cvGlobalEngine():""'
        : 'typeof state!=="undefined"&&state&&state.compute?state.compute:""';
    var m = "";
    try { m = callPage(expr); } catch (e) {}
    return normalizeMode(m);
  }
  function applyMode(mode) {
    mode = normalizeMode(mode);
    if (!mode) return;
    try {
      if (PAGE === "creative") {
        callPage('typeof mfApplyExternalComputeMode==="function"&&mfApplyExternalComputeMode(' + JSON.stringify(mode) + ')');
      } else if (PAGE === "canvas") {
        callPage('typeof cvApplyExternalMode==="function"&&cvApplyExternalMode(' + JSON.stringify(mode) + ')');
      } else {
        callPage('typeof applyCompute==="function"&&applyCompute(' + JSON.stringify(ED_MODE[mode] || mode) + ',true,false)');
      }
      try { localStorage.setItem(MODE_KEYS[PAGE], mode); } catch (e) {}
    } catch (e) {}
    renderCompute(mode);
  }
  function renderCompute(mode) {
    var el = document.getElementById("mfStageCompute");
    if (el) {
      el.textContent = "算力：" + (LABEL[mode] || mode || "未知");
      el.className = "mfCmp" + (mode === "manflow" ? " warn" : "");
    }
  }
  var consoleMode = normalizeMode(qs.get("mfCompute"));
  var lastReported = "";
  function reportCompute(force) {
    var m = readMode();
    if (!m) return;
    if (!force && m === lastReported) return;
    lastReported = m;
    renderCompute(m);
    signal("compute", { mode: m, page: PAGE });
  }
  function watchCompute() {
    reportCompute(true);
    setInterval(function () { if (!stopped) reportCompute(false); }, 1500);
  }

  function css() {
    if (document.getElementById("mfStageCss")) return;
    var s = document.createElement("style");
    s.id = "mfStageCss";
    s.textContent = [
      ".mfStageBar{position:fixed;left:0;right:0;top:0;z-index:99980;display:flex;align-items:center;gap:10px;",
      " padding:8px 14px;background:#06121c;border-bottom:1px solid #1c5a72;color:#d6fff8;",
      " font:13px/1.5 -apple-system,'PingFang SC',system-ui,sans-serif;box-shadow:0 2px 14px rgba(0,0,0,.4)}",
      ".mfStageBar .mfDot{width:8px;height:8px;border-radius:50%;background:#2fd6b0;flex:0 0 8px}",
      ".mfStageBar .mfDot.pause{background:#e0a53a}.mfStageBar .mfDot.stop{background:#8a94a0}",
      ".mfStageBar .mfTtl{font-weight:500;letter-spacing:.5px}",
      ".mfStageBar .mfHint{color:#7fb6cf;font-size:12px;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
      ".mfStageBar .mfCmp{font-size:11px;padding:2px 8px;border-radius:10px;background:#0d2f39;",
      " color:#7fe3d1;white-space:nowrap;border:1px solid #1c5a72}",
      ".mfStageBar .mfCmp.warn{background:#3a2a12;color:#ffcf7a;border-color:#7a5418}",
      ".mfStageBar button{background:#0b2231;border:1px solid #1c5a72;color:#a9e6dd;border-radius:6px;",
      " padding:5px 12px;font-size:12px;cursor:pointer}.mfStageBar button:hover{border-color:#2fd6b0;color:#d6fff8}",
      ".mfStageBar button.pri{background:#136b6b;border-color:#2fd6b0;color:#eafffb}",
      /* 画风闸门面板 */
      ".mfGate{position:fixed;right:18px;top:56px;width:330px;z-index:99979;display:none;",
      " background:#0a1c28;border:1px solid #3a7a90;border-radius:12px;padding:14px 15px;",
      " box-shadow:0 10px 40px rgba(0,0,0,.55);color:#d6fff8;",
      " font:13px/1.65 -apple-system,'PingFang SC',system-ui,sans-serif}",
      ".mfGate.on{display:block}",
      ".mfGate .gt{font-weight:600;color:#ffd98a;margin-bottom:6px}",
      ".mfGate .gb{color:#bfe3ee;font-size:12px}",
      ".mfGate ol{margin:8px 0 10px;padding-left:18px;color:#bfe3ee;font-size:12px}",
      ".mfGate .gfile{margin:8px 0;padding:6px 9px;background:#0d2f39;border:1px solid #1c5a72;",
      " border-radius:7px;font-size:11px;color:#8fd9cf;word-break:break-all}",
      ".mfGate .gBtn{width:100%;margin-top:6px;background:#136b6b;border:1px solid #2fd6b0;color:#eafffb;",
      " border-radius:7px;padding:8px;font-size:12px;cursor:pointer}",
      ".mfGate .gBtn.ghost{background:transparent;border-color:#3a7a90;color:#9fc6d6}"
    ].join("\n");
    document.head.appendChild(s);
  }

  function buildBar() {
    var bar = document.createElement("div");
    bar.className = "mfStageBar";
    bar.id = "mfStageBar";
    bar.innerHTML =
      '<span class="mfDot" id="mfStageDot"></span>' +
      '<span class="mfTtl">' + esc(TITLES[stage] || ("阶段 " + stage)) + ' · 自动遥控</span>' +
      '<span class="mfCmp" id="mfStageCompute">算力：读取中…</span>' +
      '<span class="mfHint" id="mfStageHint">等待总控台指令…</span>' +
      '<button class="pri" id="mfStagePause">⏸ 暂停</button>' +
      '<button id="mfStageResume" style="display:none">▶ 继续</button>' +
      (isText ? '' : '<button id="mfStageNext">完成本阶段 →</button>') +
      '<button id="mfStageStop">⏹ 停止</button>' +
      '<button id="mfStageBack">↩ 总控台</button>';
    document.body.appendChild(bar);
    document.getElementById("mfStagePause").onclick = function () { setPaused(true, true); };
    document.getElementById("mfStageResume").onclick = function () { setPaused(false, true); };
    if (!isText) document.getElementById("mfStageNext").onclick = function () {
      hint("本阶段已放行 · 进入下一阶段"); signal("stage_done", { stage: stage });
    };
    document.getElementById("mfStageStop").onclick = function () { doStop(); };
    document.getElementById("mfStageBack").onclick = function () { signal("back"); };

    /* 画风闸门面板（阶段②才有内容，其它阶段不显示） */
    var gate = document.createElement("div");
    gate.className = "mfGate"; gate.id = "mfGate";
    gate.innerHTML =
      '<div class="gt">🎨 阶段② · 请先定画风</div>' +
      '<div class="gb">为了让全剧资产提示词自带统一画风，请二选一：</div>' +
      '<ol><li>点原网页【🖼 上传画风参考图】上传参考图（最多 3 张）；</li>' +
      '<li>或在原网页【🎨 画风预选】的 2D / 3D / 真人 共 27 种里选一种。</li></ol>' +
      '<div class="gfile" id="mfGateFile"></div>' +
      '<button class="gBtn" id="mfGateGo">✓ 已选好，继续自动化</button>' +
      '<button class="gBtn ghost" id="mfGateSkip">暂不选画风，直接生成</button>';
    document.body.appendChild(gate);
    document.getElementById("mfGateGo").onclick = function () { releaseGate(); };
    document.getElementById("mfGateSkip").onclick = function () { releaseGate(true); };
  }

  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function hint(t) { var h = document.getElementById("mfStageHint"); if (h) h.textContent = t; }
  function dot(cls) { var d = document.getElementById("mfStageDot"); if (d) d.className = "mfDot" + (cls ? " " + cls : ""); }

  function setPaused(on, fromUser) {
    paused = on;
    var pb = document.getElementById("mfStagePause");
    var rb = document.getElementById("mfStageResume");
    if (dot) dot(on ? "pause" : "");
    if (pb) pb.style.display = on ? "none" : "";
    if (rb) rb.style.display = on ? "" : "none";
    hint(on ? "已暂停 · 改完后点继续，总控台将从此处接着跑" : "自动化遥控中 · 你的介入会回传总控台");
    if (on) callPage('typeof pauseGenerate==="function" && pauseGenerate()');
    else callPage('typeof resumeGenerate==="function" && resumeGenerate()');
    if (fromUser) signal(on ? "pause" : "resume");
  }

  function doStop() {
    stopped = true;
    if (watchTimer) { clearInterval(watchTimer); watchTimer = null; }
    if (gateTimer) { clearInterval(gateTimer); gateTimer = null; }
    var g = document.getElementById("mfGate"); if (g) g.classList.remove("on");
    pendingStart = null;
    callPage('typeof stopGenerate==="function" && stopGenerate()');
    hint("已停止生成 · 可回总控台或直接编辑本页");
    dot("stop");
    signal("stop");
  }

  /* ================= v7 新增：指令 / 文件 / 画风闸门 ================= */

  /* 从剧本正文里提取剧名，用于产物文件名 */
  function dramaTitle(text) {
    var m = String(text || "").match(/《([^》\n]{2,40})》/);
    return m ? m[1] : "";
  }
  /* 阶段③只要「剧本正文」：优先认明确的正文标题；找不到就整篇带上，绝不丢内容 */
  function scriptOnly(text) {
    var s = String(text || "");
    var m = s.match(/(?:^|\n)[ \t#*>]{0,4}(?:全剧)?剧本正文(?:[ \t]*[:：]?[ \t]*|$)/);
    if (!m) m = s.match(/(?:^|\n)[ \t#*>]{0,4}正文(?:[ \t]*[:：]?[ \t]*|$)/);
    if (m && m.index + m[0].length < s.length) return s.slice(m.index).trim();
    return s;
  }
  /* 把上阶段产物写进原网页 fileStore，等价于人工点「+载入文件TXT」选了这个 TXT */
  function attachTxt(name, text) {
    var expr = 'try{'
      + 'fileStore=[{name:' + JSON.stringify(name) + ',content:' + JSON.stringify(String(text || "")) + ',checked:true}];'
      + 'if(typeof renderFileList==="function")renderFileList();'
      + 'if(typeof saveLiveSession==="function")saveLiveSession();'
      + '}catch(e){console.error("mf attach txt:",e);}';
    callPage(expr);
    hint("已载入上阶段产物：" + name);
  }
  /* 检测用户是否已上传参考图或选定画风（两类都是原网页顶层词法变量/函数） */
  function styleChosen() {
    var picked = 0, refs = 0;
    try { picked = Number(callPage('typeof selectedStylePresets==="function"?selectedStylePresets().length:0')) || 0; } catch (e) {}
    try { refs = Number(callPage('typeof refImages!=="undefined"&&refImages?refImages.length:0')) || 0; } catch (e) {}
    return picked > 0 || refs > 0;
  }
  function releaseGate(skip) {
    if (!pendingStart) return;
    if (gateTimer) { clearInterval(gateTimer); gateTimer = null; }
    var g = document.getElementById("mfGate"); if (g) g.classList.remove("on");
    var p = pendingStart; pendingStart = null;
    if (skip) hint("未选画风 · 按当前技能直接生成");
    doGenerate(p.skillKey, p.instruction);
  }
  function showStyleGate(p, fileName) {
    pendingStart = p;
    var g = document.getElementById("mfGate");
    if (g) {
      var f = document.getElementById("mfGateFile");
      if (f) f.textContent = "📄 已自动载入：" + fileName;
      g.classList.add("on");
    }
    hint("等待你选画风（参考图 / 27 种预选二选一）· 选好自动继续");
    /* 已选过则直接放行；未选则轮询，暂停/停止时不推进 */
    if (styleChosen()) { setTimeout(function () { if (pendingStart) releaseGate(); }, 600); return; }
    if (gateTimer) clearInterval(gateTimer);
    gateTimer = setInterval(function () {
      if (stopped) { if (gateTimer) clearInterval(gateTimer); gateTimer = null; return; }
      if (paused) return;
      if (styleChosen()) {
        if (gateTimer) clearInterval(gateTimer); gateTimer = null;
        hint("画风已选定 · 正在代点生成…");
        setTimeout(function () { if (pendingStart) releaseGate(); }, 700);
      }
    }, 1000);
  }

  /* ★ 真正的「代人点生成」：把指令写进原网页输入框，再调它自己的 sendMessage。
     sendMessage(autoSourceText) 的参数是「已附带文字」而非指令，所以必须走输入框。 */
  function doGenerate(skillKey, instruction) {
    if (stopped) return;
    var cur = readMode();
    if (cur === "manflow" && consoleMode && consoleMode !== "manflow") {
      applyMode(consoleMode); cur = readMode();
    }
    if (cur === "manflow") {
      hint("⚠ 当前是「漫流算力」占位档，无法真正生成；请在左栏切到本机算力 / 第三方API（会自动同步总控台）");
    }
    hint("总控台已代点生成 · " + (TITLES[stage] || ""));
    dot("");
    var expr = '(async function(){'
      + 'try{if(typeof stopGenerate==="function")stopGenerate(true);}catch(e){}'
      + 'if(typeof loadSkill==="function"){try{await loadSkill(' + JSON.stringify(String(skillKey || "")) + ');}catch(e){console.error("mf loadSkill:",e);}}'
      /* 指令写进原网页输入框；同时补上轮次快照，中断续写也拿得到原话 */
      + 'if(typeof userInput!=="undefined"&&userInput){userInput.value=' + JSON.stringify(String(instruction || "")) + ';}'
      + 'try{mfTurnCmd=' + JSON.stringify(String(instruction || "")) + ';'
      + 'mfTurnSnapshot={cmd:' + JSON.stringify(String(instruction || "")) + ',stagePrepOnly:false,stages:[],skillKey:' + JSON.stringify(String(skillKey || "")) + ',at:Date.now()};}catch(e){}'
      /* 与人工点「开始」同一入口；跳过开工对齐探测，避免无人值守时被理解稿卡住 */
      + 'if(typeof sendMessage==="function"){try{sendMessage();}catch(e){console.error("mf auto send:",e);}}'
      + '})()';
    callPage(expr);
    hint("原网页正在真实流式生成 · 可随时暂停/停止");
    watchGeneration();
  }

  /* 总控台下发 start：阶段①用总控台提示词；②③用固定指令 + 上阶段产物 TXT */
  function autoGenerate(skillKey, cmd, material) {
    if (!isText) return;
    var instruction = String(cmd || "");
    var src = String(material || "");
    dot("");
    if (stage === 1) {
      if (!instruction) hint("⚠ 总控台未下发指令，请在总控台提示词窗填写后重新提交");
      doGenerate(skillKey, instruction);
      return;
    }
    /* 阶段②③：先把上阶段产物落到「+载入文件TXT」 */
    var title = dramaTitle(src);
    var fileName = stage === 2
      ? ("项目1剧本" + (title ? "《" + title + "》" : "") + "-总纲剧本正文全套.txt")
      : ("项目1剧本" + (title ? "《" + title + "》" : "") + "-剧本正文.txt");
    var payload = stage === 3 ? scriptOnly(src) : src;
    if (!payload.trim()) {
      hint("⚠ 上阶段产物为空，阶段" + stage + "缺少素材；请回总控台检查阶段①是否完成");
      return;
    }
    attachTxt(fileName, payload);
    if (stage === 2) {
      showStyleGate({ skillKey: skillKey, instruction: instruction }, fileName);
    } else {
      doGenerate(skillKey, instruction);
    }
  }

  /* 轮询原网页生成状态：isGenerating() true→false 视为完成 */
  function watchGeneration() {
    if (watchTimer) clearInterval(watchTimer);
    var t0 = Date.now();
    watchTimer = setInterval(function () {
      if (stopped || finished) { clearInterval(watchTimer); watchTimer = null; return; }
      if (paused) return;
      var generating = false;
      try { generating = !!callPage('typeof isGenerating==="function" && isGenerating()'); } catch (e) {}
      var text = "";
      try { text = String(callPage('typeof fullAiText==="string" ? fullAiText : ""') || ""); } catch (e) {}
      if (!generating && text.trim() && !doneSent) {
        doneSent = true;
        clearInterval(watchTimer); watchTimer = null;
        finished = true;
        hint("本阶段生成完毕 · 已回报总控台");
        signal("stage_done", { stage: stage, text: text, chars: text.length });
      }
      if (Date.now() - t0 > 90 * 60 * 1000) {
        clearInterval(watchTimer); watchTimer = null;
        hint("生成超时 · 请回总控台检查");
      }
    }, 1000);
  }

  function handleCommand(d) {
    if (!d || d.__mfStage !== 1) return;
    if (d.from === 'bus' && d.stage && d.stage !== stage) return;
    if (d.runId && runId && d.runId !== runId) return;
    if (d.type === "start") { autoGenerate(d.skillKey, d.cmd, d.material); }
    else if (d.type === "compute") {
      if (d.mode) { consoleMode = normalizeMode(d.mode); applyMode(d.mode); }
    }
    else if (d.type === "hint") { hint(d.text || ""); }
    else if (d.type === "pause") { setPaused(true, false); }
    else if (d.type === "resume") { setPaused(false, false); }
    else if (d.type === "stop") { doStop(); }
    else if (d.type === "final") { finished = true; hint("全流程完成"); }
  }

  window.addEventListener("message", function (e) { handleCommand(e.data); });
  if (bus) bus.onmessage = function (e) { if (e.data && e.data.from === 'bus') handleCommand(e.data); };
  window.addEventListener('storage', function (e) {
    if (e.key !== 'mf_auto_bus_cmd' || !e.newValue) return;
    try { var d = JSON.parse(e.newValue); if (d.from === 'bus') handleCommand(d); } catch (err) {}
  });

  function ensureCanvasAuto() {
    if (stage !== 4) return;
    try {
      if (localStorage.getItem("manflows_canvas_autorun") !== "1") {
        localStorage.setItem("manflows_canvas_autorun", "1");
      }
      var b = document.getElementById("autoRunBtn");
      if (b) b.textContent = "⚙ 自动执行：开";
    } catch (e) {}
  }

  function boot() {
    css(); buildBar(); ensureCanvasAuto();
    var want = normalizeMode(qs.get("mfCompute"));
    if (want) applyMode(want);
    watchCompute();
    hint(isText ? "等待总控台代点生成…" : "网页自动执行中 · 可直接介入");
    signal("ready");
    setTimeout(function () { signal("ready"); }, 1200);
    setTimeout(function () { signal("ready"); }, 3000);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
