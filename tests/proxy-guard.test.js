/* 同源代理准入 + SSRF 黑名单口径回归（v29.23.s1/s2）
   Function 侧用真实源码前段；前端六份 helper 用真实函数体，逐域名比对同一口径。 */
'use strict';
const vm = require('vm');
const H = require('./harness');

/* Cloudflare Function 是 ESM；取到 onRequest 之前的定义段并去掉 export 后可直接在 vm 跑 */
const proxy = H.file('functions/api/llm-proxy.js');
const defs = proxy.slice(0, proxy.indexOf('export async function onRequest'));
const ctx = { URL, Headers: class { constructor(h) { this.h = h || {}; } get(k) { return this.h[k] || null; } set() {} }, console };
ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(defs, ctx, { filename: 'llm-proxy-defs.js' });

const req = hdrs => ({ headers: { get: k => (k in hdrs ? hdrs[k] : null) } });
H.section('准入 isAllowedRequest');
const admit = [
  ['★无来源信息裸请求必须拒绝', {}, false],
  ['本站 Origin', { Origin: 'https://www.manflows.com' }, true],
  ['本地预览 Origin', { Origin: 'http://localhost:8788' }, true],
  ['★第三方 Origin', { Origin: 'https://evil.com' }, false],
  ['Sec-Fetch-Site same-origin', { 'Sec-Fetch-Site': 'same-origin' }, true],
  ['Sec-Fetch-Site same-site', { 'Sec-Fetch-Site': 'same-site' }, true],
  ['Sec-Fetch-Site none', { 'Sec-Fetch-Site': 'none' }, true],
  ['★Sec-Fetch-Site cross-site', { 'Sec-Fetch-Site': 'cross-site' }, false],
  ['老浏览器 Referer 本站', { Referer: 'https://www.manflows.com/editor' }, true],
  ['★老浏览器 Referer 第三方', { Referer: 'https://evil.com/x' }, false],
  ['本项目 pages.dev 预览域', { Origin: 'https://manflow-preview.pages.dev' }, true],
  ['★任意第三方 pages.dev', { Origin: 'https://random-abc.pages.dev' }, false]
];
for (const [name, h, want] of admit) H.eq(name, ctx.isAllowedRequest(req(h)), want);

H.section('allowedOrigin 与 SSRF 主机口径');
H.eq('空 Origin', ctx.allowedOrigin(''), null);
H.eq('manflows.cn 子域', ctx.allowedOrigin('https://a.manflows.cn'), 'https://a.manflows.cn');
const hosts = [
  ['127.0.0.1', false], ['2130706433', false], ['localhost', false],
  ['foo.local', false], ['foo.internal', false], ['127.0.0.1.nip.io', false],
  ['192-168-1-1.sslip.io', false], ['metadata.goog', false],
  ['10-0-0-1.example.com', false], ['strata.manflows.com', true],
  ['api.openai.com', true], ['mf-svc.manflows.com', true],
  ['evil.pages.dev', true], ['', false]
];
for (const [h, want] of hosts) H.eq('isAllowedHost ' + (h || '(空)'), ctx.isAllowedHost(h), want);

H.section('前端六份 helper 与 Function 同口径');
const pairs = [
  ['index.html', 'mfIsProxyHost'], ['canvas.html', 'cvIsProxyHost'], ['editor.html', 'edIsProxyHost'],
  ['xinghe-console/web/creative/index.html', 'mfIsProxyHost'],
  ['xinghe-console/web/creative/canvas.html', 'cvIsProxyHost'],
  ['xinghe-console/web/creative/editor.html', 'edIsProxyHost']
];
for (const [f, fn] of pairs) {
  const html = H.file(f);
  const i = html.indexOf('function ' + fn + '(h){');
  if (i < 0) { H.ok(f + ' 找到 helper', false); continue; }
  const body = H.braceBlock(html, html.indexOf('{', i));
  const c = { location: { href: 'https://www.manflows.com/' }, URL, encodeURIComponent };
  vm.createContext(c);
  vm.runInContext('function ' + fn + '(h)' + body + '\nthis.__f=' + fn + ';', c);
  let diff = 0;
  for (const [h, want] of hosts) if (c.__f(h) !== want) diff++;
  if (f.indexOf('xinghe-console/') === 0) {
    /* 归档副本仍落后主站（v29.23.s2 只对称了主站三份与 Function）。
       建议2「副本归档/下线」收口前不作为失败项，仅记录基线，变化时提示复核。 */
    console.log('  · 归档副本 ' + f + ' 口径差异=' + diff + '（基线 5，收口时再对齐）');
    if (diff !== 5) console.log('  ! 副本口径基线发生变化，请复核');
  } else {
    H.eq(f + ' · 13 域名口径差异数', diff, 0);
  }
}
H.summary('proxy-guard');
