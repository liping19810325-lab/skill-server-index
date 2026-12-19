/* ============================================================
   漫流 · 自动化遥控器 (mf-stage.js)  v29.26.s6（v29.13 起持续演进，含 v29.19/24/26 逻辑）
   · v29.26.s1：档位 SSOT 链路闭合——自动化弹窗一律以总控台档位为准、应用即回写 SSOT；
     用户在弹窗手动切档受保护，不被旧档位拉回；手动网页零影响。
   · v29.26.s6：修复 s1 引入的变量遮蔽回归——档位纠正逻辑复用了函数名作用域内的
     var want（原为指令文本），导致指令框被写成 "local"、模型收到档位串而非总控台提示词。
     档位变量独立改名 targetMode；测试桩补齐 userInput 并新增指令框内容断言。
   ------------------------------------------------------------
   · 仅当网页被总控台以 ?mfStage=1..5 打开时激活，人工操作零影响
   · 总控台 = 遥控器；本网页 = 真实作业现场（原网页 loadSkill / sendMessage）
   · v8 核心①：指令确认闸门——写入指令后不立即生成，弹面板让用户核对指令框；
     自动化轮询检测到「指令窗口确有指令」后给 15 秒宽限（用户可改指令/暂停/
     点确认立即开始），才自动点开始。杜绝「来不及操作就被抢跑」。
   · v8 核心②：清断点续写污染——进新项目前清 mfClarifyPending / mfResumeMode /
     mfAutoContinue / mfTurnSnapshot 等，让原网页当「全新任务」而非「老项目中途续写」。
   · v8 核心③：失败保护——Failed to fetch / 生成已中断 时不自动确认续写，
     立即停掉原网页自动续写、回报总控台 stage_error，杜绝死循环。
   · v7 沿用：指令写进 userInput；阶段②③载入上阶段产物 TXT；阶段②画风检测。
   · v6 沿用：算力档位双向同步。
   ============================================================ */
