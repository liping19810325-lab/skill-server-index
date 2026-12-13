/* ============================================================
   漫流 · 总控台算力档位唯一事实来源 (SSOT)   v29.24.s1
   ------------------------------------------------------------
   权威值：同源 localStorage 的 mf_console_compute_hint，取值只有
           'local' | 'api'。四网页同在 www.manflows.com，天然共享。
   持久投影：后端 compute_share 的 local.compute_mode / compute_hint
           由总控台在切档时同步落库，用于跨刷新/跨设备初始化。

   ★ 边界（不要越界）：三个创作台各自的手动档位是有意的独立设计
     （computeMode_index / computeMode_canvas / computeMode_editor，
      canvas.html:808、editor.html:2270 的注释已写明），本模块**不接管**它们。
     只有在「总控台下发默认档」「用户点立即同步」「自动化弹窗初始化」
     这些场景才由本模块派生覆盖，避免把三台独立档位合并成一套。

   所有旧字段（webCfg.compute_hint、srcSel、wcSelSource、
   config.compute_source、local.compute_mode）一律视为只读派生或持久投影，
   不得再作为独立事实来源反向覆盖本模块。
   ============================================================ */
(function () {
  "use strict";
  var KEY = "mf_console_compute_hint";
  var TS_KEY = "mf_console_compute_hint_ts";
  var EVT = "mfComputeModeChanged";

  function ls(k) { try { return localStorage.getItem(k) || ""; } catch (e) { return ""; } }

  /* 归一化：与四端旧的口径一致，api/third_party→api，其余一律 local。
     manflow 是占位不可运行档，绝不选它做默认算力。 */
  function normalize(v) {
    var k = String(v || "").trim().toLowerCase();
    if (k === "api" || k === "third_party" || k === "third-party" || k === "thirdparty") return "api";
    return "local";
  }

  function get() { return normalize(ls(KEY)); }  /* 键缺失时缺省 local */

  /* 用户主动切档：唯一允许写入口。写权威值 + 时间戳 + 通知同页/同源 UI。 */
  function set(mode) {
    var m = normalize(mode);
    try {
      localStorage.setItem(KEY, m);
      localStorage.setItem(TS_KEY, String(Date.now()));
    } catch (e) {}
    try { window.dispatchEvent(new CustomEvent(EVT, { detail: { mode: m, source: "user" } })); } catch (e) {}
    return m;
  }

  /* 后端配置 → 权威值：仅在本地从未设置过时初始化。
     异步回包绝不覆盖用户刚选的档位（这正是历史上"几秒后自己变回API"的成因）。 */
  function fromConfig(cfg) {
    var raw = "";
    try {
      raw = (cfg && cfg.local && cfg.local.compute_mode)
         || (cfg && cfg.compute_hint)
         || (cfg && cfg.app && cfg.app.compute_source) || "";
    } catch (e) {}
    if (!raw) return get();
    var m = normalize(raw);
    if (!ls(KEY)) {
      try { localStorage.setItem(KEY, m); } catch (e) {}
      try { window.dispatchEvent(new CustomEvent(EVT, { detail: { mode: m, source: "config" } })); } catch (e) {}
    }
    return get();
  }

  function onChange(fn) {
    window.addEventListener(EVT, function (e) { try { fn((e.detail || {}).mode, (e.detail || {}).source); } catch (_) {} });
  }

  window.MFComputeMode = {
    KEY: KEY, EVT: EVT,
    normalize: normalize, get: get, set: set, fromConfig: fromConfig, onChange: onChange
  };
})();
