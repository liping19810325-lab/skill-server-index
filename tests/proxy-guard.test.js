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

H.section('公共模块 mf-proxy-url.js 与 Function 同口径');
const modCode = H.file('mf-proxy-url.js');
const mc = { URL, location: { href: 'https://www.manflows.com/' }, encodeURIComponent };
mc.window = mc;
vm.createContext(mc);
vm.runInContext(modCode, mc, { filename: 'mf-proxy-url.js' });
let mdiff = 0;
for (const [h, want] of hosts) if (mc.MFProxyUrl.isProxyHost(h) !== want) mdiff++;
H.eq('isProxyHost 13 域名口径差异数', mdiff, 0);
H.eq('相对路径原样返回', mc.MFProxyUrl.proxyUrl('/api/x'), '/api/x');
H.eq('data: 原样返回', mc.MFProxyUrl.proxyUrl('data:image/png;base64,AAA'), 'data:image/png;base64,AAA');
H.eq('本机地址直连', mc.MFProxyUrl.proxyUrl('http://127.0.0.1:8080/v1/chat'), 'http://127.0.0.1:8080/v1/chat');
H.eq('公网域名走同源代理', mc.MFProxyUrl.proxyUrl('https://api.openai.com/v1/chat'),
  '/api/llm-proxy?target=' + encodeURIComponent('https://api.openai.com/v1/chat'));
H.eq('重绑定域名不走代理(直连)', mc.MFProxyUrl.proxyUrl('https://127.0.0.1.nip.io/v1'),
  'https://127.0.0.1.nip.io/v1');

H.section('主站三网页改为薄别名（调用点零改动）');
const mains = [
  ['index.html', 'mfIsProxyHost', 'mfProxyUrl'],
  ['canvas.html', 'cvIsProxyHost', 'cvProxyUrl'],
  ['editor.html', 'edIsProxyHost', 'edProxyUrl']
];
for (const [f, host, purl] of mains) {
  const s = H.file(f);
  H.ok(f + ' 引入公共模块(带哈希串)',
    /<script src="\.\/mf-proxy-url\.js\?v=[0-9a-f]{10}"><\/script>/.test(s));
  H.ok(f + ' 保留 ' + host + ' 别名',
    s.includes('function ' + host + '(h){ return window.MFProxyUrl.isProxyHost(h); }'));
  H.ok(f + ' 保留 ' + purl + ' 别名',
    s.includes('function ' + purl + '(u){ return window.MFProxyUrl.proxyUrl(u); }'));
  /* 别名在桩环境里应真的转发到公共模块 */
  const c = { window: mc, location: mc.location, URL, encodeURIComponent };
  vm.createContext(c);
  const i = s.indexOf('function ' + host + '(h){');
  vm.runInContext(s.slice(i, s.indexOf('\n', i)), c);
  H.eq(f + ' · 别名转发结果(api.openai.com)', c[host]('api.openai.com'), true);
}

H.section('归档副本口径（v29.38 已同步为主站一致薄别名）');
/* 副本曾落后主站 17 个版本、内嵌旧口径 helper（差异基线 5）；
   v29.38 起三页 HTML 与全部 JS 与根目录逐字节同步，副本也走 mf-proxy-url.js 薄别名。
   这里改为校验副本同样正确转发到公共模块，口径与主站零差异。 */
const archived = [
  ['xinghe-console/web/creative/index.html', 'mfIsProxyHost', 'mfProxyUrl'],
  ['xinghe-console/web/creative/canvas.html', 'cvIsProxyHost', 'cvProxyUrl'],
  ['xinghe-console/web/creative/editor.html', 'edIsProxyHost', 'edProxyUrl']
];
for (const [f, host, purl] of archived) {
  const s = H.file(f);
  H.ok(f + ' 引入公共模块(带哈希串)',
    /<script src="\.\/mf-proxy-url\.js\?v=[0-9a-f]{10}"><\/script>/.test(s));
  H.ok(f + ' 保留 ' + host + ' 薄别名',
    s.includes('function ' + host + '(h){ return window.MFProxyUrl.isProxyHost(h); }'));
  H.ok(f + ' 保留 ' + purl + ' 薄别名',
    s.includes('function ' + purl + '(u){ return window.MFProxyUrl.proxyUrl(u); }'));
  const c = { window: mc, location: mc.location, URL, encodeURIComponent };
  vm.createContext(c);
  const i = s.indexOf('function ' + host + '(h){');
  vm.runInContext(s.slice(i, s.indexOf('\n', i)), c);
  H.eq(f + ' · 别名转发结果(api.openai.com)', c[host]('api.openai.com'), true);
}
H.summary('proxy-guard');
