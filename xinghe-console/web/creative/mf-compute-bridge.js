/* ============================================================
   漫流三网页 ⇄ 漫流AI自动化总控台：算力配置桥接
   ------------------------------------------------------------
   · 网址 / Key 只在总控台「网页算力」填写，这里负责同步到三页原有配置；
   · 三页的算力档位切换按钮保持原样，本脚本不碰；
   · 身份：三页与总控台共用同一个 client_id（同源 localStorage，不下发 URL）；
   · 老用户本机已有配置且总控台还没存过 → 自动迁移一份过去，不打断使用；
   · 总控台有更新 → 写入本机配置并刷新一次（每标签页每版本只刷一次）。
   ============================================================ */
(function () {
  "use strict";
  if (window.__MF_COMPUTE_BRIDGE__) return;
  window.__MF_COMPUTE_BRIDGE__ = true;

  var q = new URLSearchParams(location.search);
  var BASE = (q.get("mfBase") || "https://manflows.com/control").replace(/\/+$/, "");
  if (BASE.charAt(0) === "/") BASE = location.origin + BASE;

  var PAGE = /canvas(?:\.html)?$/i.test(location.pathname) ? "canvas"
    : /editor(?:\.html)?$/i.test(location.pathname) ? "editor" : "creative";
  var CLS = { creative: ".param-panel", canvas: "#cardCompute", editor: "#computeCard" }[PAGE];
  /* v29.9：创作台不再用 !important 强制隐藏模型名/私有配置框。
     这两块本就由创作台自己的逻辑（applyComputeModePanels / mfApplyPrivateUI）按当前档位显隐；
     bridge 一刀切隐藏会把「本机算力」模式的模型名输入框也藏掉，导致用户没地方填模型名。
     canvas / editor 隐藏规则保持原样，避免影响其独立的框布局。 */
  var HIDE = {
    creative: ["#mfSearchTools", "#apiConfigBlock"],
    canvas: ["#cvPrivateTools", "#cvTools"],
    editor: ["#edPrivateTools", "#edConnBox"]
  }[PAGE];

  var K = {
    cid: "mf_console_cid", token: "mf_console_token", synced: "mf_compute_synced_at",
    pass: "xinghe_compute_pass",
    base: "manflows_local_base", model: "manflows_local_model",
    llama: "manflows_llama_api_key", priv: "manflows_private_compute",
    profiles: "manflows_api_profiles", curProfile: "manflows_current_profile_id",
    doubao: "manflows_doubao_key", bocha: "manflows_bocha_key",
    searchSvc: "manflows_search_service", searchProv: "manflows_search_provider",
    searchOn: "manflows_search_enabled", comfy: "manflows_comfy_base",
    computeHint: "mf_console_compute_hint"
  };
  function ls(k, v) {
    try {
      if (arguments.length === 1) return localStorage.getItem(k) || "";
      if (v === null) localStorage.removeItem(k); else localStorage.setItem(k, v);
    } catch (e) {}
    return "";
  }
  function jread(k) { try { return JSON.parse(ls(k) || "null"); } catch (e) { return null; } }
  function api(path) { return BASE + path; }
  function token() { return ls(K.token) || ls(K.cid); }

  /* ---------- 身份：与总控台共用 client_id ----------
     v1.1 安全：不再从 URL mfCid 读身份（会进历史/分享链接泄露）。
     三页与总控台同源，直接读共享 localStorage 的 xinghe_client_id。 */
  function ensureIdentity() {
    var shared = ls("xinghe_client_id") || "";
    if (shared) { ls(K.cid, shared); }
    var cid = ls(K.cid);
    if (!cid) {
      cid = "u_" + Math.random().toString(36).slice(2) + Date.now().toString(36);
      ls(K.cid, cid);
    }
    return fetch(api("/api/identity"), { headers: { "X-Client-Id": cid }, cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.client_token) { ls(K.token, d.client_token); window.MF_CONSOLE_CID = d.client_token; }
        return d;
      })
      .catch(function () { window.MF_CONSOLE_CID = token(); return {}; });
  }

  function headers(path) {
    var t = token(), h = {};
    if (t) h["X-Client-Id"] = t;
    /* 算力配置请求附本浏览器口令；口令不进 URL，别人拿到链接也读不到 Key */
    if (path && path.indexOf("/api/compute/") === 0) {
      var pass = ls(K.pass);
      if (pass) h["X-Compute-Pass"] = pass;
    }
    return h;
  }
  function getCfg() {
    return fetch(api("/api/compute/share"), { headers: headers("/api/compute/share"), cache: "no-store" })
      .then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); });
  }
  function postCfg(payload) {
    return fetch(api("/api/compute/share"), {
      method: "POST", cache: "no-store",
      headers: Object.assign({ "Content-Type": "application/json" }, headers("/api/compute/share")),
      body: JSON.stringify({ payload: payload })
    });
  }

  /* ---------- 老用户本机配置 → 总控台（只在总控台还没存过时） ---------- */
  function localToPayload() {
    var p = jread(K.priv) || {};
    var profiles = jread(K.profiles) || [];
    var out = {
      local: {
        base: ls(K.base), model: ls(K.model), api_key: ls(K.llama),
        private_base: p.strataBase || "", private_key: p.strataKey || "",
        comfy_base: p.comfyBase || "", max_tokens: ls("manflows_max_tokens"),
        thinking: ls("manflows_thinking_mode"), vision: jread("manflows_local_vision") || {}
      },
      api_profiles: profiles.map(function (x) {
        return { id: x.id, name: x.name, endpoint: x.endpoint,
                 apiKey: x.apiKey || x.key || "", model: x.model,
                 headers: x.headers || "", bodyTemplate: x.bodyTemplate || "" };
      }),
      current_profile_id: ls(K.curProfile),
      search: {
        provider: ls(K.searchProv) || "doubao", doubao_key: ls(K.doubao),
        bocha_key: ls(K.bocha), service: ls(K.searchSvc), enabled: ls(K.searchOn) !== "0"
      }
    };
    var any = out.local.base || out.local.private_base || out.local.comfy_base ||
      out.api_profiles.length || out.search.doubao_key || out.search.bocha_key;
    return any ? out : null;
  }

  /* ---------- 总控台配置 → 三页原有 localStorage ---------- */
  function applyCfg(c) {
    var L = c.local || {}, S = c.search || {}, changed = false;
    /* v29.9：同步即对齐总控台当下值——空值也要写回（清空旧值），
       否则总控台把模型名/Key 改成空后，三网页仍残留上一次的旧值，
       表现为「同步了但没变」。仅对首次从未配置过、且总控台也没给的情况跳过，避免误清空老用户手填。 */
    function put(k, v) {
      v = String(v == null ? "" : v);
      if (ls(k) !== v) { ls(k, v); changed = true; }
    }
    put(K.base, L.base); put(K.model, L.model); put(K.llama, L.api_key);
    /* 总控台托管的本机地址标记：画布静默扫描据此避免覆盖用户统一配置的地址
       （画布「本机服务断了自动切换」的能力只对非托管地址生效）。 */
    if (L.base) ls("mf_console_local_base", L.base); else ls("mf_console_local_base", null);
    put(K.searchSvc, S.service); put(K.searchProv, S.provider);
    if (S.enabled === false) { if (ls(K.searchOn) !== "0") { ls(K.searchOn, "0"); changed = true; } }
    put(K.doubao, S.doubao_key); put(K.bocha, S.bocha_key);
    put(K.comfy, L.comfy_base);

    var oldPriv = jread(K.priv) || {};
    var priv = {
      mode: L.private_base ? "private" : (oldPriv.mode || "local"),
      strataBase: L.private_base || oldPriv.strataBase || "",
      strataKey: L.private_key || oldPriv.strataKey || "",
      comfyBase: L.comfy_base || oldPriv.comfyBase || "",
      comfyToken: oldPriv.comfyToken || ""
    };
    if (JSON.stringify(oldPriv) !== JSON.stringify(priv)) { ls(K.priv, JSON.stringify(priv)); changed = true; }

    var incoming = (c.api_profiles || []).map(function (p) {
      return { id: p.id || ("p" + Math.random().toString(36).slice(2)),
               name: p.name || "", endpoint: p.endpoint || "",
               key: p.apiKey || p.key || "", model: p.model || "",
               headers: p.headers || "", bodyTemplate: p.bodyTemplate || "" };
    });
    if (incoming.length && JSON.stringify(jread(K.profiles)) !== JSON.stringify(incoming)) {
      ls(K.profiles, JSON.stringify(incoming)); changed = true;
    }
    if (c.current_profile_id && ls(K.curProfile) !== c.current_profile_id) {
      ls(K.curProfile, c.current_profile_id); changed = true;
    }
    /* 算力中心选中的默认档位：写进本地标记，三网页据此把自己切到对应档位。
       ★ v29.22：旧后端不认顶层 compute_hint，真正存下来的是 local.compute_mode（镜像字段），
       优先读它；并同步写同源 localStorage，供半自动弹窗 inferCompute / 立即同步读取。 */
    /* ★ v29.24.s1：档位写回统一走 SSOT，bridge 不再自立一套本地标记 */
    var hintOld = ls(K.computeHint);
    var hint = window.MFComputeMode ? MFComputeMode.fromConfig(c) : String((c.local && c.local.compute_mode) || c.compute_hint || "");
    if (hint && hintOld !== hint) { changed = true; }
    window.__MF_COMFY_BASE__ = L.comfy_base || "";
    return changed;
  }

  /* ---------- 面板：保留档位按钮，配置入口统一指到总控台 ---------- */
  function dashboardUrl() {
    /* v1.1 安全：身份走同源 localStorage，不再塞进 URL，避免链接泄露被冒用。
       v28：算力配置整合页已部署在 www.manflows.com（与三网页同源）。创作网页从这里打开总控台，
       走同源 /dashboard 即可到达新版「算力中心」；API 仍走 BASE（后端 /control）。
       仅当页面不在 www 域名（如后端副本域）时才回退到 BASE + /control/dashboard。 */
    var here = (location.origin || "").replace(/\/+$/, "");
    if (/^https?:\/\/www\.manflows\.(com|cn)$/i.test(here)) return here + "/dashboard?mfTab=webcfg";
    return BASE + "/dashboard?mfTab=webcfg";
  }
  function injectUI() {
    var host = document.querySelector(CLS);
    if (!host || document.getElementById("mfComputeUnified")) return;
    var box = document.createElement("div");
    box.id = "mfComputeUnified";
    box.style.cssText = "margin:8px 0;padding:8px 10px;border:1px solid #2f6f8f;border-radius:8px;" +
      "background:rgba(24,70,92,.28);font-size:11px;line-height:1.6;color:#c9e8f4";
    box.innerHTML = '<div style="font-weight:600;margin-bottom:5px">🔧 网址与密钥已统一到「漫流AI自动化总控台」</div>'
      + '<div>这里保留档位切换；要新增 / 修改地址与 Key，请到总控台「网页算力」一次填好，三页自动同步。</div>'
      + '<div style="display:flex;gap:6px;margin-top:6px;flex-wrap:wrap">'
      + '<a id="mfGoConsoleCfg" href="' + dashboardUrl() + '" target="_blank" rel="noopener noreferrer" '
      + 'style="display:inline-block;padding:4px 10px;border-radius:5px;background:#1d6fa5;color:#fff;text-decoration:none">去总控台配置 ↗</a>'
      + '<button type="button" id="mfSyncConsole" style="padding:4px 10px;border-radius:5px;background:transparent;color:#8fd8ff;border:1px solid #3b7c9e;cursor:pointer">立即同步</button>'
      + '</div>';
    var first = host.firstChild;
    if (first) host.insertBefore(box, first); else host.appendChild(box);
    var sync = document.getElementById("mfSyncConsole");
    if (sync) sync.onclick = function () { sync.textContent = "同步中…"; syncCfg(true).then(function () { sync.textContent = "立即同步"; }); };
    var link = document.getElementById("mfGoConsoleCfg");
    if (link) link.href = dashboardUrl();

    if (HIDE && HIDE.length) {
      var css = document.createElement("style");
      css.textContent = HIDE.join(",") + "{display:none!important}";
      document.head.appendChild(css);
    }
  }

  /* 总控台是否已配好至少一套可用算力（地址类必填项有值，或已有 API 配置） */
  function consoleHasCompute(c) {
    if (!c) return false;
    var L = c.local || {}, P = (c.api_profiles || []);
    return !!(L.base || L.private_base || P.length || (c.search && c.search.service));
  }
  /* 本网页是否已由用户手动配过算力（老用户：尊重其手动配置，不被同步覆盖、不跳转） */
  function pageHasLocalCompute() {
    var p = jread(K.priv) || {}, profiles = jread(K.profiles) || [];
    return !!(ls(K.base) || p.strataBase || profiles.length);
  }
  function goConfigure() {
    var url = dashboardUrl();
    try { window.open(url, "_blank", "noopener,noreferrer"); }
    catch (e) { location.href = url; }
    try { showSyncTip("总控台还没配算力：已为你打开总控台，请在「算力中心」填好地址并选好档位后保存，再回来点「立即同步」。"); } catch (e) {}
  }

  function syncCfg(force) {
    return getCfg().then(function (c) {
      /* 总控台没有已保存配置：先看网页有没有老用户手动配置
         - 网页已手动配好 → 迁移一份到总控台，不动页面（老用户零影响）
         - 两边都没有 → 仅当用户主动点「立即同步」时才跳转总控台引导填写 */
      if (!c || !c.updated_at) {
        var migrated = localToPayload();
        if (migrated) return postCfg(migrated).then(function () { injectUI(); });
        injectUI();
        if (force && !q.get("mfStage") && !pageHasLocalCompute()) goConfigure();
        return;
      }
      /* 总控台有配置：按用户当下选中的档位/地址/Key/模型名同步过来 */
      var appliedKey = "mf_compute_applied";
      var last = sessionStorage.getItem(appliedKey) || "";
      var changed = applyCfg(c);
      injectUI();
      /* 通知本页：总控台配置已落到 localStorage，让页面把内存变量与输入框刷新到最新值，
         不必等整页刷新（自动化弹窗不能刷新）。三个创作网页都监听这个事件。 */
      try { window.dispatchEvent(new CustomEvent("mfComputeSynced", { detail: { force: !!force, changed: changed } })); } catch (e) {}
      var versionChanged = changed && last !== String(c.updated_at);
      if (versionChanged) {
        try { sessionStorage.setItem(appliedKey, String(c.updated_at)); } catch (e) {}
      }
      /* ★ 自动化弹窗（URL 带 mfStage）绝不整页刷新、绝不跳转：总控台对每阶段只下发一次 start，
         reload 会清掉 mf-stage 的确认闸门 DOM，且不会再重发 start → 弹窗开着但闸门消失、
         剧本助手不加载、Strata 不跑。自动化页的算力档位/中转地址由 URL 参数下发
         （mfCompute / mfRelay），applyCfg 写入 localStorage + mfComputeSynced 事件已即时生效。 */
      if (q.get("mfStage")) return;
      /* 总控台明确没配好算力（只有搜索地址之类）：主动同步且网页也没手动配 → 引导去总控台 */
      if (force && !consoleHasCompute(c) && !pageHasLocalCompute()) { goConfigure(); return; }
      /* 手动网页：自动同步按版本变化刷新一次；用户主动点「立即同步」(force) 时无条件刷新，
         确保地址 / Key / 模型名输入框立即显示总控台当下选的值。 */
      if (versionChanged || force) setTimeout(function () { location.reload(); }, 260);
    }).catch(function (e) { injectUI(); console.warn("算力配置同步失败：", e); });
  }

  /* 顶部轻提示（不打断创作，几秒后淡出） */
  function showSyncTip(msg) {
    var tip = document.getElementById("mfSyncTip");
    if (!tip) {
      tip = document.createElement("div");
      tip.id = "mfSyncTip";
      tip.style.cssText = "position:fixed;left:50%;top:18px;transform:translateX(-50%);z-index:99999;" +
        "max-width:min(560px,90vw);padding:10px 16px;border-radius:8px;background:var(--card,#1d2b3a);" +
        "color:var(--foreground,#e6f1fb);border:1px solid var(--border,#3b7c9e);font-size:12px;line-height:1.6;" +
        "box-shadow:0 6px 20px rgba(0,0,0,.25)";
      document.body.appendChild(tip);
    }
    tip.textContent = msg;
    tip.style.display = "block";
    clearTimeout(tip._t);
    tip._t = setTimeout(function () { tip.style.display = "none"; }, 7000);
  }

  /* ---------- 总控台 ⇄ 剪辑台：拉取已完成任务的视频（按集/场/镜排序） ---------- */
  function fetchVideos(runId) {
    if (!runId) return Promise.resolve({ count: 0, clips: [] });
    var cid = token();
    return fetch(api("/runs/" + encodeURIComponent(runId) + "/videos"), {
      headers: { "X-Client-Id": cid }, cache: "no-store"
    }).then(function (r) { return r.json(); });
  }
  function fetchRecentRuns(limit) {
    var cid = token();
    return fetch(api("/runs?limit=" + (limit || 20)), {
      headers: { "X-Client-Id": cid }, cache: "no-store"
    }).then(function (r) { return r.json(); });
  }

  /* ---------- 产物总线：三网页统一读写后端产物 ---------- */
  function jfetch(path, opts) {
    var cid = token();
    var o = Object.assign({ headers: Object.assign({ "X-Client-Id": cid }, (opts && opts.headers) || {}),
                            cache: "no-store" }, opts || {});
    if (o.body && typeof o.body !== "string") {
      o.headers["Content-Type"] = "application/json";
      o.body = JSON.stringify(o.body);
    }
    return fetch(api(path), o).then(function (r) {
      return r.json().then(function (d) {
        if (!r.ok) { var e = new Error((d && d.detail) || ("HTTP " + r.status)); e.status = r.status; throw e; }
        return d;
      });
    });
  }
  function fetchArtifacts(runId) {
    return runId ? jfetch("/runs/" + encodeURIComponent(runId) + "/artifacts") : Promise.resolve({ artifacts: [] });
  }
  function fetchArtifact(runId, kind) {
    return jfetch("/runs/" + encodeURIComponent(runId) + "/artifacts/" + encodeURIComponent(kind));
  }
  function saveArtifact(runId, kind, content, note) {
    return jfetch("/runs/" + encodeURIComponent(runId) + "/artifacts/" + encodeURIComponent(kind),
      { method: "PATCH", body: { kind: kind, content: content, note: note || "" } });
  }
  function artifactVersions(runId, kind) {
    return jfetch("/runs/" + encodeURIComponent(runId) + "/artifacts/" + encodeURIComponent(kind) + "/versions");
  }
  function restoreArtifact(runId, kind, version) {
    return jfetch("/runs/" + encodeURIComponent(runId) + "/artifacts/" + encodeURIComponent(kind) + "/restore",
      { method: "POST", body: { version: version } });
  }
  function regenerate(runId, fromStation, kinds) {
    return jfetch("/runs/" + encodeURIComponent(runId) + "/regenerate",
      { method: "POST", body: { from_station: fromStation || "", kinds: kinds || null } });
  }
  function getProject(runId) {
    return jfetch("/runs/" + encodeURIComponent(runId) + "/project");
  }
  function saveProject(runId, name, structure) {
    return jfetch("/runs/" + encodeURIComponent(runId) + "/project",
      { method: "POST", body: { name: name || "", structure: structure || {} } });
  }
  window.MF = window.MF || {};
  window.MF.fetchVideos = fetchVideos;
  window.MF.fetchRecentRuns = fetchRecentRuns;
  window.MF.fetchArtifacts = fetchArtifacts;
  window.MF.fetchArtifact = fetchArtifact;
  window.MF.saveArtifact = saveArtifact;
  window.MF.artifactVersions = artifactVersions;
  window.MF.restoreArtifact = restoreArtifact;
  window.MF.regenerate = regenerate;
  window.MF.getProject = getProject;
  window.MF.saveProject = saveProject;
  window.MF.apiBase = BASE;

  function boot() {
    if (document.body) injectUI();
    else document.addEventListener("DOMContentLoaded", injectUI);
    ensureIdentity().then(function () { return syncCfg(false); });
  }
  boot();
})();
