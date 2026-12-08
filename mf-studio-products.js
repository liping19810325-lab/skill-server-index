/* ============================================================
   漫流编导创作台 ⇄ 总控台：第一阶段三 Skill 产物自动入库
   ------------------------------------------------------------
   总控台用三个真实 Skill（剧本创作助手V5 / 美术画风助手V5 / 导演分镜助手V5）
   像人工一样各建一个项目，产出与手动同款的三条产物。本脚本常驻轮询总控台，
   发现新产物就按创作台历史产物的 record 结构写入本机 IndexedDB + localStorage，
   于是「更多历史产物」里会按建项目时间出现这三条，可预览/载入/下载，与手动产物一致。

   · 依赖 window.MF.apiBase / mf_console_token（mf-compute-bridge.js 提供）
   · 复用页面全局 readHistoryRecords / commitHistoryRecords / renderHistoryBar
   · 靠 projectId 去重，签收后写 localStorage，不重复入库
   ============================================================ */
(function () {
  "use strict";
  if (window.__MF_STUDIO_PRODUCTS__) return;
  window.__MF_STUDIO_PRODUCTS__ = true;

  var PAGE = /canvas(?:\.html)?$/i.test(location.pathname) ? "canvas"
    : /editor(?:\.html)?$/i.test(location.pathname) ? "editor" : "creative";
  if (PAGE !== "creative") return;  // 只在编导创作台入库

  var SIGNED_KEY = "mf_studio_products_signed";
  var POLL_MS = 8000;

  function apiBase() {
    return (window.MF && window.MF.apiBase) || "https://manflows.com/control";
  }
  function cid() {
    try {
      return window.MF_CONSOLE_CID || localStorage.getItem("mf_console_token")
        || localStorage.getItem("mf_console_cid") || "";
    } catch (e) { return ""; }
  }
  function headers() {
    var c = cid();
    return c ? { "X-Client-Id": c } : {};
  }
  function lsGet(k) { try { return localStorage.getItem(k) || ""; } catch (e) { return ""; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
  function signedIds() {
    try { return JSON.parse(lsGet(SIGNED_KEY) || "[]"); } catch (e) { return []; }
  }
  function markSigned(ids) { lsSet(SIGNED_KEY, JSON.stringify(ids)); }

  function toast(text, tone) {
    try {
      var old = document.getElementById("mfStudioProdToast");
      if (old) old.remove();
      var d = document.createElement("div");
      d.id = "mfStudioProdToast";
      d.textContent = text;
      d.style.cssText = "position:fixed;right:16px;bottom:16px;z-index:99998;" +
        "background:" + (tone === "err" ? "#7a1f2b" : "#12405a") + ";color:#fff;" +
        "padding:9px 14px;border-radius:8px;font-size:12px;box-shadow:0 6px 20px rgba(0,0,0,.4);" +
        "max-width:52vw;line-height:1.5;font-family:-apple-system,'PingFang SC',system-ui,sans-serif";
      document.body.appendChild(d);
      setTimeout(function () { if (d.parentNode) d.remove(); }, 6500);
    } catch (e) {}
  }

  /* 把新记录按 time 降序插入历史；已签收的 projectId 跳过 */
  function mergeIntoHistory(newRecords) {
    var signed = signedIds();
    var fresh = newRecords.filter(function (r) {
      return r && r.projectId && signed.indexOf(r.projectId) < 0;
    });
    if (!fresh.length) return 0;
    if (typeof readHistoryRecords !== "function" || typeof commitHistoryRecords !== "function") {
      return -1;  // 页面还没初始化好历史模块
    }
    var all = readHistoryRecords() || [];
    // 再按 projectId 去一次重（防止历史里已有）
    var have = {};
    all.forEach(function (r) { if (r && r.projectId) have[r.projectId] = true; });
    fresh = fresh.filter(function (r) {
      if (have[r.projectId]) return false;
      have[r.projectId] = true;
      return true;
    });
    if (!fresh.length) return 0;
    all = all.concat(fresh);
    all.sort(function (a, b) {
      var ta = String(a && a.time || ""), tb = String(b && b.time || "");
      return ta < tb ? 1 : ta > tb ? -1 : 0;
    });
    if (all.length > 30) all = all.slice(0, 30);
    if (!commitHistoryRecords(all)) return -1;
    fresh.forEach(function (r) { signed.push(r.projectId); });
    markSigned(signed);
    try { if (typeof renderHistoryBar === "function") renderHistoryBar(); } catch (e) {}
    return fresh.length;
  }

  function poll() {
    var url = apiBase() + "/studio/skills/products/all";
    fetch(url, { cache: "no-store", headers: headers() })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || !d.ready || !Array.isArray(d.batches)) return;
        d.batches.forEach(function (b) {
          var n = mergeIntoHistory(b.records || []);
          if (n > 0) {
            toast("已从总控台收入 " + n + " 条自动化产物到「更多历史产物」");
          }
        });
      })
      .catch(function () {});
  }

  function boot() {
    setTimeout(poll, 3000);
    setInterval(poll, POLL_MS);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
