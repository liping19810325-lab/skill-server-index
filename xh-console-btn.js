/* 漫流四工作台通用：回到「漫流AI自动化总控台」的入口按钮
 * 1) 顶栏 brand 旁注入显著按钮（与页面现有 nav-btn 同风格）
 * 2) 左下角保留悬浮按钮兜底（页面无 topbar 时仍可见）
 * 默认打开 /control/dashboard；若 URL 带 mfApi/mfBase 则用其作为总控台根地址，
 * 保证从总控台跳转过来的浏览器能回到同一个后端实例。 */
(function () {
  if (window.__XH_CONSOLE_BTN__) return;
  window.__XH_CONSOLE_BTN__ = true;

  function consoleBase() {
    var q = new URLSearchParams(location.search);
    var mf = q.get("mfBase") || "";
    if (mf) return mf.replace(/\/+$/, "");
    var api = q.get("mfApi") || "";
    if (api) return api.replace(/\/+$/, "") + "/control";
    /* 三页独立部署在 www.manflows.com，总控台在 manflows.com/control */
    return location.hostname === "manflows.com" ? location.origin + "/control" : "https://manflows.com/control";
  }
  function dashboardUrl() {
    var t = "";
    try { t = localStorage.getItem("mf_console_token") || localStorage.getItem("mf_console_cid") || ""; } catch (e) {}
    return consoleBase() + "/dashboard" + (t ? "?mfCid=" + encodeURIComponent(t) : "");
  }

  function injectTopbar() {
    if (document.getElementById("xhConsoleTopBtn")) return;
    /* 三页顶部结构不同：editor/canvas 用 .topbar .brand，创作台用 .header-bar */
    var brand = document.querySelector(".topbar .brand")
      || document.querySelector(".header-bar")
      || document.querySelector(".topbar");
    if (!brand) return;
    var a = document.createElement("a");
    a.id = "xhConsoleTopBtn";
    a.className = "nav-btn";
    a.href = dashboardUrl();
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.title = "打开漫流AI自动化总控台（新标签页）：下单、看工位进度、调度与算力配置";
    a.style.cssText = "display:inline-flex;align-items:center;gap:5px;margin-left:8px;" +
      "padding:6px 11px;border-radius:7px;text-decoration:none;" +
      "background:rgba(40,230,205,.13);border:1px solid rgba(40,230,205,.4);" +
      "color:#9ff3e6;font:600 12px/1 system-ui,-apple-system,sans-serif;white-space:nowrap;";
    a.innerHTML = '<span style="font-size:13px;line-height:1">▦</span> 总控台';
    if (brand.nextSibling) brand.parentNode.insertBefore(a, brand.nextSibling);
    else brand.appendChild(a);
  }

  function ensure() {
    injectTopbar();
    if (document.getElementById("xhConsoleBtn")) return;
    var css = document.createElement("style");
    css.textContent =
      "#xhConsoleBtn{position:fixed;left:14px;bottom:14px;z-index:99999;" +
      "display:flex;align-items:center;gap:6px;padding:9px 13px;border-radius:22px;" +
      "background:#1e3a5f;color:#fff;border:1px solid rgba(255,255,255,.22);" +
      "font:500 12px/1 system-ui,-apple-system,sans-serif;cursor:pointer;" +
      "text-decoration:none;box-shadow:0 3px 12px rgba(0,0,0,.28);opacity:.92;" +
      "transition:opacity .15s,transform .15s;}\n" +
      "#xhConsoleBtn:hover{opacity:1;transform:translateY(-1px);}\n" +
      "#xhConsoleBtn .xh-dot{width:8px;height:8px;border-radius:50%;background:#3ee8a0;" +
      "box-shadow:0 0 0 3px rgba(62,232,160,.18);}";
    document.head.appendChild(css);

    var a = document.createElement("a");
    a.id = "xhConsoleBtn";
    a.href = dashboardUrl();
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.title = "打开漫流AI自动化总控台（新标签页）";
    a.innerHTML = '<span class="xh-dot"></span>总控台';
    document.body.appendChild(a);
  }

  if (document.body) ensure();
  else document.addEventListener("DOMContentLoaded", ensure);
})();
