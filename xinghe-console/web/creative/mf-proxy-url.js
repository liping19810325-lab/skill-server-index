/* ============================================================
   漫流 · 算力地址分流公共模块（v29.26.s4 模块化试点）
   ------------------------------------------------------------
   此前 index/canvas/editor 各有一份 xxIsProxyHost + xxProxyUrl 复制粘贴，
   口径靠人工同步；本模块把「是否走同源代理」收敛成唯一实现，三个网页
   保留原函数名的薄别名（调用点零改动），归档副本保持原样不再对称维护。

   与 functions/api/llm-proxy.js 的 isAllowedHost 同口径：
     isProxyHost(h)=true  ⟺  Function 侧允许转发该公网域名
   本机/局域网/IP字面量/localhost/内网域名一律直连（手动网页、本机算力、
   ComfyUI、渲染导出零影响）；任意公网域名走 /api/llm-proxy 绕开 CORS。
   ============================================================ */
(function () {
  "use strict";
  var REBIND_SUFFIX_RE = /(^|\.)(nip\.io|sslip\.io|nip\.name|xip\.io|xip\.name|localtest\.me|lvh\.me|vcap\.me|fuf\.me|metadata\.goog)$/;

  function isProxyHost(h) {
    h = String(h || "").toLowerCase().replace(/^\[|\]$/g, "").replace(/\.$/, "");
    if (!h) return false;
    /* IP 字面量（IPv4 / IPv6）、纯数字主机一律直连 */
    if (/^\d+\.\d+\.\d+\.\d+$/.test(h) || h.includes(":") || /^\d+$/.test(h)) return false;
    if (h === "localhost" || h.endsWith(".localhost") || h.endsWith(".local") || h.endsWith(".internal")) return false;
    /* DNS 重绑定 / 通配 DNS 后缀、云元数据域名 */
    if (REBIND_SUFFIX_RE.test(h)) return false;
    /* 主机名里带 IP 编码段（192-168-1-1.xxx） */
    if (/\b\d{1,3}-\d{1,3}-\d{1,3}-\d{1,3}\b/.test(h)) return false;
    return true;   /* 其余公网域名走代理 */
  }

  function proxyUrl(u) {
    var s = String(u || "");
    if (/^(data:|blob:|javascript:|\/)/i.test(s)) return s;   /* 相对路径 / data / blob 不动 */
    try {
      var h = new URL(s, location.href).hostname;
      if (isProxyHost(h)) return "/api/llm-proxy?target=" + encodeURIComponent(s);
    } catch (e) { /* 非法 / 相对 URL 无法取主机名：按原样直连，不改写用户地址 */ }
    return s;
  }

  window.MFProxyUrl = { isProxyHost: isProxyHost, proxyUrl: proxyUrl };
})();
