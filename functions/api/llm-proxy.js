/**
 * Cloudflare Pages Function —— 通用大模型 API 服务端转发代理
 *
 * 路由：/api/llm-proxy?target=<用户填写的官方接口地址>
 *
 * 作用：浏览器不再直连第三方 API（会被 CORS 拦截），而是请求同源的本 Function，
 *       由 Cloudflare 边缘节点转发到用户填写的官方地址，再把响应原样带回。
 *       服务器到服务器之间没有浏览器 CORS 限制。
 *
 * 特性：
 *   - SSRF 黑名单：拒绝 IP 字面量 / localhost / 内网域名 / 云元数据地址，其余公网域名一律放行。
 *     与前端三处 helper（mfIsProxyHost / cvIsProxyHost / edIsProxyHost）同口径，
 *     任何用户新增或更换公网算力来源（云商、自建域名、CF 隧道、ngrok）都自动生效。
 *   - 准入校验：只接受本站同源 / 本地预览等可信来源发起的请求，且只允许 GET/POST/HEAD/OPTIONS；
 *     无任何来源信息的裸请求一律 403，阻止第三方站点或脚本把本函数当公共跳板滥用。
 *   - Authorization 等鉴权头原样透传，代理不存储任何 Key。
 *   - 不跟随上游 3xx 跳转，避免绕过 SSRF 校验（redirect: manual）。
 *   - SSE 流式响应逐块透传、不缓冲（response.body 直接交给 new Response）。
 *
 * 前端用法（三个页面已改好，无需再动）：
 *   fetch('/api/llm-proxy?target=' + encodeURIComponent(userApiUrl), {...})
 *   userApiUrl 仍是用户填的地址，Key 也照旧由用户填。
 */

const MAX_BODY_BYTES = 20 * 1024 * 1024; // 20MB，与 Node 版保持一致

// SSRF 黑名单：只拒绝"非公网域名"，其余域名放行。
// 与前端 mfIsProxyHost/cvIsProxyHost/edIsProxyHost 口径完全一致。
/* v29.23.s2：通配 DNS / DNS 重绑定服务后缀。
   这些域名本身不是 IP 字面量，但 DNS 会解析到环回或内网地址
   （127.0.0.1.nip.io → 127.0.0.1，192-168-1-1.sslip.io → 192.168.1.1），
   旧黑名单按"字面量"判断会放行。Workers 运行时无法在 fetch 前做 DNS 解析，
   因此用后缀黑名单 + IP 编码段识别，把这一类统一挡在转发之前。 */
const REBIND_SUFFIX_RE = /(^|\.)(nip\.io|sslip\.io|nip\.name|xip\.io|xip\.name|localtest\.me|lvh\.me|vcap\.me|fuf\.me|metadata\.goog)$/;
function isAllowedHost(hostname) {
  const h = String(hostname || '').toLowerCase().replace(/^\[|\]$/g, '').replace(/\.$/, '');
  if (!h) return false;
  // IP 字面量（IPv4 / IPv6）一律拒绝：公网 IP 也拒绝，防止打内网/元数据地址。
  // 注意 new URL() 会把十进制/八进制/十六进制写法规范化成点分 IPv4，因此这里同时覆盖 2130706433 / 0x7f000001。
  if (/^\d+\.\d+\.\d+\.\d+$/.test(h) || h.includes(':') || /^\d+$/.test(h)) return false;
  // 本机名与常见内网域名后缀一律拒绝
  if (h === 'localhost' || h.endsWith('.localhost') || h.endsWith('.local') || h.endsWith('.internal')) return false;
  // v29.23.s2：通配 DNS 服务、云元数据域名
  if (REBIND_SUFFIX_RE.test(h)) return false;
  // v29.23.s2：主机名里带 IP 编码段（192-168-1-1.xxx / 10_0_0_1.xxx 的连字符写法）
  if (/\b\d{1,3}-\d{1,3}-\d{1,3}-\d{1,3}\b/.test(h)) return false;
  // 其余公网域名放行
  return true;
}

function allowedOrigin(origin) {
  if (!origin) return null;
  try {
    const h = new URL(origin).hostname.toLowerCase();
    if (h === 'localhost' || h === '127.0.0.1' ||
        h === 'manflows.com' || h.endsWith('.manflows.com') ||
        h === 'manflows.cn' || h.endsWith('.manflows.cn')) {
      return origin;
    }
    /* v29.23.s1：收紧通配 *.pages.dev —— 只认本项目预览域，避免任意第三方
       Pages 站点(任何人都能免费创建)拿到跨域许可后把本函数当公共跳板。 */
    if (h.endsWith('.pages.dev') && /manflow|xinghe|skill-server/.test(h)) return origin;
  } catch (e) {}
  return null;
}

/* v29.23.s1：准入判断。原实现只把 allowedOrigin() 用于「设置 CORS 响应头」，
   没有任何准入校验，导致不带 Origin 的裸 curl 也能把本函数当开放代理使用。
   规则（按可信度从高到低）：
     1) Origin 在允许列表（含本地预览跨域）→ 放行；
     2) Sec-Fetch-Site = same-origin / same-site / none（浏览器同源请求）→ 放行；
     3) 无 Sec-Fetch-Site 的较老浏览器，用 Referer 的 origin 兜底；
     4) 什么来源信息都没有（脚本、curl、服务端直连）→ 拒绝。
   这三档覆盖了真机浏览器同源 fetch、本地预览跨域 fetch 和正常预检。 */
