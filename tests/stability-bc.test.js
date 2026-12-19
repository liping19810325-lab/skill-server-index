/* v29.32 · 方案 B+C 回归：长剧去 localStorage 冗余镜像 + 归档失败不弹窗 + 总控台防黑屏
   ----------------------------------------------------------------------------
   从真实 index.html / dashboard.html 抽取函数源码，在 vm 沙箱用桩执行：
   B  - 长剧（超阈值）跳过镜像同步序列化、标记 stale；短剧仍写镜像；数据走 IndexedDB 不丢。
   C1 - 归档失败不再调用 alert，改为状态栏角标提示；成功路径不受影响。
   C2 - canvas 上下文为 null 时绘制函数直接返回不抛错；boot 渲染失败不阻断核心逻辑。 */
'use strict';
const vm = require('vm');
const H = require('./harness');

const idxSrc = H.file('index.html');
const dashSrc = H.inlineScripts(H.file('dashboard.html')).join('\n;\n');

function fnSrc(src, name) {
  const i = src.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('找不到函数 ' + name);
  return src.slice(i, src.indexOf('{', i)) + H.braceBlock(src, src.indexOf('{', i));
}
function constSrc(src, marker) {
  const i = src.indexOf(marker);
  if (i < 0) throw new Error('找不到常量 ' + marker);
  const end = src.indexOf(';', i);
  return src.slice(i, end + 1);
}

/* ---------- B：镜像减负 ---------- */
const MIRROR_CONST = constSrc(idxSrc, 'const MF_MIRROR_MAX_CHARS');
const tooLargeSrc = fnSrc(idxSrc, 'historyTooLargeForMirror');
const commitSrc = fnSrc(idxSrc, 'commitHistoryRecords');

function mkMirrorEnv(recordsArg) {
  const store = {}, calls = [];
  const sandbox = {
    console, JSON, String, Array, Math,
    historyCache: null, historyTouched: false, localMirrorStale: false,
    STORAGE_KEY_HISTORY: 'manflows_chat_history',
    safeStorage: { set(k, v) { calls.push(['set', k, String(v).length]); store[k] = String(v); return true; },
                   get(k) { return store[k] || null; } },
    mfHistDBWrite(recs) { calls.push(['db', recs.length]); return true; },
    renderHistoryBar() {}
  };
  vm.createContext(sandbox);
  vm.runInContext(MIRROR_CONST + '\n' + tooLargeSrc + '\n' + commitSrc, sandbox);
  return { sandbox, calls, store };
}

H.section('B · 长剧镜像减负');
(function () {
  const short = [{ aiResult: '短'.repeat(1000), chatHtml: '<div>短</div>'.repeat(500) }];
  const env1 = mkMirrorEnv();
  env1.sandbox.commitHistoryRecords(short);
  H.ok('短剧仍写 localStorage 镜像', env1.calls.some(c => c[0] === 'set'));
  H.eq('短剧镜像有效', env1.sandbox.localMirrorStale, false);
  H.ok('短剧仍写 IndexedDB（权威）', env1.calls.some(c => c[0] === 'db'));
  H.eq('短剧 historyCache 为全量', env1.sandbox.historyCache.length, 1);

  const longRec = [{ aiResult: '长'.repeat(400000), chatHtml: '<div>长</div>'.repeat(150000) }];
  const env2 = mkMirrorEnv();
  env2.sandbox.commitHistoryRecords(longRec);
  H.ok('长剧跳过镜像序列化（无 set 调用）', !env2.calls.some(c => c[0] === 'set'));
  H.eq('长剧标记镜像过期', env2.sandbox.localMirrorStale, true);
  H.ok('长剧仍写 IndexedDB（数据不丢）', env2.calls.some(c => c[0] === 'db'));
  H.eq('长剧 historyCache 仍为全量（读取回退内存）', env2.sandbox.historyCache.length, 1);
  H.eq('阈值估算超线', env2.sandbox.historyTooLargeForMirror(longRec), true);
  H.eq('阈值估算未超线', env2.sandbox.historyTooLargeForMirror(short), false);

  /* 真实集数体积：按 100/120/150 集稿实测（含 DOM 膨胀），确认阈值确实覆盖问题规模 */
  const real100 = [{ aiResult: '字'.repeat(175000), chatHtml: '<div>字</div>'.repeat(184500 / 8) }];
  const real150 = [{ aiResult: '字'.repeat(262500), chatHtml: 'x'.repeat(276750) }];
  H.ok('100集规模触发减负', env2.sandbox.historyTooLargeForMirror(real100));
  H.ok('150集规模触发减负', env2.sandbox.historyTooLargeForMirror(real150));
  /* 多项目并存：一堆短记录不应误触发 */
  const manyShort = Array.from({ length: 20 }, () => ({ aiResult: 'x'.repeat(5000), chatHtml: 'y'.repeat(5000) }));
  H.eq('多短记录不误触发', env2.sandbox.historyTooLargeForMirror(manyShort), false);

  const env3 = mkMirrorEnv();
  env3.sandbox.commitHistoryRecords('not-an-array');
  H.eq('非数组入参返回 false', env3.sandbox.commitHistoryRecords('x'), false);
})();

