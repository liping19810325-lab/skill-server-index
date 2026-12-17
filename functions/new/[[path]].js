/**
 * Cloudflare Pages Function —— /new/* 反向代理到 new-manflows Node 服务
 *
 * 为什么需要它：www.manflows.com 是 Cloudflare Pages（纯静态），旧四页不能动；
 * 新站是 Node 22 + node:sqlite 服务，必须在 Pages Worker 内把 /new/* 这一条
 * 具体路径转发到后端。旧四页的静态资源与路由完全不受影响。
 *
 * 路由匹配：functions/new/[[path]].js → /new 与 /new/**（含 /new/api/stream 的 SSE）
 * upstream：由 Pages 环境变量 NEW_MANFLOWS_ORIGIN 指定（默认 https://skill-api.manflows.com），
 *          再由 Cloudflare Tunnel 的 path 规则把 /new/* 送到 Node 容器。
 *
 * 安全口径：
 *   - 不接受客户端指定任何 target，upstream 只能来自环境变量（不是开放代理）
 *   - 去掉 Cookie / Host / CF 注入头，避免把 Pages 域的凭据带去后端
 *   - 与旧站 /api/llm-proxy 一样拒绝裸脚本滥用（要求同源或可信来源）
 *   - SSE 直接透传 response.body，不缓冲、不等待完整响应
 */
const DEFAULT_ORIGIN = 'https://skill-api.manflows.com';
const HOP = new Set(['host', 'content-length', 'connection', 'transfer-encoding', 'upgrade',
  'cookie', 'set-cookie', 'cf-connecting-ip', 'cf-ipcountry', 'cf-ray', 'cf-visitor',
  'x-forwarded-for', 'x-forwarded-proto', 'sec-fetch-mode', 'sec-fetch-site', 'sec-fetch-dest']);

function allowed(request) {
  const origin = request.headers.get('Origin');
  if (origin) {
    try {
      const h = new URL(origin).hostname.toLowerCase();
      if (h === 'manflows.com' || h.endsWith('.manflows.com') || h === 'localhost' || h === '127.0.0.1') return true;
      if (h.endsWith('.pages.dev') && /manflow|xinghe|skill-server/.test(h)) return true;
    } catch { /* 非法 origin 串：按不允许准入处理，保持白名单口径 */ }
    return false;
  }
  const site = String(request.headers.get('Sec-Fetch-Site') || '').toLowerCase();
  if (['same-origin', 'same-site', 'none'].includes(site)) return true;
  const ref = request.headers.get('Referer');
  if (ref) { try { return new URL(ref).hostname.endsWith('manflows.com'); } catch { /* 非法 Referer：按不允许准入处理 */ } }
  return false;
}

function j(status, obj) {
  return new Response(JSON.stringify(obj), { status, headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' } });
}

export async function onRequest(context) {
  const { request, env } = context;
  if (!['GET', 'POST', 'PUT', 'HEAD', 'OPTIONS'].includes(request.method)) return j(405, { error: 'method_not_allowed' });
  if (!allowed(request)) return j(403, { error: 'origin_not_allowed' });
  if (request.method === 'OPTIONS') return new Response(null, { status: 204 });

  const incoming = new URL(request.url);
  if (incoming.pathname !== '/new' && !incoming.pathname.startsWith('/new/')) return j(404, { error: 'not_found' });

  let origin;
  try { origin = new URL(env.NEW_MANFLOWS_ORIGIN || DEFAULT_ORIGIN); }
  catch { return j(500, { error: 'bad_upstream_config' }); }
  // 只允许 http/https 且不允许 upstream 带 path / query（避免拼接歧义）
  if (!['https:', 'http:'].includes(origin.protocol) || (origin.pathname && origin.pathname !== '/') || origin.search) {
    return j(500, { error: 'bad_upstream_config' });
  }
  const upstream = origin.origin + incoming.pathname + incoming.search;

  const headers = new Headers();
  for (const [k, v] of request.headers.entries()) if (!HOP.has(k.toLowerCase())) headers.set(k, v);
  headers.set('x-mf-via', 'pages-function');
  const hasBody = !['GET', 'HEAD'].includes(request.method);
  const init = { method: request.method, headers, redirect: 'manual', body: hasBody ? request.body : undefined };
  // 普通请求限时；SSE 不设超时（长连接由后端 15s 心跳维持）
  const isStream = incoming.pathname.startsWith('/new/api/stream');
  if (!isStream) init.signal = AbortSignal.timeout(30000);

  let r;
  try { r = await fetch(upstream, init); }
  catch (e) { return j(502, { error: 'upstream_unreachable', detail: String(e.message || e).slice(0, 160) }); }

  const out = new Headers();
  const drop = new Set(['connection', 'transfer-encoding', 'content-length', 'set-cookie']);
  for (const [k, v] of r.headers.entries()) if (!drop.has(k.toLowerCase())) out.set(k, v);
  out.set('x-mf-via', 'pages-function');
  out.set('cache-control', isStream ? 'no-cache, no-transform' : 'no-store');
  return new Response(r.status === 304 || request.method === 'HEAD' ? null : r.body, { status: r.status, statusText: r.statusText, headers: out });
}
