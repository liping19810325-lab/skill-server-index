/* 漫流四前端 · 自动化测试公共桩（零依赖，Node 18+ 可直接跑）
   目的：把每次整改时临时写的模拟脚本固化成可重复运行的回归测试。
   注意：所有桩只模拟浏览器 API，不修改仓库代码、不访问线上服务。 */
'use strict';
const fs = require('fs');
const vm = require('vm');
const os = require('os');
const path = require('path');
const cp = require('child_process');

const ROOT = path.resolve(__dirname, '..');
const file = p => fs.readFileSync(path.join(ROOT, p), 'utf8');
const read = (p, enc) => fs.readFileSync(path.join(ROOT, p), enc);

let TOTAL = 0, PASS = 0;
function eq(name, got, want) {
  TOTAL++;
  const ok = got === want;
  if (ok) PASS++;
  console.log('  ' + (ok ? '✓' : '✗') + ' ' + name + ' => ' + JSON.stringify(got)
    + (ok ? '' : ' (期望 ' + JSON.stringify(want) + ')'));
  return ok;
}
function ok(name, cond) { return eq(name, !!cond, true); }
function section(t) { console.log('\n=== ' + t + ' ==='); }
function summary(label) {
  console.log('\n[' + label + '] 结果 ' + PASS + '/' + TOTAL);
  if (PASS !== TOTAL) process.exit(1);
}

/* 花括号平衡取块：从 s 中 startIdx 起（该位置必须是 '{'）取到配对 '}' */
function braceBlock(s, startIdx) {
  let d = 0;
  for (let j = startIdx; j < s.length; j++) {
    if (s[j] === '{') d++;
    else if (s[j] === '}') { d--; if (d === 0) return s.slice(startIdx, j + 1); }
  }
  throw new Error('braceBlock: 未闭合');
}
function inlineScripts(html) {
  return [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/gi)].map(m => m[1]);
}
function checkSyntax(code, label) {
  const p = path.join(os.tmpdir(), 'mf_check_' + label.replace(/[^\w]/g, '_') + '.js');
  fs.writeFileSync(p, code);
  const r = cp.spawnSync(process.execPath, ['--check', p], { encoding: 'utf8' });
  try { fs.unlinkSync(p); } catch (e) {}
  return r.status === 0 ? '' : (r.stderr || '').slice(0, 400);
}

function el(id) {
  return {
    id, textContent: '', innerHTML: '', className: '', value: '', style: {}, onclick: null,
    classList: { add() {}, remove() {}, toggle() {} }, dataset: {},
    appendChild() {}, removeChild() {}, remove() {}, setAttribute() {}, getAttribute() { return ''; },
    querySelectorAll() { return []; }, querySelector() { return null; }, addEventListener() {},
    insertAdjacentHTML() {}, focus() {}, click() {}, closest() { return null; }
  };
}

/* mf-stage.js 整文件运行桩：真实执行 IIFE + boot，捕获信号/定时器/监听。
   opts.pageReady=false 可模拟「boot 时原网页函数尚未就绪」——历史上锁死 API 的时序缺口。 */
function makeStageEnv(query, pageMode, opts) {
  opts = opts || {};
  const store = {}, els = {}, listeners = {}, intervals = [], timeouts = [], signals = [];
  let mode = pageMode, ready = opts.pageReady !== false;
  /* ★ v29.26.s6：模拟原网页的指令框，使 callPage 里 userInput.value=... 的写入可被断言。
     此前桩里没有 userInput，导致「指令被写成档位串 local」的回归 178 例全绿仍漏过。 */
  const userInput = el('userInput');
  const sandbox = {
    userInput,
    console, URLSearchParams, URL, Date, Math, JSON, String, Number, Object, Array, RegExp,
    parseInt, parseFloat, encodeURIComponent, decodeURIComponent, isNaN,
    setTimeout: fn => { timeouts.push(fn); return timeouts.length; }, clearTimeout() {},
    setInterval: fn => { intervals.push(fn); return intervals.length; }, clearInterval() {},
    location: { search: query, pathname: '/', origin: 'https://www.manflows.com',
      href: 'https://www.manflows.com/' + query },
    localStorage: {
      getItem: k => (k in store ? store[k] : null),
      setItem: (k, v) => { store[k] = String(v); },
      removeItem: k => { delete store[k]; },
      key: i => Object.keys(store)[i] || null,
      get length() { return Object.keys(store).length; }
    },
    CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
    BroadcastChannel: class {
      constructor(n) { this.name = n; }
      postMessage(m) { signals.push(JSON.parse(JSON.stringify(m))); }
      close() {}
    },
    document: {
      readyState: 'complete', head: el('head'), body: el('body'),
      getElementById: id => (els[id] || (els[id] = el(id))),
      createElement: tag => el(tag),
      querySelector: () => null, querySelectorAll: () => [],
      addEventListener: (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); }
    }
  };
  sandbox.window = sandbox;
  sandbox.parent = sandbox;
  sandbox.opener = null;
  sandbox.addEventListener = (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); };
  sandbox.removeEventListener = () => {};
  sandbox.dispatchEvent = e => { (listeners[e.type] || []).forEach(f => f(e)); };
  sandbox.eval = expr => vm.runInContext(String(expr), sandbox);
  vm.createContext(sandbox);
  /* ★ v29.26.s6 专项排查：允许在 boot 之前预置同源 localStorage，
     用于模拟半自动「总控台预写指令 → 弹窗自举闸门」的真实链路。 */
  if (opts.seedStore) Object.assign(store, opts.seedStore);
  Object.defineProperty(sandbox, 'computeMode', {
    configurable: true, get: () => mode, set: v => { mode = v; }
  });
  Object.defineProperty(sandbox, 'mfApplyExternalComputeMode', {
    configurable: true, get: () => ready ? (m => { mode = m; }) : undefined
  });
  vm.runInContext(opts.ssotFile || file('mf-compute-mode.js'), sandbox, { filename: 'mf-compute-mode.js' });
  vm.runInContext(opts.stageFile || file('mf-stage.js'), sandbox, { filename: 'mf-stage.js' });
  return {
    sandbox, signals, intervals, timeouts, listeners, store,
    get mode() { return mode; }, setMode: v => { mode = v; }, setReady: v => { ready = v; },
    input: () => userInput.value,
    ssot: () => sandbox.MFComputeMode.get(),
    msg: d => (listeners.message || []).forEach(f => f({ data: d, source: {} })),
    tick: () => intervals.forEach(f => f()),
    clear: () => { signals.length = 0; }
  };
}

/* 提取 HTML 内联脚本中的某个分支（如 else if(d.type==='compute'){...}）到独立函数桩 */
function branchStub(html, marker, stubHead, stubBody) {
  const i = html.indexOf(marker);
  if (i < 0) throw new Error('branchStub: 找不到 ' + marker);
  const b = braceBlock(html, html.indexOf('{', i));
  return stubHead + '\nfunction onCmd(d){\n' + b.replace(/^else if\(/, 'if(') + '\n}\n' + stubBody;
}
function runStub(code, label) {
  const p = path.join(os.tmpdir(), 'mf_stub_' + label.replace(/[^\w]/g, '_') + '.js');
  fs.writeFileSync(p, code);
  const r = cp.spawnSync(process.execPath, [p], { encoding: 'utf8' });
  try { fs.unlinkSync(p); } catch (e) {}
  return r;
}

module.exports = { ROOT, file, read, eq, ok, section, summary, braceBlock, inlineScripts,
  checkSyntax, el, makeStageEnv, branchStub, runStub };