(function () {
  "use strict";
  if (window.__MF_STAGE_UI__) return;
  var qs = new URLSearchParams(location.search);
  var stage = parseInt(qs.get("mfStage") || "0", 10);
  if (!stage) return;
  window.__MF_STAGE_UI__ = true;

  var runId = qs.get("mfRun") || "";
  /* ★ v20 阶段推进：总控台逐级下发「下一阶段完整 URL」到 mfNextUrl。
     浏览器只在用户点击手势的同步栈里允许 window.open；总控台靠 1.4 秒 setTimeout
     开窗早已脱离手势，被弹窗拦截器拦掉——这就是「点进入下一阶段不新建网页」的根因。
     改由本创作台在「进入下一阶段」的点击回调里自己开窗，并保存子窗句柄做信号中继：
     新窗 opener=本创作台（不是总控台），其 ready/stage_done/compute 需经本窗上抛总控台，
     总控台下发的 start/stop/pause/compute 需经本窗下传子窗。 */
  var nextUrl = qs.get("mfNextUrl") || "";
  var childWin = null;
  /* ★ v29.25：弹窗由 window.open 打开，parent 是自己；真正的父窗口是 opener。
     四前端现已同域（www.manflows.com），BroadcastChannel/localStorage 可用；
     window.opener.postMessage 仍作为最可靠的直发通道保留，parentWin 优先认 opener。 */
  var parentWin = (window.opener && window.opener !== window) ? window.opener
                  : ((window.parent && window.parent !== window) ? window.parent : null);
  var paused = false, stopped = false, finished = false, failureStalled = false;
  var watchTimer = null, doneSent = false, gateTimer = null, pendingStart = null;
  var gateReadySince = 0, chatBaseLen = 0;
  var armedByBoot = false;  /* 闸门是否已由 localStorage 自举弹起（历史标记，保留兼容） */
  var gateArmed = false;    /* ★ v17.1：本阶段闸门是否已武装过。一旦弹过闸门就置位，
                             用户确认放行会清空 pendingStart，但 gateArmed 不清——
                             迟到的重复 start（自举+postMessage 双通道）据此拦截，根治弹两次。 */
  var GATE_GRACE_MS = 15000;   /* 指令就绪后的确认宽限：给用户核对/改指令的时间 */
  var TITLES = {
    1: "项目1 · 剧本正文", 2: "项目2 · 美术资产提示词", 3: "项目3 · 全剧生视频提示词",
    4: "导演画布 · 生图与生视频", 5: "AI剪辑台 · 视频上轨道"
  };
  var isText = stage === 1 || stage === 2 || stage === 3;
  var BUSS = 'mf_auto_bus';

  /* ★ v11 统一算力预算（A 方案）：这是「一套方案、三种算力共用」的落点。
     只在自动化网页（URL 带 mfStage）里挂载；手动打开的网页本脚本第 21 行已 return，
     不会走到这里，window.mfComputeBudget 不存在 → 创作台调用处 typeof 判空跳过，手动零影响。
     三种算力（本机 / 第三方API / 漫流算力）本来就是 OpenAI 兼容 /chat/completions，
     统一在「请求体构造后」追加这一个 max_tokens 字段，无需改请求链路、无需服务端中转。
     作用：自动化单次生成有界，跑完自然停，避免 Strata 断连不停时无限占用算力。
     返回值：本轮 max_tokens 上限；创作台只在本值 > 0 时才写入 body。 */
  window.mfComputeBudget = function (stageNo) {
    /* v29.29：stageNo 现在真正生效（调用点未传时从 URL 的 mfStage 推断）。
       仍保持「有界停机」护栏：不靠把数字放大到几十万去装全剧，规模由分批编排解决。
       总控台可在 URL 加 mfBudget=数字 覆盖（不填走默认 32768）。 */
    var q = new URLSearchParams(location.search);
    var st = parseInt(stageNo, 10) || parseInt(q.get("mfStage") || "0", 10) || 0;
    var urlCap = parseInt(q.get("mfBudget") || "0", 10);
    if (urlCap >= 1024 && urlCap <= 1048576) return urlCap;
    if (st === 2 || st === 3) return 32768;   /* 阶段②③：每批预算，批数由台账决定 */
    return 32768;
  };
  /* 预算来源可见性：供创作台提示/发查使用，避免「自适应被静默覆盖」的假象 */
  window.mfBudgetDetail = function () {
    var q = new URLSearchParams(location.search);
    var urlCap = parseInt(q.get("mfBudget") || "0", 10);
    return { value: window.mfComputeBudget(), source: (urlCap >= 1024 && urlCap <= 1048576) ? '总控台 mfBudget' : '自动化默认',
      ctx: parseInt(q.get("mfCtx") || "0", 10) || 131072,
      overhead: parseInt(q.get("mfOverhead") || "0", 10) || 40000 };
  };

  /* ★ B 方案：本机算力走中转 SSE，让「停止」能真正掐断 Strata。
     总控台下发 mfRelay=中转公网地址（如 https://mf-svc.manflows.com），
     创作台 sendMessage 检测到 window.mfRelayBase 就把本机算力请求改走
     中转 /api/ai/stream，并在停止时调 /api/ai/cancel——cancel 断的是
     「中转 → 本机 Strata」这段本机回环，Strata 立即停。
     手动打开网页本脚本第 21 行已 return，此变量不存在，手动零影响。 */
  window.mfRelayBase = (qs.get("mfRelay") || "").replace(/\/+$/, "");
  window.mfRelayEnabled = !!window.mfRelayBase && (stage === 1 || stage === 2 || stage === 3);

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
    /* ★ v29.28：stage_done 现在会带全剧合并稿（可达 700KB），若 localStorage 兜底通道
       再写一份全文，会与 mf_stage_artifacts 里的同一份叠加挤压 5MB 配额。
       大正文只走 BroadcastChannel / opener postMessage；兜底通道写「不带正文」的副本，
       总控台的 storage 监听仍能推进 onStageDone，素材一律从同源产物索引取。 */
    try {
      var busStr = JSON.stringify(m);
      if (m.type === 'stage_done' && busStr.length > 512000) {
        var lean = {};
        for (var key in m) if (key !== 'text') lean[key] = m[key];
        lean.textInIndex = true;
        busStr = JSON.stringify(lean);
      }
      localStorage.setItem('mf_auto_bus_msg', busStr);
    } catch (e) {}
    /* ★ v29.25：opener 通道是最可靠的回传路径（同源后仍优先），其余两条为冗余。
       ready/stage_done/compute/stage_error 全靠它回总控台，不再依赖同源总线。 */
    if (parentWin) { try { parentWin.postMessage(m, "*"); } catch (e) {} }
  }

  /* ================= v29.13 产物索引：三类标记 + runId 隔离 + 取本轮最新 =================
     创作台三阶段同在 www.manflows.com，localStorage 同源共享；总控台与后端另域，故索引的
     写入与读取都放在创作台侧，不依赖总控台的 stage_done 到达时序。
       mf_stage_artifacts = { [runId]: [ {kind,stage,text,ts,drama} ] }
     kind：script(剧本类) / asset_prompt(生图提示词类) / video_prompt(生视频提示词类)。
     阶段①完成即归档剧本；阶段②③载入时按 runId+kind=script+剧名一致 取 ts 最新一条。 */
  var ART_KEY = 'mf_stage_artifacts';
  var ART_KIND = { 1: 'script', 2: 'asset_prompt', 3: 'video_prompt' };
  var expectDrama = qs.get('mfDrama') || '';
  function artDrama(t) {
    var m = String(t || '').match(/《([^》\n]{2,40})》/);
    return m ? m[1] : '';
  }
  function artAll() {
    try { return JSON.parse(localStorage.getItem(ART_KEY) || '{}') || {}; } catch (e) { return {}; }
  }
  /* ★ v29.28 全剧覆盖度检查：归档/取用两端共用。
     从《剧名》第N集标题行抽集号，判定首集是否从 1 起、中间是否缺集。
     旧版只取「最新一条 script 产物」，而阶段①每批续写都是独立 AI 消息，最后一轮
     （如 97–100 集）被当成全剧传给阶段②③，用户看到的就是"只有最后一集"。
     无集标题的短素材/测试桩不做拦截（count=0 视为不可判定）。 */
  function scriptCoverage(t) {
    var s = String(t || ''), seen = {}, list = [], m;
    var re = /《[^》\n]{1,40}》第\s*(\d+)\s*集/g;
    while ((m = re.exec(s)) !== null) {
      var n = parseInt(m[1], 10);
      if (n >= 1 && n <= 1000 && !seen[n]) { seen[n] = 1; list.push(n); }
    }
    if (!list.length) return { count: 0, first: 0, last: 0, missing: [], ok: true, unknown: true };
    list.sort(function (a, b) { return a - b; });
    var first = list[0], last = list[list.length - 1], missing = [];
    for (var i = first; i <= last; i++) if (!seen[i]) missing.push(i);
    return { count: list.length, first: first, last: last, missing: missing,
      ok: (first === 1 && missing.length === 0), unknown: false };
  }
  /* ★ v29.28：阶段①归档必须用合并后的全剧正文，而不是 fullAiText（只指向最后一条 AI 消息）。
     与用户下载 TXT 完全同口径：buildMergedScriptText(collectCreativeOutputs())。
     老页面/自定义技能取不到这两个函数时返回 ""，调用方回落原文本，零影响。 */
  function mergedScriptText() {
    var t = callPage('(function(){try{'
      + 'if(typeof buildMergedScriptText!=="function"||typeof collectCreativeOutputs!=="function")return "";'
      + 'return String(buildMergedScriptText(collectCreativeOutputs())||"");'
      + '}catch(e){return "";}})()');
    return String(t || '');
  }
  var lastCoverage = null;
  function artPut(stageNo, text) {
    if (!runId || !text) return null;
    var kind = ART_KIND[stageNo];
    if (!kind) return null; /* 阶段④⑤媒体产物不在本文本索引内 */
    var rec = { kind: kind, stage: stageNo, text: String(text), ts: Date.now(), drama: artDrama(text) };
    try {
      var all = artAll();
      if (!all[runId]) all[runId] = [];
      var arr = all[runId];
      /* ★ v29.28：合并稿已包含此前各批，script 类只留最新一条，
         否则每个 run 反复存 700KB 全文会瞬间撑爆 localStorage 5MB 配额。 */
      if (kind === 'script') {
        for (var j = arr.length - 1; j >= 0; j--) if (arr[j] && arr[j].kind === 'script') arr.splice(j, 1);
      }
      arr.push(rec);
      if (arr.length > 40) arr.splice(0, arr.length - 40);
      var ks = Object.keys(all);
      if (ks.length > 8) {
        ks.sort(function (a, b) {
          var x = all[a], y = all[b];
          return ((x[x.length - 1] || {}).ts || 0) - ((y[y.length - 1] || {}).ts || 0);
        });
        for (var i = 0; i < ks.length - 8; i++) delete all[ks[i]];
      }
      localStorage.setItem(ART_KEY, JSON.stringify(all));
    } catch (e) {
      /* ★ v29.28：配额/序列化失败必须让调用方知道，不能像旧版那样静默吞掉后
         仍返回 rec、日志显示"已归档"，下游却读不到任何剧本。 */
      return null;
    }
    return rec;
  }
  /* 取本轮指定类型的最新产物。
     ★ v29.33：拆除「剧名一致」「集号从1起连续」两道门槛——用户既然进入阶段②③，
       即代表已看过并认可阶段①产物；产物有问题用户自己会回头改/重做，系统不替用户把关。
       唯一的定位依据仍是 runId + kind + ts 最新（防串台），这属于"取哪一份"而非"要不要给"。
       剧名 best.drama 仅用于给载入文件命名，不再拦截；完整性仅用于提示文案，不再阻断。 */
  function artPick(kind) {
    var arr = artAll()[runId] || [], best = null;
    for (var i = 0; i < arr.length; i++) {
      var a = arr[i];
      if (!a || a.kind !== kind) continue;
      if (!best || Number(a.ts) > Number(best.ts)) best = a;
    }
    if (!best) { lastCoverage = null; return null; }
    /* 不再因剧名不符 / 集号不连续而拒绝；覆盖度只作展示用，记录后照常放行 */
    lastCoverage = (kind === 'script') ? scriptCoverage(best.text) : null;
    return best;
  }
  function artFail(kindLabel) {
    var cv = lastCoverage;
    var extra = (cv && cv.count)
      ? '（归档稿从第 ' + cv.first + ' 集起 / 共 ' + cv.count + ' 集'
        + (cv.missing.length ? '，缺 ' + cv.missing.slice(0, 8).join('、') + ' 集' : '')
        + '，不是全剧合并稿）' : '';
    hint('⚠ 未找到本轮完整的' + kindLabel + '产物' + (expectDrama ? '（《' + expectDrama + '》）' : '') + extra
      + '：请回阶段①重新生成，或检查任务是否串台');
    signal('stage_error', { reason: (cv && cv.count) ? 'material_incomplete' : 'material_missing',
      need: kindLabel, coverage: cv });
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
    /* ★ v29.26.s1：程序化应用档位也回写 SSOT，并把上报基线对齐到本次应用值，
       避免 applyMode 引起的变更被 1.5s 轮询误判成「用户主动切档」重复上报。 */
    lastReported = mode;
    syncSSOT(mode, "system");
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
  /* ★ v29.26.s1：用户在本自动化弹窗里手动切过的档位。总控台广播回来后清零，
     期间 prepareInstruction 不得用旧的 consoleMode 把用户刚选的档位拉回去。 */
  var userOverrideMode = "";
  /* 档位统一回写 SSOT：同源 localStorage 权威值，总控台/后续弹窗读同一份。
     manflow 是占位不可运行档，SSOT 只认 local/api，不写。 */
  function syncSSOT(mode, source) {
    if (mode !== "local" && mode !== "api") return;
    try { if (window.MFComputeMode) window.MFComputeMode.set(mode, source); } catch (e) {}
  }
  function reportCompute(force) {
    var m = readMode();
    if (!m) return;
    if (!force && m === lastReported) return;
    /* 基线未建立时（页面尚未就绪）仍算 init，避免误报成用户主动切档 */
    var reason = force ? "init" : (lastReported ? "user" : "init");
    /* 非自身 applyMode 引起的档位变化 = 用户在本弹窗手动切档：记住并回写 SSOT，
       同时用 reason:user 上报让总控台落库/广播（v29.24.s2 来源校验照旧）。 */
    if (!force && lastReported && m !== lastReported) {
      userOverrideMode = m;
      syncSSOT(m, "user");
    }
    lastReported = m;
    renderCompute(m);
    /* ★ v29.24.s2：区分「页面初始化强报」与「用户主动切档」，供总控台做来源校验 */
    signal("compute", { mode: m, page: PAGE, reason: reason });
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
      /* v13：创作台(阶段1-3)顶部遥控栏隐藏——原网页自带「停止/开始」按钮，且该栏 fixed 会遮挡原顶栏。
         画布/剪辑台(阶段4-5)保留，因为有「完成本阶段」按钮要手动放行。DOM 仍创建，hint/dot 逻辑照常。 */
      ".mfStageBar{position:fixed;left:0;right:0;top:0;z-index:99980;display:flex;align-items:center;gap:10px;",
      " padding:8px 14px;background:#06121c;border-bottom:1px solid #1c5a72;color:#d6fff8;",
      " font:13px/1.5 -apple-system,'PingFang SC',system-ui,sans-serif;box-shadow:0 2px 14px rgba(0,0,0,.4)}",
      (stage === 1 || stage === 2 || stage === 3) ? ".mfStageBar{display:none!important}" : "",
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
      /* 确认闸门面板 */
      ".mfGate{position:fixed;right:18px;top:56px;width:360px;z-index:99979;display:none;",
      " background:#0a1c28;border:1px solid #3a7a90;border-radius:12px;padding:14px 15px;",
      " box-shadow:0 10px 40px rgba(0,0,0,.55);color:#d6fff8;",
      " font:13px/1.65 -apple-system,'PingFang SC',system-ui,sans-serif}",
      ".mfGate.on{display:block}",
      ".mfGate .gt{font-weight:600;color:#ffd98a;margin-bottom:6px}",
      ".mfGate .gb{color:#bfe3ee;font-size:12px}",
      ".mfGate .gcmd{margin:8px 0;padding:8px 10px;background:#06121c;border:1px solid #1c5a72;",
      " border-radius:7px;font-size:12px;color:#9fe6d8;max-height:96px;overflow:auto;word-break:break-all}",
      ".mfGate .gstate{margin:6px 0;font-size:12px;padding:5px 9px;border-radius:6px;background:#0d2f39;color:#8fd9cf}",
      ".mfGate .gstate.wait{background:#3a2a12;color:#ffcf7a}",
      ".mfGate .gstate.err{background:#3a1414;color:#ff9c9c;border:1px solid #7a2424}",
      ".mfGate ol{margin:8px 0 10px;padding-left:18px;color:#bfe3ee;font-size:12px}",
      ".mfGate .gfile{margin:8px 0;padding:6px 9px;background:#0d2f39;border:1px solid #1c5a72;",
      " border-radius:7px;font-size:11px;color:#8fd9cf;word-break:break-all}",
      ".mfGate .gBtn{width:100%;margin-top:6px;background:#136b6b;border:1px solid #2fd6b0;color:#eafffb;",
      " border-radius:7px;padding:8px;font-size:12px;cursor:pointer}",
      ".mfGate .gBtn.ghost{background:transparent;border-color:#3a7a90;color:#9fc6d6}",
      /* v19 半自动：阶段完成侧边确认卡（右下角，缩小不遮挡剧本正文） */
      ".mfDoneCard{position:fixed;right:16px;bottom:16px;width:300px;z-index:99981;display:none;",
      " background:#0a1c28;border:1px solid #2fd6b0;border-radius:12px;padding:12px 14px;",
      " box-shadow:0 10px 40px rgba(0,0,0,.6);color:#d6fff8;",
      " font:12px/1.6 -apple-system,'PingFang SC',system-ui,sans-serif}",
      ".mfDoneCard.on{display:block}",
      /* ★ v25：mini 常驻「下一步」小浮标。原先 .mini 没有 display:block，
         "留在本页"缩小后会 remove('on') 导致整卡 display:none、浮标消失——这里补上，让它真正可见可点。 */
      ".mfDoneCard.mini{display:block;width:auto;max-width:260px;padding:9px 13px;cursor:pointer;",
      " background:#0c2733;border-color:#1f7f86}",
      ".mfDoneCard.mini:hover{background:#124050;border-color:#2fd6b0}",
      ".mfDoneCard.mini .dd,.mfDoneCard.mini button{display:none}",
      ".mfDoneCard.mini .dt{color:#7fe3d1;margin:0;font-size:12px}",
      ".mfDoneCard .dt{font-weight:600;color:#7fe3d1;margin-bottom:5px}",
      ".mfDoneCard .dd{color:#bfe3ee;font-size:11px;margin-bottom:8px}",
      ".mfDoneCard button{width:100%;margin-top:5px;background:#136b6b;border:1px solid #2fd6b0;",
      " color:#eafffb;border-radius:7px;padding:8px;font-size:12px;cursor:pointer}",
      ".mfDoneCard button.ghost{background:transparent;border-color:#3a7a90;color:#9fc6d6}",
      /* ★ v26：完整卡右上角「−」缩小按钮——弹早了可一键缩到右下角小浮标（mini 态 button 隐藏，无需特判） */
      ".mfDoneCard button.mfDoneMin{position:absolute;right:7px;top:6px;width:24px;height:24px;",
      " margin:0;padding:0;line-height:20px;text-align:center;font-size:16px;color:#8fd9cf;",
      " background:transparent;border:none;border-radius:6px}",
      ".mfDoneCard button.mfDoneMin:hover{color:#eafffb;background:#136b6b}"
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
      var opened = openNextInGesture();
      hint("本阶段已放行 · 进入下一阶段" + (opened ? "" : "（请在总控台手动打开下一阶段）"));
      signal("stage_done", { stage: stage, openedNext: !!opened });
    };
    document.getElementById("mfStageStop").onclick = function () { doStop(); };
    document.getElementById("mfStageBack").onclick = function () { signal("back"); };

    /* 指令确认闸门面板 */
    var gate = document.createElement("div");
    gate.className = "mfGate"; gate.id = "mfGate";
    gate.innerHTML =
      '<div class="gt" id="mfGateTitle">🎯 请确认指令</div>' +
      '<div class="gb" id="mfGateDesc">指令已同步到创作台指令窗口。请先核对指令、并在左侧切好算力/地址（跟随你上次的选择），确认无误后点下方按钮才会开始；本阶段不会自动开始。</div>' +
      '<div class="gcmd" id="mfGateCmd"></div>' +
      '<div class="gstate" id="mfGateState">⏳ 等待指令同步…</div>' +
      '<div class="gfile" id="mfGateFile" style="display:none"></div>' +
      '<ol id="mfGateStyle" style="display:none"><li>点原网页【🖼 上传画风参考图】上传（最多 3 张）；</li>' +
      '<li>或在【🎨 画风预选】2D / 3D / 真人 共 27 种里选一种。</li></ol>' +
      '<button class="gBtn" id="mfGateGo">✓ 确认无误，立即开始</button>' +
      '<button class="gBtn ghost" id="mfGateSkip" style="display:none">暂不选画风，直接生成</button>';
    document.body.appendChild(gate);
    document.getElementById("mfGateGo").onclick = function () { releaseGate(); };
    document.getElementById("mfGateSkip").onclick = function () { releaseGate(true); };

    /* v19 半自动：阶段完成侧边确认卡（右下角，不遮挡剧本；用户可先在本页查看/修改正文） */
    var done = document.createElement("div");
    done.className = "mfDoneCard"; done.id = "mfDoneCard";
    done.innerHTML =
      '<button class="mfDoneMin" id="mfDoneMin" title="缩小到右下角">−</button>' +
      '<div class="dt" id="mfDoneTitle">✓ 阶段' + stage + ' 生成完成</div>' +
      '<div class="dd" id="mfDoneDesc">可先在本页查看/修改正文；改好后点下方按钮进入下一阶段。正文会自动带上你的修改。</div>' +
      '<button id="mfDoneNext">➡ 进入下一阶段</button>' +
      '<button class="ghost" id="mfDoneStay">留在本页查看/修改</button>';
    document.body.appendChild(done);
    /* ★ v26：右上角「−」缩小——弹早了也能一键收到右下角小浮标，需要时点浮标展开。
       stopPropagation 防止冒泡触发卡片的展开 onclick。 */
    document.getElementById("mfDoneMin").onclick = function (e) {
      if (e && e.stopPropagation) e.stopPropagation();
      miniDoneCard();
      hint("已缩小到右下角 · 需要时点小浮标展开");
    };
    document.getElementById("mfDoneNext").onclick = function () { confirmStageDone(); };
    document.getElementById("mfDoneStay").onclick = function () {
      /* 缩成右下角小浮标，不遮挡正文；用户改好后点它重新展开确认卡 */
      miniDoneCard();
      hint("已留在本页 · 查看/修改好后，点右下角「阶段完成」小浮标继续");
    };
    /* ★ v25：文本阶段（1-3）从一开始就常驻右下角「下一步」小浮标。
       目的：自动续写连续跑、完成卡因轮询撞不上空闲窗口而没弹时，用户可直接点小浮标
       手动进入下一阶段，不必等弹窗。生成真正结束仍会自动展开成完整确认卡（见 watchGeneration）。
       画布/剪辑台（4-5）本来就有「完成本阶段」按钮，不需要这个浮标。 */
    if (isText) miniDoneCard("➡ 阶段" + stage + " · 下一步");
  }

  /* v25：把完成卡收成小浮标（可点击重新展开）。title 可自定义，默认显示"完成·点此进入下一步"。 */
  function miniDoneCard(title) {
    var card = document.getElementById("mfDoneCard");
    if (!card) return;
    card.classList.remove("on"); card.classList.add("mini");
    var t = document.getElementById("mfDoneTitle");
    if (t) t.textContent = title || ("✓ 阶段" + stage + "完成 · 点此进入下一步");
    card.onclick = function () { expandDoneCard(); };
  }
  /* v25：展开完整确认卡（生成完成自动调用 / 小浮标点击调用）。 */
  function expandDoneCard() {
    var card = document.getElementById("mfDoneCard");
    if (!card) return;
    card.classList.remove("mini"); card.onclick = null; card.classList.add("on");
    var t = document.getElementById("mfDoneTitle");
    if (t) t.textContent = "✓ 阶段" + stage + " 生成完成";
  }

  /* ★ v20：在用户「进入下一阶段」的点击手势同步栈内打开下一阶段网页。
     这是绕开浏览器弹窗拦截的唯一办法——任何 setTimeout/Promise 异步后再 open 都会被拦。
     返回 true 表示确实开了新窗；总控台据此登记 childOpenedStep，gotoNext 时不再重复开窗。 */
  function openNextInGesture() {
    if (!nextUrl) return false;
    try {
      childWin = window.open(nextUrl, "_blank");
    } catch (e) { childWin = null; }
    if (!childWin) return false;
    /* 新窗稍后发来的 ready/stage_done 经本窗上抛总控台；总控台的 start 经本窗下传新窗 */
    return true;
  }

  /* v19 半自动：阶段完成确认——读取最新的（可能已被用户编辑保存的）正文再回报总控台
     ★ v20：同一手势内先开下一阶段网页，再回报 stage_done（带 openedNext 标记） */
  function confirmStageDone() {
    /* ★ v25：手动提前推进（只写了几批就点下一步）时生成可能还在跑，
       这里置 doneSent 并停表，防止 watchGeneration 下一轮又把已隐藏的卡片弹回来。 */
    doneSent = true; finished = true;
    if (watchTimer) { clearInterval(watchTimer); watchTimer = null; }
    var card = document.getElementById("mfDoneCard");
    if (card) { card.classList.remove("on"); card.classList.remove("mini"); card.onclick = null; }
    var text = "";
    try { text = String(callPage('typeof fullAiText==="string" ? fullAiText : ""') || ""); } catch (e) {}
    if (!text.trim()) {
      try { text = String(callPage('typeof lastAiMsg==="function" && lastAiMsg() ? msgFullText(lastAiMsg()) : ""') || ""); } catch (e) {}
    }
    /* ★ v29.28：阶段①归档的全剧正文必须是合并稿，与用户「下载产物 TXT」同口径。
       fullAiText 只指向最后一条 AI 消息（分批续写每轮都重置），旧版拿它归档导致阶段②③
       只看到最后一批剧本（用户实测：美术资产只出 3 个场景、来源全是 100-x）。
       只在合并稿更长时替换，老页面/自定义技能取不到合并函数时保持原行为。 */
    if (stage === 1) {
      var merged = mergedScriptText();
      if (merged.length > text.length) text = merged;
    }
    /* ★ v29.29：阶段②③跑完全剧分批编排后，归档/回传一律用「全部分批合并去重后的全剧稿」。
       fullAiText 只指向最后一批，直接归档会让下游只拿到最后几集/最后几条资产。 */
    var batchCov = null;
    if ((stage === 2 || stage === 3) && window.mfBatchFinal && window.mfBatchFinal.text) {
      /* ★ v29.30（150 集压力测试）：分批合并稿是本阶段唯一权威产物，不再与最后一批比长度；
         模型写短了也必须归档全剧合并稿，否则下游又缩水成最后一批。 */
      text = window.mfBatchFinal.text;
      batchCov = window.mfBatchFinal.coverage || null;
      if (batchCov) dot(batchCov.ok ? "" : "stop");
    }
    /* ★ v29.13：先按本阶段类型归档（①剧本类②生图提示词类③生视频提示词类），再开下一阶段窗。
       这样新窗自举时就能从同源索引按 runId+kind 取到本轮剧本，绕开 stage_done 回传时序。 */
    if (text.trim()) {
      var rec = artPut(stage, text);
      if (rec) console.log('[mf-stage] artifact archived:', rec.kind, 'drama=', rec.drama, 'chars=', rec.text.length);
      else {
        hint("⚠ 本轮产物归档失败（本地存储配额）：下一阶段可能拿不到完整剧本，请清理旧产物后重试");
        signal("stage_error", { reason: "artifact_quota", need: "本地存储配额" });
      }
    }
    var opened = openNextInGesture();
    hint("阶段" + stage + " 已确认 · 进入下一阶段" + (opened ? "" : "（请在总控台手动打开）"));
    signal("stage_done", { stage: stage, text: text, chars: text.length,
      coverage: (stage === 1 ? scriptCoverage(text) : null),
      batchCoverage: batchCov, openedNext: !!opened });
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
    var dc = document.getElementById("mfDoneCard"); if (dc) { dc.classList.remove("on"); dc.classList.remove("mini"); }
    pendingStart = null;
    callPage('typeof stopGenerate==="function" && stopGenerate()');
    hint("已停止生成 · 可回总控台或直接编辑本页");
    dot("stop");
    signal("stop");
  }

  /* ================= v8：指令 / 文件 / 确认闸门 / 失败保护 ================= */

  function dramaTitle(text) {
    var m = String(text || "").match(/《([^》\n]{2,40})》/);
    return m ? m[1] : "";
  }
  function scriptOnly(text) {
    var s = String(text || "");
    var m = s.match(/(?:^|\n)[ \t#*>]{0,4}(?:全剧)?剧本正文(?:[ \t]*[:：]?[ \t]*|$)/);
    if (!m) m = s.match(/(?:^|\n)[ \t#*>]{0,4}正文(?:[ \t]*[:：]?[ \t]*|$)/);
    if (m && m.index + m[0].length < s.length) return s.slice(m.index).trim();
    /* ★ v29.33：阶段③只要剧本正文、不要大纲/设定/续写开场白。合并稿常无「正文」显式标记，
       回退到「第一个集标题行」起截取：既能剥掉大纲区，也能剥掉"我从第X集开始续写"这类开场白。
       无集标题的短素材/自定义稿保持原样（零影响）。 */
    var em = s.match(/(?:^|\n)[ \t#*>]{0,4}《[^》\n]{1,40}》第\s*\d+\s*集[：:]/);
    if (em && em.index > 0) return s.slice(em.index).trim();
    return s;
  }
  function attachTxt(name, text) {
    var expr = 'try{'
      + 'fileStore=[{name:' + JSON.stringify(name) + ',content:' + JSON.stringify(String(text || "")) + ',checked:true}];'
      + 'if(typeof renderFileList==="function")renderFileList();'
      + 'if(typeof saveLiveSession==="function")saveLiveSession();'
      + '}catch(e){console.error("mf attach txt:",e);}';
    callPage(expr);
  }

  /* 读原网页指令框的真实内容（mfInputVal 兼顾 mfTurnCmd 回退） */
  function liveCmd() {
    return String(callPage('typeof mfInputVal==="function"?mfInputVal():""') || "");
  }
  function readChat() {
    return String(callPage('(function(){var c=document.getElementById("chatBox");return c?(c.innerText||c.textContent||""):"";})()') || "");
  }
  function styleChosen() {
    var picked = 0, refs = 0;
    try { picked = Number(callPage('typeof selectedStylePresets==="function"?selectedStylePresets().length:0')) || 0; } catch (e) {}
    try { refs = Number(callPage('typeof refImages!=="undefined"&&refImages?refImages.length:0')) || 0; } catch (e) {}
    return picked > 0 || refs > 0;
  }

  /* ★ 核心②：把原网页的「断点续写 / 中断确认 / 自动续写 / 轮次快照」全部清干净，
     让它把本次指令当成全新任务开局，而不是老项目中途续写。 */
  function cleanResumeState() {
    var expr = 'try{'
      + 'if(typeof stopGenerate==="function")stopGenerate(true);'
      + 'if(typeof mfClarifyPending!=="undefined")mfClarifyPending=null;'
      + 'if(typeof mfResumeMode!=="undefined")mfResumeMode=false;'
      + 'if(typeof mfResumeDom!=="undefined")mfResumeDom=null;'
      + 'if(typeof mfResumeUserNote!=="undefined")mfResumeUserNote="";'
      + 'if(typeof mfResumeHoldAfter!=="undefined")mfResumeHoldAfter=false;'
      + 'if(typeof mfAutoContinue!=="undefined")mfAutoContinue=null;'
      + 'if(typeof mfScriptGoal!=="undefined")mfScriptGoal=null;'
      + 'if(typeof mfTurnSnapshot!=="undefined")mfTurnSnapshot=null;'
      + 'if(typeof mfTurnCmd!=="undefined")mfTurnCmd="";'
      + 'if(typeof mfSkillPendingCmd!=="undefined")mfSkillPendingCmd=null;'
      + '}catch(e){console.error("mf clean state:",e);}';
    callPage(expr);
  }

  /* ★ 核心①第一步：清污染 → loadSkill → 写指令到指令框，但「不点开始」 */
  function prepareInstruction(skillKey, instruction, needStyle, fileName) {
    if (stopped) return;
    var want = String(instruction || "");
    gateArmed = true;   /* 闸门已武装：后续任何重复 start/自举都不得再弹 */
    pendingStart = { skillKey: skillKey, instruction: want, needStyle: !!needStyle, fileName: fileName || "" };
    gateReadySince = 0;
    dot("pause");
    /* ★ v29.26.s1：SSOT 链路闭合。自动化弹窗一律以总控台下发档位(consoleMode)为准，
       不再只在「本页是 manflow 占位档」时才纠正——否则创作台上次停在 api、
       总控台选了 local 时，新弹窗 boot 的应用一旦未落地就会锁死在 api。
       两种例外：①用户在本弹窗手动切过档（userOverrideMode）优先；
       ②manflow 占位档不可运行，绝不拿来覆盖。手动页不加载本脚本，零影响。 */
    var cur = readMode();
    /* ★ v29.26.s6：上方 want 是「指令文本」，绝不可复用同名 var —— var 是函数作用域，
       重复声明不报错但会直接覆盖，末尾写指令框就会写进档位串（"local"/"api"）。
       档位变量独立命名，从根上杜绝此类遮蔽。 */
    var targetMode = userOverrideMode || consoleMode;
    if (targetMode && targetMode !== "manflow" && cur !== targetMode) { applyMode(targetMode); cur = readMode(); }
    if (cur === "manflow") {
      hint("⚠ 当前是「漫流算力」占位档，无法真正生成；请在左栏切到本机算力 / 第三方API（会自动同步总控台）");
    }
    cleanResumeState();
    /* 只把指令写进指令框（让闸门检测到「指令已同步」）。loadSkill 延后到确认放行后：
       阶段②必须先选好画风，loadSkill 才能带上画风预选参数去请求技能。
       ★ v29.26.s6：此处 want 必须是上方的「指令文本」，不是档位值。 */
    callPage('if(typeof userInput!=="undefined"&&userInput){userInput.value=' + JSON.stringify(want) + ';}');
    paintGate("", false, false, 0);
    var g = document.getElementById("mfGate"); if (g) g.classList.add("on");
    hint("请核对指令、切好算力/地址，再点确认框里的「立即开始」；不会自动开始");
    if (gateTimer) clearInterval(gateTimer);
    gateTimer = setInterval(tickGate, 700);
    tickGate();
  }

  function paintGate(cmd, cmdOK, styleOK, left) {
    var t = document.getElementById("mfGateTitle");
    var d = document.getElementById("mfGateDesc");
    var c = document.getElementById("mfGateCmd");
    var st = document.getElementById("mfGateState");
    var f = document.getElementById("mfGateFile");
    var sy = document.getElementById("mfGateStyle");
    var sk = document.getElementById("mfGateSkip");
    var p = pendingStart || {};
    if (t) t.textContent = '🎯 阶段' + stage + ' · 请确认指令';
    if (d) d.textContent = '自动化已把指令写入创作台指令窗口，请核对；要改就直接改指令框，改完点「立即开始」。';
    if (c) c.textContent = cmd || p.instruction || "";
    if (f) { if (p.fileName) { f.style.display = ""; f.textContent = "📄 已自动载入：" + p.fileName; } else f.style.display = "none"; }
    if (sy) sy.style.display = p.needStyle ? "" : "none";
    if (sk) sk.style.display = p.needStyle ? "" : "none";
    if (st) {
      if (!cmdOK) { st.className = "gstate wait"; st.textContent = "⏳ 等待指令同步到指令窗口…"; }
      else if (p.needStyle && !styleOK) { st.className = "gstate wait"; st.textContent = "✓ 指令已同步 · ⏳ 请在创作台选画风（参考图 / 27 种预选）"; }
      else { st.className = "gstate"; st.textContent = "✓ 指令已就绪 · 请在创作台切好算力/地址后，点下方「确认无误，立即开始」"; }
    }
  }

  /* ★ v16：不再自动放行——必须用户点「确认无误，立即开始」才生成。
     原先 15 秒宽限到期自动 releaseGate，用户来不及切算力/地址，Strata 已抢跑；
     且手动加载技能会经 mfRunPendingSkillCommand 抢发一次。现在两处都堵死：
     ① 这里只检测指令就绪、只更新提示，绝不自动点开始；
     ② index.html 的 mfRunPendingSkillCommand 在自动化页不再自动发。
     「何时开始」完全交给用户在闸门面板上确认，杜绝任何抢跑。 */
  function tickGate() {
    if (!pendingStart || stopped) return;
    if (paused) return;
    var cmd = liveCmd();
    var cmdOK = !!cmd.trim();
    var styleOK = !pendingStart.needStyle || styleChosen();
    if (!cmdOK) { gateReadySince = 0; paintGate(cmd, false, styleOK, 0); return; }
    if (!styleOK) { gateReadySince = 0; paintGate(cmd, true, false, 0); return; }
    paintGate(cmd, true, true, 0);   /* 仅提示就绪，等待用户点确认；不自动放行 */
  }

  /* 用户点确认 / 宽限到 → 以指令框当前内容为准真正开始 */
  function releaseGate(skipStyle) {
    if (!pendingStart) return;
    var cmd = liveCmd();
    if (!cmd.trim()) { hint("⚠ 指令框为空，请先在创作台指令框填写指令"); return; }
    if (pendingStart.needStyle && !skipStyle && !styleChosen()) {
      hint("⚠ 请先在创作台上传画风参考图或选一种画风"); return;
    }
    var p = pendingStart; pendingStart = null;
    if (gateTimer) { clearInterval(gateTimer); gateTimer = null; }
    var g = document.getElementById("mfGate"); if (g) g.classList.remove("on");
    fireGenerate(p.skillKey, cmd);
  }

  /* ★ v9 真正代人点开始：加载技能后把指令写进指令框，再触发 sendMsgBtn.click()，
     走与手动点「开始」完全相同的 handler（mfPrefabShow / 轮次快照 / 指令转移到吐字窗
     / 确认态分支）。原网页 line3974 注释明确要求"复用 sendMsgBtn.click() 而不是另写
     一份发送逻辑"——v8 用 eval 直调 sendMessage() 绕过了这套前置逻辑，导致
     mfInputVal() 读到空、Failed to fetch，而手动点按钮能成功。 */
  function fireGenerate(skillKey, cmd) {
    if (stopped) return;
    chatBaseLen = readChat().length;   /* 记录基线，只检测本轮新增的失败文本 */
    hint("已确认指令 · 正在加载技能并代点开始…");
    dot("");
    var expr = '(async function(){'
      /* 先清技能挂起标记，避免 loadSkill 内部把它当成"加载后自动执行"而双发指令 */
      + 'if(typeof mfSkillPendingCmd!=="undefined"){mfSkillPendingCmd=null;}'
      + 'if(typeof loadSkill==="function"){try{await loadSkill(' + JSON.stringify(String(skillKey || "")) + ');}catch(e){console.error("mf loadSkill:",e);}}'
      + 'if(typeof mfSkillPendingCmd!=="undefined"){mfSkillPendingCmd=null;}'
      + 'if(typeof userInput!=="undefined"&&userInput){userInput.value=' + JSON.stringify(cmd) + ';}'
      /* ★ 代人点按钮：与手动完全同一条 handler，不再 eval 直调 sendMessage */
      + 'if(typeof sendMsgBtn!=="undefined"&&sendMsgBtn){try{sendMsgBtn.click();}catch(e){console.error("mf auto click:",e);}}'
      + 'else if(typeof sendMessage==="function"){try{sendMessage();}catch(e){console.error("mf auto send:",e);}}'
      + '})()';
    /* 等 loadSkill + sendMessage 真正启动后再开始轮询，避免技能加载期间误判完成 */
    var pr = callPage(expr);
    if (pr && typeof pr.then === "function") {
      try { pr.then(function () { watchGeneration(); }, function () { watchGeneration(); }); }
      catch (e) { setTimeout(watchGeneration, 1200); }
    } else {
      setTimeout(watchGeneration, 1200);
    }
  }

  /* 总控台下发 start */
  function prepareAndRun(skillKey, cmd, material) {
    if (!isText) return;
    /* ★ v17.1 幂等总闸：自举(localStorage)与 postMessage start 两条通道都会走到这里，
       且放行后 pendingStart 会被清空、旧判断失效。用独立标记彻底保证一个阶段只弹一次闸门。 */
    if (gateArmed) return;
    var instruction = String(cmd || "");
    if (!instruction.trim()) return;
    var src = String(material || "");
    if (!instruction) { hint("⚠ 未收到指令，请回总控台填写后重新提交"); return; }
    if (stage === 1) { prepareInstruction(skillKey, instruction, false, ""); return; }
    /* ★ v29.13：阶段②③剧本素材优先从同源产物索引按 runId + script 类取最新一条。
       ★ v29.34 双来源兜底：本地归档缺失（存储配额失败 / 阶段①手动上传未走 confirmStageDone 归档 /
       runId 对不上）时，回退用总控台 preparePending 已放进 pending.material 的完整剧本——
       它由 dashboard.pickScript() 取的就是「完整剧本（智能合并去重）」，与用户下载产物同源。
       两处都空才 artFail。彻底落实用户「把阶段①产物给②③、不设门槛」的诉求。 */
    var picked = artPick('script');
    var hasSrc = false;
    if (picked && String(picked.text || "").trim()) {
      src = String(picked.text);
      hasSrc = true;
    } else if (String(material || "").trim()) {
      /* 本地产物索引取不到 → 用传入的完整剧本兜底，绝不因归档缺失把已传来的剧本扔掉 */
      src = String(material);
      hasSrc = true;
      console.log('[mf-stage] stage' + stage + ' 本地产物缺失，回退用 pending.material（' + src.length + '字）');
    }
    if (!hasSrc) {
      try { localStorage.removeItem('mf_auto_pending_' + stage); } catch (e) {}
      artFail('剧本类');
      return;
    }
    /* 阶段②③：先把上阶段产物落到「+载入文件TXT」 */
    var title = (picked && picked.drama) || dramaTitle(src);
    var fileName = stage === 2
      ? ("项目1剧本" + (title ? "《" + title + "》" : "") + "-总纲剧本正文全套.txt")
      : ("项目1剧本" + (title ? "《" + title + "》" : "") + "-剧本正文.txt");
    var payload = stage === 3 ? scriptOnly(src) : src;
    if (!payload.trim()) {
      hint("⚠ 上阶段产物为空，阶段" + stage + "缺少素材；请回总控台检查阶段①是否完成");
      return;
    }
    var cv = scriptCoverage(payload);
    attachTxt(fileName, payload);
    /* ★ v29.29 自动化路径：显式启用全剧分批编排（与手动上传走同一个 mfBatch）。
       fileStore 里仍保留全剧 TXT 供查看/下载，但每轮 sendMessage 只注入本批素材。 */
    var batchPlanned = false;
    if (window.mfBatch && cv.count > 1) {
      try {
        var _cfg = callPage('typeof mfBatchConfig==="function" ? mfBatchConfig() : null') || {};
        var _bp = window.mfBatch.begin({ stage: stage, text: payload, skillKey: String(skillKey || ""),
          budget: _cfg.budget, ctxLimit: _cfg.ctxLimit, overheadTokens: _cfg.overheadTokens });
        batchPlanned = !!(_bp && _bp.batches && _bp.batches.length);
        if (batchPlanned) {
          window.mfBatchFinal = null;
          hint("阶段" + stage + " 全剧分批编排：" + _bp.batches.length + " 批 · 台账 "
            + _bp.totalUnits + " " + (_bp.mode === "asset" ? "条资产" : "集") + " · 每批 " + _bp.perBatch
            + " · 单次预算 " + _cfg.budget + " token");
          console.log('[mf-stage] batch plan:', _bp.mode, _bp.batches.length, 'batches,', _bp.totalUnits, 'units');
        }
      } catch (e) { console.warn('[mf-stage] batch begin failed', e); }
    }
    /* ★ v29.28：素材已是全剧合并稿，明确告知模型覆盖集数，杜绝"只按末尾几集建台账"。
       长输出写不满时按各自技能自带的分批交付标记逐批补齐，不得静默压缩台账条数。
       无集标题的短素材（如测试桩/自定义技能）不加这段，保持原有指令一字不变。 */
    var batchNote = (cv.count > 1)
      ? "\n\n【全剧素材说明｜创作台补充】本次载入的是阶段①完成的全部剧本合并稿，共 " + cv.count
        + " 集（第 " + cv.first + "–" + cv.last + " 集）。资产 / 分镜台账必须以全部集数逐场扫描的并集为准，"
        + "严禁只依据末尾几集或最后一集建台账，也不得只给几个代表资产；"
        + (batchPlanned ? "本阶段已启用全剧分批编排，逐批只交付本批清单，批间由创作台自动接力；不得缩减台账条数或写「待续」。"
                        : "单次输出写不满时按当前技能规定的分批交付标记逐批补齐，不得缩减台账条数或写「待续」。")
      : "";
    prepareInstruction(skillKey, instruction + batchNote, stage === 2, fileName);
  }

  /* ★ 核心③：轮询生成状态 + 失败保护（失败时不自动确认续写） */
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

      /* ★ v29.19 方案B：失败态优先独立处理，避免失败文本残留导致死循环。
         用户在失败态下点「开始」→ isGenerating() 再次变 true，据此判定"已恢复"：
         解除挂起、前移基线（跳过旧失败文本）、恢复完成监控。
         断点续写态(mfClarifyPending/mfTurnSnapshot)由创作台自己保留，本脚本绝不触碰——
         否则用户切算力后带不回原指令，模型另起炉灶乱写（"一切换算力就断链、输出脱节"的根因）。 */
      if (failureStalled) {
        if (generating) {
          failureStalled = false;
          chatBaseLen = readChat().length;  /* 前移基线，旧失败文本不再被当作本轮新增 */
          dot(""); hint("算力已恢复 · 继续监控本阶段生成");
          var stR = document.getElementById("mfGateState");
          if (stR) { stR.className = "gstate"; stR.textContent = "✓ 算力已恢复 · 正在续写本阶段"; }
          signal("stage_resumed", { stage: stage });
        }
        return;
      }

      var fresh = readChat().slice(chatBaseLen);
      /* 失败关键字：算力未连通 / 生成中断。
         不再"停表+全局stop+清空续写态"；进入等待修复态，不 stop、不清断点态、只发非致命提示。 */
      if (/请求异常|Failed to fetch|生成已中断|开工前先跟你确认/.test(fresh)) {
        failureStalled = true;
        dot("stop");
        hint("⚠ 算力请求失败：原指令与已写正文都保留着。请在本页切好算力后点「开始」继续本阶段，不必回总控台重来");
        var st = document.getElementById("mfGateState");
        if (st) { st.className = "gstate err"; st.textContent = "⚠ 算力未连通 · 原指令已保留，请切好算力后点本页「开始」续写（本阶段未停止）"; }
        /* 非致命信号：总控台只记日志、不 stop(false)，保住自动化链路与后续阶段 */
        signal("stage_stalled", { stage: stage, reason: "算力未连通 · 等待用户在本页切换算力后续写" });
        return;
      }
      /* ★ v18.1：用户点创作台「停止」实为暂停待续写。暂停 abort 后 isGenerating() 变 false、
         但正文只是半截——此时不能弹出阶段完成卡。用户再点「开始」断点续写、真正写完后
         mfStagePausedByUser 清零，这里才判完成弹卡让用户选下一阶段/留本页查看。 */
      var userPaused = false;
      try { userPaused = !!callPage('typeof mfStagePausedByUser==="boolean" && mfStagePausedByUser'); } catch (e) {}
      if (userPaused) { hint("已暂停 · 点创作台「开始」断点续写完，才会弹阶段完成确认"); return; }
      /* ★ v29.29 全剧分批编排：批次未跑完时绝不弹「阶段完成」卡、绝不归档半份产物。
         创作台侧按确定性游标自动接力，这里只持续监控并在提示里显示进度。 */
      var batchBusy = false, batchPr = null;
      try { batchPr = callPage('window.mfBatch && window.mfBatch.active() ? window.mfBatch.progress() : null');
            batchPr = batchPr ? JSON.parse(JSON.stringify(batchPr)) : null; } catch (e) { /* v29.29: 进度读取失败按未编排处理 */ }
      try { batchBusy = !!callPage('!!(window.mfBatch && window.mfBatch.active() && window.mfBatch.shouldContinue())'); } catch (e) { /* v29.29: 同上，不阻断完成监控 */ }
      if (batchBusy) {
        hint("全剧分批进行中 · 第 " + ((batchPr && batchPr.cursor) + 1) + "/" + (batchPr && batchPr.total)
          + " 批 · 每批只带本批素材，批间自动接力，全部完成后才进入下一阶段");
        return;
      }
      if (!generating && text.trim() && !doneSent) {
        doneSent = true;
        clearInterval(watchTimer); watchTimer = null;
        /* v19 半自动：文本阶段（1-3，剧本/生图提示词/生视频提示词）生成完不自动推进，
           弹右下角侧边确认卡，让用户先看/改正文，再手动点「进入下一阶段」。
           画布/剪辑台（4-5）保留原样：它们非文本正文，且自带「完成本阶段」放行按钮。 */
        if (stage <= 3) {
          finished = true;
          hint("阶段" + stage + " 生成完毕 · 请在侧边确认卡决定是否进入下一阶段");
          var card = document.getElementById("mfDoneCard");
          if (card) { expandDoneCard(); }
          else { /* 兜底：卡片不存在则退回自动回报，避免流程卡死 */
            signal("stage_done", { stage: stage, text: text, chars: text.length });
          }
        } else {
          finished = true;
          hint("本阶段生成完毕 · 已回报总控台");
          signal("stage_done", { stage: stage, text: text, chars: text.length });
        }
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
    /* ★ v10：全局控制消息不带 runId（总控台清场 stop），必须放行给所有历史标签页——
       它们 runId 是旧的，若按 runId 过滤就会被跳过、继续占着算力生成，正是 Failed to fetch 根因。
       带 runId 的普通指令维持原样，只作用于本轮任务。 */
    if (d.runId && runId && d.runId !== runId) return;
    if (d.type === "start") {
      /* gateArmed 在 prepareInstruction 里统一置位、放行后也不清；重复 start 一律忽略。
         比旧的 (armedByBoot && pendingStart) 更严密——pendingStart 放行后会被清空导致漏判。 */
      if (gateArmed) return;
      prepareAndRun(d.skillKey, d.cmd, d.material);
    }
    else if (d.type === "compute") {
      /* 总控台主动切档 / 已采纳本窗上报：一律以总控台为准，清掉本地临时覆盖标记 */
      if (d.mode) { consoleMode = normalizeMode(d.mode); userOverrideMode = ""; applyMode(d.mode); }
    }
    else if (d.type === "hint") { hint(d.text || ""); }
    else if (d.type === "pause") { setPaused(true, false); }
    else if (d.type === "resume") { setPaused(false, false); }
    else if (d.type === "stop") {
      doStop();
      /* 总控台强制清场（close:1）：自行关闭标签页，彻底清掉累积的残留网页 */
      if (d.close) {
        hint("已被总控台全局停止 · 本窗口即将关闭");
        setTimeout(function () { try { window.close(); } catch (e) {} }, 400);
      }
    }
    else if (d.type === "final") { finished = true; hint("全流程完成"); }
  }

  /* ★ v20 链式信号中继：下一阶段新窗是本窗在手势内 window.open 的，它的 opener=本窗
     （不是总控台）。同源下 BroadcastChannel/localStorage 可用，但链式开窗的 postMessage 仍最直接，
     所以新窗与总控台之间的消息必须经本窗逐级上抛/下传，否则新窗收不到 start、总控台收不到
     stage_done，流程卡死。用 e.source 精确区分「子窗上来」与「父窗/总控台下来」。 */
  window.addEventListener("message", function (e) {
    var d = e.data;
    if (!d || d.__mfStage !== 1) return;
    /* 上行：来自本窗开出的子窗（下一阶段）→ 原样上抛给父窗口，最终到总控台 */
    if (childWin && e.source === childWin) {
      if (parentWin) { try { parentWin.postMessage(d, "*"); } catch (e2) {} }
      return; /* 子窗的 stage_done/compute 不改本窗状态 */
    }
    /* 下行①：父窗口下发的、明确属于更下游阶段的指令 → 只下传子窗，本窗不处理 */
    if (d.from === 'bus' && childWin && typeof d.stage === 'number' && d.stage > stage) {
      try { childWin.postMessage(d, "*"); } catch (e2) {}
      return;
    }
    /* 下行②：全局控制指令（stop/pause/resume/compute/final 不带 stage）→ 本窗照常处理，
       同时下传子窗，保证「停止/暂停」能到达链式打开的每一个下游窗口 */
    if (d.from === 'bus' && childWin && !d.stage) {
      try { childWin.postMessage(d, "*"); } catch (e2) {}
    }
    handleCommand(d);
  });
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

  /* ★ 闸门自举：从总控台预写进同源 localStorage 的指令直接弹闸门。
     不依赖 BroadcastChannel 的 ready→start 握手（那条链路一旦某环丢失，闸门永不弹）。
     仅文本阶段①②③有闸门；runId 必须匹配，避免误读上一次任务的残留指令。 */
  function bootFromPending(){
    if (!isText || !runId) return false;
    var raw = "";
    try { raw = localStorage.getItem("mf_auto_pending_" + stage) || ""; } catch (e) { return false; }
    if (!raw) return false;
    var d = null;
    try { d = JSON.parse(raw); } catch (e) { return false; }
    if (!d || d.runId !== runId || !d.cmd) return false;
    /* 超过 30 分钟的旧指令视为残留，不弹（防止历史任务反复弹窗） */
    if (d.ts && (Date.now() - Number(d.ts) > 30 * 60 * 1000)) return false;
    armedByBoot = true;
    prepareAndRun(d.skillKey, d.cmd, d.material);
    hint("指令已就位 · 请核对并点确认框里的「立即开始」");
    return true;
  }

  /* ★ v21.1：只清「新建的下一步网页」吐字窗口里的上一步残留内容。
     背景：三个创作台同在 www.manflows.com 同源，共享 localStorage(manflows_live_session)。
     阶段①写剧本/暂停后，其吐字窗口正文（.msg.ai 节点）被 restoreLiveSession() 恢复进
     阶段②③新网页 → 模型把它当"已写正文/上文"，从上次写到的集号（如第143集）续写并死循环。
     ★ 只清吐字窗口残留，其它一律不动：
       - 只清 chatBox 里的 .msg.ai 节点 + fullAiText 引用（让"已写集号"扫描归零、新网页从零开始）；
       - 不动 fileStore（素材仍由 prepareAndRun→attachTxt 明确载入）；
       - 不动算力/API/地址/画风/历史产物等任何全局配置；
       - 阶段①完全跳过（stage>1 才清）——阶段①在同一页面内分批续写150集，绝不能清吐字窗口。
     时序：index.html 的 initUI()(restoreLiveSession) 在本脚本加载前已执行，残留此时已恢复，
     boot() 里清正好覆盖它；放在 boot 最开头、闸门弹出前完成。 */
  function clearInheritedChat() {
    if (stage <= 1 || !isText) return;
    /* ★ 显式规则(v23)：自动化新建网页一律「不参考」上一阶段的吐字残留与续写锚点。
       置位是逻辑层的明确声明——即便物理清空因现场恢复时序漏掉某项，生成时也不读取它们。
       阶段①不置位(靠吐字窗口分批续写)、手动网页不加载本脚本，二者零影响。 */
    var expr = 'try{'
      + 'if(typeof mfStageIgnoreResidue!=="undefined")mfStageIgnoreResidue=true;'
      + 'if(typeof chatBox!=="undefined"&&chatBox){'
      +   'var _ai=chatBox.querySelectorAll(".msg.ai");'
      +   'for(var _i=0;_i<_ai.length;_i++){try{_ai[_i].remove();}catch(e){}}'
      + '}'
      + 'if(typeof fullAiText!=="undefined")fullAiText="";'
      + 'if(typeof aiMsgDom!=="undefined")aiMsgDom=null;'
      + 'if(typeof baseMsgDom!=="undefined")baseMsgDom=null;'
      /* 续写锚点与吐字窗口同属上一阶段的现场残留：不清则 isAutoContinue=true，
         阶段③会被当成"从第143集续写分镜"→ 死循环。只在新网页(stage>1)清。 */
      + 'if(typeof mfAutoContinue!=="undefined")mfAutoContinue=null;'
      + 'if(typeof mfScriptGoal!=="undefined")mfScriptGoal=null;'
      + 'if(typeof mfWasGenerating!=="undefined")mfWasGenerating=false;'
      + '}catch(e){console.error("mf clear inherited chat:",e);}';
    callPage(expr);
  }

  function boot() {
    clearInheritedChat();   /* ★ v21.1：仅阶段②③新建网页清吐字窗口残留，阶段①不动 */
    css(); buildBar(); ensureCanvasAuto();
    var want = normalizeMode(qs.get("mfCompute"));
    if (want) applyMode(want);
    watchCompute();
    hint(isText ? "等待总控台代点生成…" : "网页自动执行中 · 可直接介入");
    /* 优先本地自举弹闸门；成功则仍发 ready 让总控台同步状态，但 start 会被幂等忽略 */
    var _armed = false;
    try { _armed = bootFromPending(); } catch (e) {}
    signal("ready");
    setTimeout(function () { signal("ready"); }, 1200);
    setTimeout(function () { signal("ready"); }, 3000);
    if (!_armed) hint(isText ? "等待总控台指令…" : "网页自动执行中 · 可直接介入");
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
