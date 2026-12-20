/* ============================================================
   漫流AI自动化总控台 ⇄ 漫流编导创作台 / 导演画布 接续脚本
   ------------------------------------------------------------
   这两个页面原来是"人往里粘内容"。现在总控台的工位跑完一单，
   人点「在创作台接着改 / 在导演画布排」，就带 ?mfRun=<run_id> 打开，
   本脚本把那一单的产物按这两个页面**本来就认的格式**递进去：

   · 创作台(index.html)：把剧本分镜写成一段提示词，填进输入框，人改完点「开始」
   · 导演画布(canvas.html)：用它们自己的交接协议
     （IndexedDB manflows_canvas_db / store inbox + BroadcastChannel manflows_canvas）
     投一条 payload，画布启动时自己会建节点。

   不改它们任何业务逻辑，只加这一个文件。
   ============================================================ */
(function () {
  "use strict";

  var q = new URLSearchParams(location.search);
  var runId = q.get("mfRun") || "";
  var station = q.get("mfStation") || "";
  var from = q.get("mfFrom") || "";
  if (!runId || from !== "xinghe") return;
  /* v9：自动化场景（带 mfStage）不在这里全局短路——画布阶段④仍要靠 intoCanvas
     把后端产物投进画布。真正要防的是「创作台指令框被续跑文本覆盖」，放到下面
     fetchInbox().then 里精准判断：只有创作台 + 自动化才跳过 intoCreative。 */

  /* v0.8.1：mfBase = 总控台 API 根（含 /control 前缀），由总控台拼好带过来；
     老链接只有 mfApi（站点根）时回退兼容。同源部署留空即走相对路径。 */
  var API = (q.get("mfBase") || q.get("mfApi") || "").replace(/\/+$/, "");
  /* ★ v29.23.s3：身份只认同源 localStorage，不再读 URL mfCid（会进历史/分享链接泄露）。
     总控台 initIdentity 在 /api/identity 拿到签名 token 后写 mf_console_token；
     优先签名 token，其次裸 id（开放模式 client_token==client_id，行为不变）。
     mf_console_cid 仅作老版本兼容。 */
  function localCid(){
    try{return localStorage.getItem("mf_console_token")||localStorage.getItem("xinghe_client_id")||localStorage.getItem("mf_console_cid")||"";}catch(e){return "";}
  }
  var CID = localCid();
  function apiUrl(path) { return API + path; }
  function authHeaders(extra) {
    var h = extra || {};
    if (CID) h["X-Client-Id"] = CID;
    return h;
  }
  /* 暴露给画布内联脚本（xingheSyncBack）用，避免改动画布业务代码 */
  window.XINGHE_API = API;
  window.XINGHE_CID = CID;

  /* 公网画布走 /canvas（/canvas.html 会 308 到 /canvas），两种路径都认 */
  var isCanvas = /(?:^|\/)canvas(?:\.html)?$/i.test(location.pathname);

  /* 工位 id → 中文名（后端 pack.yaml 里的 stations 顺序） */
  var STN = { script: "剧本创作", review: "人工审核", image_prompt: "图片提示词",
    render: "图片生成", video_prompt: "视频提示词", video: "视频生成",
    voice: "配音", assemble: "合成", publish: "发布" };
  var BOX = "xinghe-bridge";

  /* ---------- 小工具 ---------- */
  function banner(text, tone) {
    var old = document.getElementById(BOX);
    if (old) old.remove();
    var d = document.createElement("div");
    d.id = BOX;
    var color = tone === "err" ? "#ff6b7a" : tone === "warn" ? "#ffb43c" : "#28e6cd";
    d.style.cssText =
      "position:fixed;left:50%;transform:translateX(-50%);top:46px;z-index:99999;" +
      "background:rgba(8,18,26,.94);border:1px solid " + color + ";color:#d6fff8;" +
      "border-radius:6px;padding:4px 11px;font-size:11px;line-height:1.5;max-width:60vw;" +
      "white-space:nowrap;overflow:hidden;text-overflow:ellipsis;pointer-events:none;" +
      "box-shadow:0 6px 20px rgba(0,0,0,.45);font-family:-apple-system,'PingFang SC',system-ui,sans-serif";
    d.innerHTML = text;
    document.body.appendChild(d);
    setTimeout(function () { if (d.parentNode) { d.style.transition = "opacity .6s"; d.style.opacity = "0"; } }, 6000);
    setTimeout(function () { if (d.parentNode) d.remove(); }, 7000);
    return d;
  }

  function fetchInbox() {
    return fetch(apiUrl("/studio/inbox/" + encodeURIComponent(runId)),
      { cache: "no-store", headers: authHeaders({}) })
      .then(function (r) {
        if (!r.ok) throw new Error("取产物失败 " + r.status);
        return r.json();
      });
  }

  /* 把一单的产物拼成这两个页面认的文本（▌ 开头＝一条资产，画布按条切节点） */
  function buildText(d) {
    var L = [];
    L.push("▌全剧设定");
    L.push("剧名：" + (d.title || "未命名"));
    L.push("画风：" + (d.style || ""));
    (d.shots || []).forEach(function (s, i) {
      var p = (d.image_prompts || [])[i] || {};
      L.push("");
      L.push("▌镜头" + (s.id || i + 1) + " · " + (s.shot_type || ""));
      L.push((p.positive || ((d.style || "") + "，" + (s.visual || ""))));
      L.push("台词：" + (s.line || "—"));
      if (p.negative) L.push("负向：" + p.negative);
    });
    return L.join("\n");
  }

  /* ---------- 画布：走它自己的收件箱协议 ---------- */
  function putCanvasInbox(payload) {
    return new Promise(function (resolve) {
      var req;
      try { req = indexedDB.open("manflows_canvas_db", 1); }
      catch (e) { resolve(false); return; }
      req.onupgradeneeded = function () {
        var db = req.result;
        if (!db.objectStoreNames.contains("inbox")) db.createObjectStore("inbox", { keyPath: "id" });
        if (!db.objectStoreNames.contains("canvas")) db.createObjectStore("canvas");
      };
      req.onerror = function () { resolve(false); };
      req.onsuccess = function () {
        var db = req.result;
        try {
          var tx = db.transaction("inbox", "readwrite");
          tx.objectStore("inbox").put(payload);
          tx.oncomplete = function () { db.close(); resolve(true); };
          tx.onerror = function () { db.close(); resolve(false); };
        } catch (e) { db.close(); resolve(false); }
      };
    });
  }

  /* 把十工位产物排成有序节点链：资产图词(C01/S01/P01) → 生图；视频词(E01S01T01) → 参考生视频。
     每条自带提示词 + 参考资产编号，画布按 xingheNodes 一次建好并连线。 */
  function buildNodes(d) {
    var nodes = [];
    /* code → 已生成产物（图/视频）。产物本来就缓存在浏览器端查看（公网 /files 直链），
       这里只把 URL 随节点投递给画布，画布据此自动填结果节点 + 历史库，无需用户手点。 */
    var productOf = {};
    function fileUrl(rel) {
      if (!rel) return "";
      return API + "/files/" + encodeURIComponent(runId) + "/" + String(rel).split("/").map(encodeURIComponent).join("/")
        + (CID ? "?cid=" + encodeURIComponent(CID) : "");
    }
    (d.assets || []).forEach(function (a) {
      var code = (a.meta && a.meta.code) || a.code || "";
      var rel = a.rel || "";
      if (code && rel) productOf[code] = { kind: "image", url: fileUrl(rel), name: a.name || code };
    });
    (d.videos || []).forEach(function (v) {
      if (v.kind && v.kind !== "video") return;
      var code = (v.meta && v.meta.code) || v.code || "";
      var rel = v.rel || "";
      if (code && rel) productOf[code] = { kind: "video", url: fileUrl(rel), name: v.name || code,
        duration: (v.meta && v.meta.duration) || 5 };
    });
    (d.asset_prompts || []).forEach(function (a) {
      var code = a.code || a.id || "";
      var text = [a.prompt || a.positive || "", a.negative ? ("负向：" + a.negative) : ""].filter(Boolean).join("\n");
      nodes.push({ type: "image", code: code, kind: "生图", title: code + " " + (a.name || a.category || ""),
        text: text, refs: [code], product: productOf[code] || null });
    });
    (d.video_prompts || []).forEach(function (p) {
      var code = p.code || p.id || "";
      nodes.push({ type: "video", code: code, kind: "生视频", title: code,
        text: p.prompt || "", refs: p.refs || [], duration: p.duration || 5,
        product: productOf[code] || null });
    });
    /* 旧包没有编号资产时退回按镜头拆 */
    if (!nodes.length && (d.shots || []).length) {
      (d.shots || []).forEach(function (s, i) {
        var ip = (d.image_prompts || [])[i] || {};
        nodes.push({ type: "image", code: String(s.id || i + 1), kind: "生图",
          title: "镜头" + (s.id || i + 1), text: ip.positive || s.visual || "", refs: [] });
      });
    }
    return nodes;
  }

  function intoCanvas(d) {
    var nodes = buildNodes(d);
    var drama = d.drama || d.title || "";
    var payload = {
      id: "xh_" + runId,
      ts: Date.now(),
      title: "漫流AI · " + (drama || runId.slice(-8)),
      drama: drama,
      skillKey: "xinghe",
      target: "new",
      text: buildText(d),              // 旧链路保留：兼容未升级的画布
      xingheNodes: nodes,             // 新链路：有序节点链
      runId: runId, rev: d.rev || 0
    };
    banner("正在把「" + (d.title || "这一单") + "」的 " + nodes.length + " 条工作流送进导演画布…");
    var newDoc = q.get("mfNewDoc");
    putCanvasInbox(payload).then(function (ok) {
      if (newDoc) {
        banner(ok ? "已投递「" + nodes.length + "」条有序工作流到画布" : "投递失败：本地存储不可用", ok ? "ok" : "err");
        return;
      }
      /* ★ v29.23.s3：二次跳转不再透传 mfCid；同源 localStorage 天然跨页面保持身份 */
      var pass = "mfRun=" + encodeURIComponent(runId) +
        "&mfFrom=xinghe&mfNewDoc=" + encodeURIComponent(payload.id) +
        "&mfStation=" + encodeURIComponent(station) +
        "&mfApi=" + encodeURIComponent(q.get("mfApi") || "") +
        "&mfBase=" + encodeURIComponent(API);
      var url = location.pathname.replace(/(?:^|\/)canvas(?:\.html)?$/i, "/canvas.html") + "?" + pass;
      location.replace(url);
    });
  }

  /* ---------- 创作台：把产物写成一段可直接续跑的提示词 ---------- */
  function intoCreative(d) {
    var shots = d.shots || [];
    var lines = [];
    lines.push("接着这一单往下改（来自漫流AI自动化总控台 · 工位：" + (STN[station] || station || "剧本创作") + "）");
    lines.push("剧名：" + (d.title || ""));
    lines.push("画风：" + (d.style || ""));
    lines.push("请保留以上设定，按下面的分镜继续深化：镜头画面更具体、台词更口语，人物外貌前后一致。");
    lines.push("");
    shots.forEach(function (s, i) {
      var p = (d.image_prompts || [])[i] || {};
      lines.push("镜头" + (s.id || i + 1) + "（" + (s.shot_type || "") + "）：" + (s.visual || ""));
      if (s.line) lines.push("  台词：" + s.line);
      if (p.positive) lines.push("  已出图提示词：" + p.positive);
    });
    var text = lines.join("\n");

    var ta = document.getElementById("userInput");
    var tries = 0;
    (function place() {
      ta = document.getElementById("userInput");
      if (ta) {
        ta.value = text;
        ta.dispatchEvent(new Event("input", { bubbles: true }));
        ta.focus();
        ta.setSelectionRange(0, 0);
        ta.scrollTop = 0;
        var hi = "0 0 0 2px #28e6cd,0 0 22px rgba(40,230,205,.35)";
        ta.style.transition = "box-shadow .4s";
        ta.style.boxShadow = hi;
        setTimeout(function () { ta.style.boxShadow = ""; }, 5200);
        var t = document.createElement("div");
        t.textContent = "漫流AI已填入 " + shots.length + " 个镜头 · 改完点「开始」";
        t.style.cssText = "position:absolute;right:6px;top:-24px;z-index:999;background:rgba(8,18,26,.95);" +
          "border:1px solid #28e6cd;color:#d6fff8;border-radius:5px;padding:2px 8px;font-size:10.5px;" +
          "font-family:-apple-system,'PingFang SC',system-ui,sans-serif;pointer-events:none;transition:opacity .6s";
        var host = ta.parentNode;
        if (getComputedStyle(host).position === "static") host.style.position = "relative";
        host.appendChild(t);
        setTimeout(function () { t.style.opacity = "0"; }, 5200);
        setTimeout(function () { if (t.parentNode) t.remove(); }, 5900);
        return;
      }
      if (++tries < 40) setTimeout(place, 250);
      else banner("没找到输入框，页面可能改了结构（" + runId + "）", "warn");
    })();
  }

  /* ---------- 顺手把总控台的算力地址填进来（只在用户没填过时动） ---------- */
  function seedBase() {
    try {
      if (localStorage.getItem("manflows_local_base")) return;
      fetch(apiUrl("/config"), { headers: authHeaders({}) }).then(function (r) { return r.json(); }).then(function (c) {
        var llm = (c.connectors && c.connectors.llm && c.connectors.llm.base_url) || "";
        if (!llm) return;
        var base = llm.replace(/\/v1\/?$/i, "").replace(/\/+$/, "");
        localStorage.setItem("manflows_local_base", base);
        var list = [];
        try { list = JSON.parse(localStorage.getItem("manflows_local_bases") || "[]") || []; } catch (e) { list = []; }
        if (list.indexOf(base) < 0) { list.unshift(base); localStorage.setItem("manflows_local_bases", JSON.stringify(list)); }
      }).catch(function () {});
    } catch (e) {}
  }
  seedBase();

  /* 从总控台进入画布时，显示「回写总控台」按钮：改词 / 换参考后一键同步 */
  if (isCanvas) {
    (function bindSync() {
      var btn = document.getElementById("xhSyncBtn");
      if (btn) {
        btn.style.display = "";
        btn.onclick = function () {
          if (typeof window.xingheSyncBack === "function") window.xingheSyncBack();
          else banner("画布尚未加载完成，请稍后再点", "warn");
        };
      } else {
        setTimeout(bindSync, 300);
      }
    })();
  }

  fetchInbox()
    .then(function (d) {
      if (isCanvas) { intoCanvas(d); return; }        /* 画布（含自动化阶段④）：照常投递产物 */
      /* 创作台：自动化五阶段（带 mfStage）的指令框由 mf-stage.js 确认闸门写入，
         绝不能被这里的「接着这一单往下改」续跑文本覆盖（剧名/画风常为空 →
         Failed to fetch + 误判断点续写）。仅手动接续入口（无 mfStage）才填。 */
      if (q.get("mfStage")) return;   /* 自动化：seedBase 已在上方无条件调用 */
      intoCreative(d);
    })
    .catch(function (e) { banner("接续失败：" + e.message, "err"); });
})();