function isAllowedRequest(request) {
  const hdr = request.headers;
  const origin = hdr.get('Origin');
  if (origin && allowedOrigin(origin)) return true;
  const site = String(hdr.get('Sec-Fetch-Site') || '').toLowerCase();
  if (site === 'same-origin' || site === 'same-site' || site === 'none') return true;
  const referer = hdr.get('Referer');
  if (referer) {
    try { return allowedOrigin(new URL(referer).origin) !== null; } catch (e) {}
  }
  return false;
}

function withCors(headers, request) {
  const h = new Headers(headers);
  const allow = allowedOrigin(request.headers.get('Origin'));
  if (allow) {
    h.set('Access-Control-Allow-Origin', allow);
    h.set('Vary', 'Origin');
    h.set('Access-Control-Allow-Headers', 'Authorization, Content-Type, X-API-Key, Anthropic-Version, OpenAI-Organization');
    h.set('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  }
  return h;
}

function json(status, obj, request) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: withCors({ 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' }, request),
  });
}

export async function onRequest(context) {
  const { request } = context;

  /* v29.23.s1：先做准入 + 方法收敛，再谈转发。
     只放行浏览器正常会用的方法；DELETE/PUT/PATCH 一律不转发，避免被当成任意请求跳板。 */
  const ALLOWED_METHODS = new Set(['GET', 'POST', 'HEAD', 'OPTIONS']);
  if (!ALLOWED_METHODS.has(request.method)) {
    return json(405, { error: 'method_not_allowed', detail: '仅支持 GET/POST/HEAD/OPTIONS' }, request);
  }
  if (!isAllowedRequest(request)) {
    return json(403, { error: 'origin_not_allowed', detail: '缺少可信的请求来源（仅允许本站与本地预览发起）' }, request);
  }

  // 预检：同源不会触发，本地预览跨域时会用到
  if (request.method === 'OPTIONS') {
    return new Response(null, { status: 204, headers: withCors({}, request) });
  }

  // 1) 解析并校验 target
  const url = new URL(request.url);
  const raw = url.searchParams.get('target');
  if (!raw) return json(400, { error: 'missing_target', detail: '缺少 target 参数' }, request);

  let target;
  try {
    target = new URL(raw);
  } catch (e) {
    return json(400, { error: 'invalid_target', detail: 'target 不是合法 URL' }, request);
  }
  if (target.protocol !== 'https:' && target.protocol !== 'http:') {
    return json(400, { error: 'unsupported_protocol', detail: '仅支持 http/https' }, request);
  }
  if (!isAllowedHost(target.hostname)) {
    return json(403, { error: 'host_not_allowed', detail: '目标地址不允许代理（IP 字面量 / 本机或内网域名 / DNS 重绑定域名）：' + target.hostname }, request);
  }

  // 2) 请求体大小上限（读取前先看 Content-Length，超限早拒绝）
  const cl = parseInt(request.headers.get('Content-Length') || '0', 10);
  if (cl > MAX_BODY_BYTES) {
    return json(413, { error: 'payload_too_large', detail: '请求体超过 20MB' }, request);
  }

  // 3) 构造转发请求头：去掉 hop-by-hop / 浏览器私有 / Cloudflare 注入的头，其余原样透传
  const DROP_REQ = new Set([
    'host', 'content-length', 'connection', 'transfer-encoding', 'upgrade',
    'origin', 'referer', 'sec-fetch-mode', 'sec-fetch-site', 'sec-fetch-dest',
    'cf-connecting-ip', 'cf-ipcountry', 'cf-ray', 'cf-visitor', 'x-forwarded-for', 'x-forwarded-proto',
  ]);
  const fwdHeaders = new Headers();
  for (const [k, v] of request.headers.entries()) {
    if (!DROP_REQ.has(k.toLowerCase())) fwdHeaders.set(k, v);
  }

  const hasBody = request.method !== 'GET' && request.method !== 'HEAD';
  const init = {
    method: request.method,
    headers: fwdHeaders,
    redirect: 'manual',
  };
  if (hasBody) {
    // 读成二进制再转发：兼容各类运行时；请求体通常只是小 JSON / multipart，
    // 流式发生在"响应"侧（SSE），读请求体不影响逐字输出。
    const buf = await request.arrayBuffer();
    if (buf.byteLength > MAX_BODY_BYTES) {
      return json(413, { error: 'payload_too_large', detail: '请求体超过 20MB' }, request);
    }
    init.body = buf;
  }

  // 4) 转发到云商官方地址
  let upstream;
  try {
    upstream = await fetch(target.toString(), init);
  } catch (e) {
    return json(502, { error: 'upstream_unreachable', detail: String(e && e.message || e) }, request);
  }

  // 5) 响应头：透传业务头，去掉-hop-by-hop 与长度/编码头（流式转发需让平台重算）
  const DROP_RSP = new Set([
    'connection', 'transfer-encoding', 'content-length', 'content-encoding',
    'keep-alive', 'upgrade', 'proxy-authenticate', 'proxy-authorization', 'te', 'trailer',
  ]);
  const rspHeaders = new Headers();
  for (const [k, v] of upstream.headers.entries()) {
    if (!DROP_RSP.has(k.toLowerCase())) rspHeaders.set(k, v);
  }
  const outHeaders = withCors(rspHeaders, request);
  outHeaders.set('Cache-Control', 'no-store');

  // 6) 原样回传状态码与流（SSE / stream:true 逐块到达，不缓冲、不断流）
  return new Response(upstream.body, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers: outHeaders,
  });
}
