/* ============================================================
   漫流产物面板：从总控台读取自动化 run 的全部产物，查看/编辑/保存/级联重跑
   ------------------------------------------------------------
   · 依赖 mf-compute-bridge.js 提供的 window.MF.* 产物接口；
   · 后端为唯一源；编辑写后端 artifact_edits 表，覆盖前自动留快照；
   · 媒体产物只读，改提示词后点「重新生成下游」触发级联重跑；
   · 三个网页引入本脚本即可顶栏出现「📦 产物」按钮。
   ============================================================ */
(function () {
  "use strict";
  if (window.__MF_ARTIFACTS_UI__) return;
  window.__MF_ARTIFACTS_UI__ = true;

  var PAGE = /canvas(?:\.html)?$/i.test(location.pathname) ? "canvas"
    : /editor(?:\.html)?$/i.test(location.pathname) ? "editor" : "creative";

  var state = { runId: "", items: [], current: null, dirty: false };

  function css() {
    if (document.getElementById("mfArtCss")) return;
    var s = document.createElement("style");
    s.id = "mfArtCss";
    s.textContent = [
      ".mf-art-btn{cursor:pointer}",
      ".art-overlay{position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:99990;display:none;align-items:center;justify-content:center}",
      ".art-overlay.open{display:flex}",
      ".art-box{width:min(1080px,94vw);height:min(760px,92vh);background:var(--card,#182430);color:var(--fg,#dce8f0);border:1px solid var(--border,#2f6f8f);border-radius:14px;display:flex;flex-direction:column;overflow:hidden;font-size:13px}",
      ".art-head{display:flex;align-items:center;gap:10px;padding:12px 16px;border-bottom:1px solid var(--border,#2f6f8f);flex-wrap:wrap}",
      ".art-head b{font-size:15px;font-weight:500}",
      ".art-head .art-runsel{flex:1;min-width:180px;padding:6px 8px;border-radius:6px;background:var(--bg2,#0f1a24);color:inherit;border:1px solid var(--border,#2f6f8f)}",
      ".art-x{cursor:pointer;border:0;background:transparent;color:inherit;font-size:20px;line-height:1;padding:2px 8px}",
      ".art-body{display:flex;flex:1;min-height:0}",
      ".art-side{width:210px;flex:0 0 210px;border-right:1px solid var(--border,#2f6f8f);overflow:auto;padding:8px}",
      ".art-grp{font-size:11px;color:#7fb6d4;margin:10px 6px 4px;letter-spacing:.5px}",
      ".art-item{display:flex;align-items:center;gap:6px;padding:7px 9px;border-radius:7px;cursor:pointer;margin-bottom:2px;white-space:nowrap}",
      ".art-item:hover{background:rgba(80,150,190,.16)}",
      ".art-item.active{background:rgba(40,130,175,.32)}",
      ".art-item .dot{width:7px;height:7px;border-radius:50%;flex:0 0 7px;background:#4a9ec4}",
      ".art-item .dot.edited{background:#59c17a}",
      ".art-item .dot.missing{background:#666}",
      ".art-item .nm{overflow:hidden;text-overflow:ellipsis}",
      ".art-item .tag{margin-left:auto;font-size:10px;color:#88a}",
      ".art-main{flex:1;min-width:0;display:flex;flex-direction:column}",
      ".art-tools{display:flex;align-items:center;gap:8px;padding:9px 14px;border-bottom:1px solid var(--border,#2f6f8f);flex-wrap:wrap}",
      ".art-tools .art-title{font-size:14px;font-weight:500;margin-right:auto}",
      ".art-btn{padding:6px 12px;border-radius:6px;border:1px solid var(--border,#2f6f8f);background:rgba(60,120,155,.22);color:inherit;cursor:pointer;font-size:12px}",
      ".art-btn.pri{background:#1d6fa5;color:#fff;border-color:#1d6fa5}",
      ".art-btn.warn{background:#8a5a1f;color:#fff;border-color:#8a5a1f}",
      ".art-btn:disabled{opacity:.45;cursor:not-allowed}",
      ".art-edit{flex:1;min-height:0;margin:12px 14px;padding:12px;border-radius:8px;border:1px solid var(--border,#2f6f8f);background:var(--bg2,#0f1a24);color:inherit;font:12px/1.6 var(--mono,ui-monospace,monospace);resize:none;white-space:pre;overflow:auto}",
      ".art-media{flex:1;min-height:0;overflow:auto;padding:14px;display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px}",
      ".art-media figure{margin:0;border:1px solid var(--border,#2f6f8f);border-radius:8px;overflow:hidden;background:var(--bg2,#0f1a24)}",
      ".art-media img,.art-media video{width:100%;display:block;aspect-ratio:16/9;object-fit:cover}",
      ".art-media figcaption{padding:6px 8px;font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
      ".art-foot{padding:8px 14px;border-top:1px solid var(--border,#2f6f8f);font-size:11px;color:#8fb;display:flex;gap:14px;flex-wrap:wrap}",
      ".art-ver{position:absolute;max-width:320px;background:var(--card,#182430);border:1px solid var(--border,#2f6f8f);border-radius:8px;padding:8px;z-index:2;box-shadow:0 6px 24px rgba(0,0,0,.4)}",
      ".art-ver div{padding:5px 8px;cursor:pointer;border-radius:5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
      ".art-ver div:hover{background:rgba(80,150,190,.2)}",
      ".art-msg{padding:8px 14px;font-size:12px;min-height:18px;color:#f0c674}"
    ].join("\n");
    document.head.appendChild(s);
  }

  function MF() { return window.MF || {}; }

  function injectButton() {
    var host = document.querySelector("#mainToolbar") || document.querySelector(".topbar")
      || document.querySelector(".header-bar") || document.body;
    if (!host || document.getElementById("mfArtBtn")) return;
    var b = document.createElement("button");
    b.type = "button";
    b.className = ctrlClass();
    b.id = "mfArtBtn";
    b.textContent = "📦 产物";
    b.title = "查看/编辑自动化包生成的全部产物，保存后可级联重跑下游";
    b.addEventListener("click", openPanel);
    if (host.firstChild) host.insertBefore(b, host.firstChild); else host.appendChild(b);
  }
  function ctrlClass() {
    var probe = document.querySelector(".ctrl-btn");
    return probe ? "ctrl-btn" : "tb-btn";
  }

  function buildPanel() {
    if (document.getElementById("artOverlay")) return;
    var o = document.createElement("div");
    o.id = "artOverlay";
    o.className = "art-overlay";
    o.innerHTML = [
      '<div class="art-box">',
      '  <div class="art-head">',
      '    <b>📦 漫流自动化产物</b>',
      '    <select class="art-runsel" id="artRunSel"><option>加载中…</option></select>',
      '    <button class="art-btn" id="artRefresh">↻ 刷新</button>',
      '    <button class="art-x" id="artClose" title="关闭">×</button>',
      '  </div>',
      '  <div class="art-body">',
      '    <div class="art-side" id="artSide"></div>',
      '    <div class="art-main">',
      '      <div class="art-tools">',
      '        <span class="art-title" id="artTitle">请选择产物</span>',
      '        <button class="art-btn" id="artVerBtn" title="查看历史版本">🕘 版本</button>',
      '        <button class="art-btn pri" id="artSave" disabled>💾 保存</button>',
      '        <button class="art-btn warn" id="artRegen" disabled>⚡ 重新生成下游</button>',
      '        <button class="art-btn" id="artImportCanvas" style="display:none" title="把本类图/视频按类别归档进导演画布的历史结果总览库">⊞ 纳入画布历史库</button>',
      '      </div>',
      '      <div class="art-msg" id="artMsg"></div>',
      '      <textarea class="art-edit" id="artEdit" spellcheck="false" style="display:none"></textarea>',
      '      <div class="art-media" id="artMedia" style="display:none"></div>',
      '    </div>',
      '  </div>',
      '  <div class="art-foot">',
      '    <span>✅ 后端为唯一源</span><span>编辑保存前自动留快照，可回退</span>',
      '    <span>媒体产物改对应提示词后重生成</span>',
      '  </div>',
      '</div>'
    ].join("");
    document.body.appendChild(o);
    o.addEventListener("click", function (e) { if (e.target === o) closePanel(); });

    document.getElementById("artClose").onclick = closePanel;
    document.getElementById("artRefresh").onclick = function () { loadRuns().then(function () { if (state.runId) loadArtifacts(); }); };
    document.getElementById("artRunSel").onchange = function (e) { state.runId = e.target.value; loadArtifacts(); };
    document.getElementById("artSave").onclick = saveCurrent;
    document.getElementById("artRegen").onclick = regen;
    document.getElementById("artImportCanvas").onclick = importToCanvas;
    document.getElementById("artVerBtn").onclick = toggleVersions;
    document.getElementById("artEdit").addEventListener("input", function () {
      state.dirty = true;
      document.getElementById("artSave").disabled = false;
    });
  }

  function openPanel() {
    css();
    buildPanel();
    document.getElementById("artOverlay").classList.add("open");
    loadRuns();
  }
  function closePanel() {
    var o = document.getElementById("artOverlay");
    if (o) o.classList.remove("open");
  }

  function msg(t, isErr) {
    var m = document.getElementById("artMsg");
    if (m) { m.textContent = t || ""; m.style.color = isErr ? "#ff8a7a" : "#f0c674"; }
  }

  function loadRuns() {
    var sel = document.getElementById("artRunSel");
    if (!sel) return Promise.resolve();
    sel.innerHTML = '<option>加载中…</option>';
    var m = MF();
    if (!m.fetchRecentRuns) { sel.innerHTML = '<option>桥接脚本未加载</option>'; return Promise.resolve(); }
    return m.fetchRecentRuns(30).then(function (d) {
      var runs = (d && d.runs) || [];
      var done = runs.filter(function (r) { return r.status === "done" || r.status === "waiting_human"; });
      if (!done.length) { sel.innerHTML = '<option value="">暂无已完成的自动化任务</option>'; return; }
      var keep = state.runId && done.some(function (r) { return r.run_id === state.runId; }) ? state.runId : done[0].run_id;
      sel.innerHTML = done.map(function (r) {
        var nm = (r.pack_name || r.pack_id || "任务").slice(0, 14);
        var ts = r.created_at ? new Date(r.created_at * 1000).toLocaleString("zh-CN", { hour12: false }).slice(5) : "";
        return '<option value="' + esc(r.run_id) + '">' + esc(nm) + ' · ' + esc(ts) + ' · ' + esc(String(r.run_id).slice(-8)) + '</option>';
      }).join("");
      sel.value = keep;
      state.runId = keep;
      return loadArtifacts();
    }).catch(function (e) { sel.innerHTML = '<option>加载失败：' + esc(e.message || "") + '</option>'; });
  }

  function loadArtifacts() {
    if (!state.runId) return Promise.resolve();
    msg("加载产物中…");
    return MF().fetchArtifacts(state.runId).then(function (d) {
      state.items = (d && d.artifacts) || [];
      renderSide();
      var first = state.items.find(function (a) { return a.status === "ready"; });
      if (first) selectArtifact(first.kind);
      msg("共 " + state.items.length + " 类产物");
    }).catch(function (e) { msg("加载失败：" + (e.message || e), true); });
  }

  function groupOf(kind) {
    if (["premise", "outline", "setting", "episode"].indexOf(kind) >= 0) return "前期 · 策划";
    if (kind === "script") return "中期 · 剧本";
    if (["asset_prompt", "asset_image"].indexOf(kind) >= 0) return "中期 · 资产";
    if (["video_prompt", "video"].indexOf(kind) >= 0) return "后期 · 视频";
    if (["edit", "publish"].indexOf(kind) >= 0) return "后期 · 剪辑与打包";
    return "其它";
  }

  function renderSide() {
    var side = document.getElementById("artSide");
    if (!side) return;
    var groups = {}, order = [];
    state.items.forEach(function (a) {
      var g = groupOf(a.kind);
      if (!groups[g]) { groups[g] = []; order.push(g); }
      groups[g].push(a);
    });
    side.innerHTML = order.map(function (g) {
      return '<div class="art-grp">' + esc(g) + '</div>' + groups[g].map(function (a) {
        var dot = a.edited ? "edited" : (a.status === "missing" ? "missing" : "");
        var tag = a.is_media ? "媒体" : (a.edited ? "已改" : "");
        return '<div class="art-item' + (state.current === a.kind ? " active" : "") + '" data-kind="' + esc(a.kind) + '">'
          + '<span class="dot ' + dot + '"></span><span class="nm">' + esc(a.name) + '</span>'
          + (tag ? '<span class="tag">' + tag + '</span>' : '') + '</div>';
      }).join("");
    }).join("");
    side.querySelectorAll(".art-item").forEach(function (el) {
      el.onclick = function () { selectArtifact(el.getAttribute("data-kind")); };
    });
  }

  function selectArtifact(kind) {
    var a = state.items.find(function (x) { return x.kind === kind; });
    if (!a) return;
    if (state.dirty && !confirm("当前产物有未保存的修改，确定切换？")) return;
    state.current = kind;
    state.dirty = false;
    renderSide();
    document.getElementById("artTitle").textContent = a.name + (a.edited ? "（已编辑）" : "");
    var ed = document.getElementById("artEdit");
    var md = document.getElementById("artMedia");
    var save = document.getElementById("artSave");
    var regen = document.getElementById("artRegen");
    if (a.is_media) {
      ed.style.display = "none";
      md.style.display = "grid";
      save.disabled = true;
      regen.disabled = false;
      renderMedia(a);
      var imp = document.getElementById("artImportCanvas");
      if (imp) imp.style.display = PAGE === "canvas" ? "" : "none";
    } else {
      var imp2 = document.getElementById("artImportCanvas");
      if (imp2) imp2.style.display = "none";
      md.style.display = "none";
      ed.style.display = "block";
      ed.value = typeof a.content === "string" ? a.content : JSON.stringify(a.content, null, 2);
      save.disabled = false;
      regen.disabled = false;
    }
    msg("");
  }

  function renderMedia(a) {
    var md = document.getElementById("artMedia");
    var files = a.files || [];
    var cid = "";
    try { cid = window.MF_CONSOLE_CID || localStorage.getItem("mf_console_token") || localStorage.getItem("mf_console_cid") || ""; } catch (e) {}
    if (!files.length) { md.innerHTML = '<div style="padding:20px;color:#8fb">该类暂无产物，先运行到 this 工位</div>'; return; }
    md.innerHTML = files.map(function (f) {
      var url = "/files/" + encodeURIComponent(state.runId) + "/" + f.split("/").map(encodeURIComponent).join("/")
        + (cid ? "?cid=" + encodeURIComponent(cid) : "");
      var full = (window.MF && window.MF.apiBase ? window.MF.apiBase : "") + url;
      var isVid = /\.mp4$/i.test(f);
      return '<figure>' + (isVid
        ? '<video src="' + esc(full) + '" controls preload="metadata"></video>'
        : '<img src="' + esc(full) + '" alt="' + esc(f) + '" loading="lazy">')
        + '<figcaption title="' + esc(f) + '">' + esc(f.split("/").pop()) + '</figcaption></figure>';
    }).join("");
  }

  function saveCurrent() {
    if (!state.current) return;
    var a = state.items.find(function (x) { return x.kind === state.current; });
    if (!a || a.is_media) return;
    var raw = document.getElementById("artEdit").value;
    var content = raw;
    if (typeof a.content !== "string") {
      try { content = JSON.parse(raw); }
      catch (e) { msg("JSON 格式错误，请检查后重试：" + e.message, true); return; }
    }
    msg("保存中…");
    MF().saveArtifact(state.runId, state.current, content, "创作台编辑").then(function () {
      state.dirty = false;
      document.getElementById("artSave").disabled = true;
      msg("已保存，可点「⚡ 重新生成下游」让下游同步更新");
      loadArtifacts();
    }).catch(function (e) { msg("保存失败：" + (e.message || e), true); });
  }

  function regen() {
    if (!state.current || !state.runId) return;
    var a = state.items.find(function (x) { return x.kind === state.current; });
    var label = a ? a.name : state.current;
    if (!confirm("将从受影响的工位级联重跑「" + label + "」的下游。\n\n"
      + "注意：重跑会消耗你的算力、耗时数分钟；同任务内覆盖，旧版已留快照可回退。\n\n确定继续？")) return;
    msg("提交级联重跑中…");
    MF().regenerate(state.runId, "", [state.current]).then(function (d) {
      msg("已提交：从「" + (d.from || "最早受影响工位") + "」重跑，任务运行中，稍后刷新查看新产物");
    }).catch(function (e) { msg("提交失败：" + (e.message || e), true); });
  }

  function toggleVersions(e) {
    var old = document.getElementById("artVerMenu");
    if (old) { old.remove(); return; }
    if (!state.current) return;
    var btn = document.getElementById("artVerBtn");
    msg("读取版本…");
    MF().artifactVersions(state.runId, state.current).then(function (d) {
      var vs = (d && d.versions) || [];
      var box = document.createElement("div");
      box.id = "artVerMenu";
      box.className = "art-ver";
      var r = btn.getBoundingClientRect();
      box.style.left = r.left + "px";
      box.style.top = (r.bottom + 6) + "px";
      box.innerHTML = vs.length
        ? vs.map(function (v) {
            var t = v.created_at ? new Date(v.created_at * 1000).toLocaleString("zh-CN", { hour12: false }) : "";
            return '<div data-v="' + v.version + '">v' + v.version + ' · ' + esc(t) + ' · ' + esc(v.note || "") + '</div>';
          }).join("")
        : '<div style="color:#8fb;cursor:default">暂无历史版本</div>';
      box.querySelectorAll("[data-v]").forEach(function (el) {
        el.onclick = function () {
          var v = parseInt(el.getAttribute("data-v"), 10);
          MF().restoreArtifact(state.runId, state.current, v).then(function () {
            box.remove(); msg("已恢复到 v" + v); loadArtifacts();
          });
        };
      });
      document.body.appendChild(box);
      msg("");
    });
  }

  /* ---------- 纳入画布历史结果总览库：按类别归档，标注自动化来源 ---------- */
  function idbOpen() {
    return new Promise(function (res, rej) {
      var req = indexedDB.open("manflows_canvas_db", 1);
      req.onupgradeneeded = function () {
        var db = req.result;
        if (!db.objectStoreNames.contains("inbox")) db.createObjectStore("inbox", { keyPath: "id" });
        if (!db.objectStoreNames.contains("canvas")) db.createObjectStore("canvas");
      };
      req.onsuccess = function () { res(req.result); };
      req.onerror = function () { rej(req.error); };
    });
  }
  function idbGet(store, key) {
    return idbOpen().then(function (db) {
      return new Promise(function (res, rej) {
        var tx = db.transaction(store, "readonly");
        var r = tx.objectStore(store).get(key);
        r.onsuccess = function () { res(r.result); };
        r.onerror = function () { rej(r.error); };
        tx.oncomplete = function () { db.close(); };
      });
    });
  }
  function idbPut(store, key, val) {
    return idbOpen().then(function (db) {
      return new Promise(function (res, rej) {
        var tx = db.transaction(store, "readwrite");
        tx.objectStore(store).put(val, key);
        tx.oncomplete = function () { db.close(); res(true); };
        tx.onerror = function () { db.close(); rej(tx.error); };
      });
    });
  }
  function guessCat(name) {
    var s = String(name || "");
    if (/场景|环境|外景|内景|背景|scene|environment/i.test(s)) return "scene";
    if (/道具|物件|武器|装备|prop|object/i.test(s)) return "prop";
    if (/人物|角色|定妆|人设|character|portrait/i.test(s)) return "person";
    return "other";
  }
  function importToCanvas() {
    if (PAGE !== "canvas" || !state.current) return;
    var a = state.items.find(function (x) { return x.kind === state.current; });
    if (!a || !a.is_media || !a.files.length) { msg("该类暂无可导入的媒体产物", true); return; }
    var isVid = a.kind === "video";
    var cid = "";
    try { cid = window.MF_CONSOLE_CID || localStorage.getItem("mf_console_token") || localStorage.getItem("mf_console_cid") || ""; } catch (e) {}
    var base = window.MF.apiBase || "";
    return idbGet("canvas", "__global__").then(function (g) {
      g = g || {};
      var hist = Array.isArray(g.history) ? g.history : [];
      var existing = {};
      hist.forEach(function (h) { if (h && h.autoKey) existing[h.autoKey] = true; });
      var added = 0;
      a.files.forEach(function (f) {
        var autoKey = state.runId + "::" + f;
        if (existing[autoKey]) return;
        var url = base + "/files/" + encodeURIComponent(state.runId) + "/" + f.split("/").map(encodeURIComponent).join("/")
          + (cid ? "?cid=" + encodeURIComponent(cid) : "");
        var cat = isVid ? "other" : guessCat(f);
        hist.push({
          id: "auto_" + Math.random().toString(36).slice(2, 10),
          kind: isVid ? "video" : "image",
          url: url,
          name: f.split("/").pop(),
          category: cat,
          docId: (g.activeDocId || "c1"),
          ts: Date.now() / 1000,
          source: "automation",
          autoKey: autoKey
        });
        added++;
      });
      g.history = hist;
      return idbPut("canvas", "__global__", g).then(function () { return added; });
    }).then(function (added) {
      msg("已纳入画布历史库 " + added + " 条（" + (isVid ? "其它音视频" : "按资产类别") + "归档），关闭面板后可在「历史结果总览库」查看");
      if (window.dispatchEvent) window.dispatchEvent(new CustomEvent("mf-canvas-history-changed"));
    }).catch(function (e) { msg("导入失败：" + (e.message || e), true); });
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  function boot() {
    var t = setInterval(function () {
      if (window.MF && window.MF.fetchArtifacts) { clearInterval(t); injectButton(); }
    }, 400);
    setTimeout(function () { clearInterval(t); }, 12000);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
