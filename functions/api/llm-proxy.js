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
 *   - 域名白名单（与前端三处 helper 的正则完全一致），拒绝开放代理滥用
 *   - 拒绝 IP 字面量 / localhost / 内网地址
 *   - Authorization 等鉴权头原样透传，代理不存储任何 Key
 *   - SSE 流式响应逐块透传、不缓冲（response.body 直接交给 new Response）
 *   - 仅允许本站/本地预览来源跨域，阻止第三方站点盗用
 *
 * 前端用法（三个页面已改好，无需再动）：
 *   fetch('/api/llm-proxy?target=' + encodeURIComponent(userApiUrl), {...})
 *   userApiUrl 仍是用户填的官方地址，Key 也照旧由用户填。
 */

// 云商域名后缀白名单：命中"域名本身或其任意子域"才放行。
// 与 index.html / editor.html / canvas.html 三处 CLOUD_API_HOST 正则逐项对齐。
const ALLOWED_DOMAIN_SUFFIXES = [
  // 云平台
  'tencentcloudmaas.com', 'tencentmaas.com', 'aliyuncs.com', 'volces.com', 'baidubce.com',
  // 模型原厂
  'deepseek.com', 'moonshot.cn', 'bigmodel.cn', 'minimax.chat', 'minimaxi.com',
  'stepfun.com', 'xf-yun.com', 'baichuan-ai.com', 'xiaomimimo.com',
  // 海外原厂
  'openai.com', 'anthropic.com', 'googleapis.com', 'x.ai', 'mistral.ai', 'cohere.ai',
  // 聚合 / 路由
  'openrouter.ai', 'siliconflow.cn', 'groq.com', 'together.xyz', 'fireworks.ai',
];

const MAX_BODY_BYTES = 20 * 1024 * 1024; // 20MB，与 Node 版保持一致

function isAllowedHost(hostname) {
  const h = String(hostname || '').toLowerCase().replace(/\.$/, '');
  if (!h) return false;
  // IP 字面量（含 IPv4 / IPv6 方括号）与本机名一律拒绝
  if (/^\d+\.\d+\.\d+\.\d+$/.test(h) || h.includes(':') || h === 'localhost' || h.endsWith('.localhost')) return false;
  for (const suffix of ALLOWED_DOMAIN_SUFFIXES) {
    if (h === suffix || h.endsWith('.' + suffix)) return true;
  }
  return false;
}

function allowedOrigin(origin) {
  if (!origin) return null;
  try {
    const h = new URL(origin).hostname.toLowerCase();
    if (h === 'localhost' || h === '127.0.0.1' ||
        h === 'manflows.com' || h.endsWith('.manflows.com') ||
        h.endsWith('.pages.dev') || h === 'manflows.cn' || h.endsWith('.manflows.cn')) {
      return origin;
    }
  } catch (e) {}
  return null;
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
    return json(403, { error: 'host_not_allowed', detail: '目标域名不在白名单内：' + target.hostname }, request);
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
