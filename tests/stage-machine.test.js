/* 总控台编排状态机 + 创作台挂起/恢复回归
   - compute 消息来源校验（主本 + NAS 副本各 6 例，对应 v29.24.s2）
   - stage_stalled / stage_resumed / stage_error 分支（对应 v29.19 方案B）
   - mf-stage.js 失败挂起路径的静态不变量 */
'use strict';
const vm = require('vm');
const H = require('./harness');

function branch(html, marker) {
  const i = html.indexOf(marker);
  if (i < 0) throw new Error('找不到分支 ' + marker);
  return H.braceBlock(html, html.indexOf('{', i)).replace(/^else if\(/, 'if(');
}
function ctx() {
  const c = {
    S: { active: true, runId: 'RUN1', step: 2, compute: 'local' },
    CMP_LABEL: { local: '本机算力', api: '第三方API', manflow: '占位' },
    logs: [], persisted: [], broadcasts: [], stops: [], toasts: [], hintText: '',
    pushLog(...a) { c.logs.push(a); },
    persistComputeHint(m) { c.persisted.push(m); },
    broadcast(m) { c.broadcasts.push(m); },
    renderCompute() {},
    stop(v) { c.stops.push(v); },
    toast(t) { c.toasts.push(t); },
    $(id) { return id === 'stageHint' ? { set textContent(v) { c.hintText = v; } } : null; }
  };
  c.window = c;
  return c;
}
function loadBranch(html, marker) {
  const c = ctx();
  vm.createContext(c);
  vm.runInContext('function onCmd(d){\n' + branch(html, marker) + '\n}', c);
  return c;
}
function reset(c) {
  c.S.compute = 'local'; c.logs = []; c.persisted = []; c.broadcasts = [];
  c.stops = []; c.toasts = []; c.hintText = '';
}

H.section('compute 来源校验（主本 + NAS 副本）');
const computeCases = [
  ['★旧阶段网页初始强报api', { runId: 'RUN1', stage: 1, mode: 'api', reason: 'init' }, 'local', 0, 0],
  ['★当前阶段初始强报api', { runId: 'RUN1', stage: 2, mode: 'api', reason: 'init' }, 'local', 0, 0],
  ['★不同runId旧任务上报', { runId: 'OLD', stage: 2, mode: 'api', reason: 'user' }, 'local', 0, 0],
  ['★无runId消息', { stage: 2, mode: 'api', reason: 'user' }, 'local', 0, 0],
  ['当前阶段用户主动切api', { runId: 'RUN1', stage: 2, mode: 'api', reason: 'user' }, 'api', 1, 1],
  ['当前阶段用户切local(同值)', { runId: 'RUN1', stage: 2, mode: 'local', reason: 'user' }, 'local', 0, 0]
];
for (const f of ['dashboard.html', 'xinghe-console/api/dashboard.html']) {
  const html = H.file(f), c = loadBranch(html, "else if(d.type==='compute'){");
  for (const [name, d, want, wp, wb] of computeCases) {
    reset(c); c.onCmd(Object.assign({ type: 'compute', __mfStage: 1, from: 'child' }, d));
    H.ok(f + ' · ' + name, c.S.compute === want && c.persisted.length === wp && c.broadcasts.length === wb);
  }
}

H.section('stage_stalled：只挂起，不停链');
for (const f of ['dashboard.html', 'xinghe-console/api/dashboard.html']) {
  const c = loadBranch(H.file(f), "else if(d.type==='stage_stalled'){");
  c.onCmd({ type: 'stage_stalled', stage: 2, reason: '算力未连通' });
  H.eq(f + ' · 不调用 stop', c.stops.length, 0);
  H.ok(f + ' · 提示含算力未连通', c.hintText.includes('算力未连通'));
  H.eq(f + ' · 日志级别 warn', c.logs[0] && c.logs[0][2], 'warn');
}

H.section('stage_resumed：恢复生成，不停链');
for (const f of ['dashboard.html', 'xinghe-console/api/dashboard.html']) {
  const c = loadBranch(H.file(f), "else if(d.type==='stage_resumed'){");
  c.onCmd({ type: 'stage_resumed', stage: 2 });
  H.eq(f + ' · 不调用 stop', c.stops.length, 0);
  H.ok(f + ' · 提示含算力已恢复', c.hintText.includes('算力已恢复'));
}

H.section('stage_error：致命错误仍停链');
for (const f of ['dashboard.html', 'xinghe-console/api/dashboard.html']) {
  const c = loadBranch(H.file(f), "else if(d.type==='stage_error'){");
  c.onCmd({ type: 'stage_error', stage: 2, reason: 'material_missing' });
  H.eq(f + ' · 调用 stop(false)', c.stops[0], false);
  H.eq(f + ' · toast 一次', c.toasts.length, 1);
}

H.section('mf-stage.js 挂起路径静态不变量');
const st = H.file('mf-stage.js');
const i = st.indexOf('if (/请求异常|Failed to fetch');
H.ok('存在失败检测分支', i > 0);
const block = H.braceBlock(st, st.indexOf('{', i));
H.ok('发 stage_stalled 非致命信号', block.includes('signal("stage_stalled"'));
H.ok('不清断点态 mfClarifyPending', !block.includes('mfClarifyPending=null'));
H.ok('不清续写快照 mfTurnSnapshot', !block.includes('mfTurnSnapshot=null'));
H.ok('不全局 doStop', !block.includes('doStop()'));
H.ok('不调 cleanResumeState', !block.includes('cleanResumeState()'));
H.ok('恢复分支发 stage_resumed', st.includes('signal("stage_resumed"'));
H.ok('恢复分支不清断点', !st.slice(st.indexOf('if (failureStalled)'), st.indexOf('var fresh = readChat()')).includes('mfClarifyPending=null'));
H.ok('failureStalled 初始为 false', st.includes('failureStalled = false'));
H.summary('stage-machine');