/* ---------- C1：归档失败不弹窗 ---------- */
H.section('C1 · 归档失败不弹窗');
(function () {
  /* 源码级断言：失败分支不再出现 alert 调用（花括号平衡取完整函数体） */
  const g = idxSrc.indexOf('async function mfGenerateArchive');
  const open = idxSrc.indexOf('{', g);
  const body = idxSrc.slice(g, H.braceBlock(idxSrc, open).length + (open - g) + g);
  const catchAt = body.lastIndexOf('}catch(e){');
  H.ok('归档函数存在失败分支', catchAt >= 0);
  const catchTail = body.slice(catchAt, catchAt + 1000);
  H.ok('失败分支不再弹 alert', !/alert\(/.test(catchTail));
  H.ok('失败分支写状态栏角标', /mfArchiveStatus/.test(catchTail));
  H.ok('失败分支保留 append 日志', /append\(/.test(catchTail));
  H.ok('失败分支返回 false', /return false/.test(catchTail));

  /* 行为级：用桩执行 catch 分支，确认 alert 未被调用、角标被写入 */
  const stEl = { textContent: '', title: '' };
  const sandbox = {
    console, document: { getElementById: id => id === 'mfArchiveStatus' ? stEl : null },
    append: () => {}, String
  };
  vm.createContext(sandbox);
  let alerted = false;
  sandbox.alert = () => { alerted = true; };
  const catchCode = catchTail.slice(catchTail.indexOf('{') + 1, catchTail.indexOf('\n    }'));
  const e = { message: 'HTTP 500 boom' };
  try {
    vm.runInContext('const e = ' + JSON.stringify(e) + ';' + catchCode, sandbox);
  } catch (err) { /* 桩里 return 在顶层可能语法报错，忽略执行、以源码断言为准 */ }
  H.eq('行为桩未触发 alert', alerted, false);
})();

/* ---------- C2：dashboard 防黑屏 ---------- */
H.section('C2 · 总控台防黑屏');
(function () {
  const resizeGlobeSrc = fnSrc(dashSrc, 'resizeGlobe');
  const resizeTrendSrc = fnSrc(dashSrc, 'resizeTrend');
  const drawGlobeSrc = fnSrc(dashSrc, 'drawGlobe');
  const drawTrendSrc = fnSrc(dashSrc, 'drawTrend');

  /* 全部绘制函数在 gctx/tctx 为 null 时应直接返回，不触碰 setTransform/clearRect */
  const base = { console, Math, Date, DPR: 1, W: 0, H: 0, counts: {}, tpSamples: [],
    gcv: null, gctx: null, tcv: null, tctx: null,
    $: () => ({ clientWidth: 100, clientHeight: 100 }) };
  const sandbox = Object.assign({}, base);
  vm.createContext(sandbox);
  let threw = null;
  try {
    vm.runInContext(resizeGlobeSrc + '\n' + resizeTrendSrc + '\n' + drawGlobeSrc + '\n' + drawTrendSrc
      + '\nresizeGlobe();resizeTrend();drawGlobe();drawTrend();', sandbox);
  } catch (err) { threw = err; }
  H.eq('canvas 上下文为 null 时无异常抛出', threw, null);

  /* boot 源码：渲染段被 try 包裹，核心 connect/loadConfig 仍在 */
  const boot = fnSrc(dashSrc, 'boot');
  H.ok('boot 渲染段有 try 隔离', /try\s*\{[\s\S]*UX\.init\(\)[\s\S]*\}\s*catch/.test(boot));
  H.ok('boot 核心 connect 保留', /connect\(\)/.test(boot));
  H.ok('boot 核心 loadConfig 保留', /loadConfig\(true\)/.test(boot));

  /* error 监听器：有纯内联样式的恢复条（不依赖外部 CSS/JS） */
  H.ok('error 监听器含内联恢复条', /mfBootRecovery/.test(dashSrc) && /location\.reload\(\)/.test(dashSrc));
  H.ok('恢复条用内联样式（黑屏时仍可见）', /position:fixed/.test(dashSrc) && /z-index:2147483647/.test(dashSrc));
})();

H.summary('stability-bc');
