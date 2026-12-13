/* 档位 SSOT（mf-compute-mode.js）行为回归 —— 对应 v29.24.s1 的 11 例模拟 */
'use strict';
const vm = require('vm');
const H = require('./harness');
const CODE = H.file('mf-compute-mode.js');

function env(prefill) {
  const store = {}, events = [], listeners = {};
  if (prefill) store['mf_console_compute_hint'] = prefill;
  const sandbox = {
    localStorage: {
      getItem: k => (k in store ? store[k] : null),
      setItem: (k, v) => { store[k] = String(v); }
    },
    CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o && o.detail; } },
    addEventListener: (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); },
    dispatchEvent: e => { events.push(e); (listeners[e.type] || []).forEach(f => f(e)); }
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(CODE, sandbox, { filename: 'mf-compute-mode.js' });
  return { store, events, listeners, M: sandbox.MFComputeMode };
}

H.section('SSOT 归一化与缺省');
let e = env();
H.eq('api→api', e.M.normalize('api'), 'api');
H.eq('third_party→api', e.M.normalize('third_party'), 'api');
H.eq('third-party→api', e.M.normalize('third-party'), 'api');
H.eq('thirdparty→api', e.M.normalize('thirdparty'), 'api');
H.eq('manflow 占位档归一为 local', e.M.normalize('manflow'), 'local');
H.eq('空值归一为 local', e.M.normalize(''), 'local');
H.eq('键缺失时 get 缺省 local', e.M.get(), 'local');

H.section('set：唯一写入口');
H.eq('set(api) 返回 api', e.M.set('api'), 'api');
H.eq('写入权威键', e.store['mf_console_compute_hint'], 'api');
H.eq('派发 user 事件', e.events.length === 1 && e.events[0].detail.source, 'user');
let seen = [];
e.M.onChange((m, s) => seen.push([m, s]));
e.M.set('local');
H.eq('onChange 收到 mode', seen[0] && seen[0][0], 'local');
H.eq('onChange 收到 source', seen[0] && seen[0][1], 'user');
H.eq('占位档不写进 SSOT', e.M.set('manflow'), 'local');
H.eq('system 来源写入返回归一值', e.M.set('api', 'system'), 'api');
H.eq('事件 source=system', e.events[e.events.length - 1].detail.source, 'system');
H.eq('不传来源时缺省 user', (e.M.set('local'), e.events[e.events.length - 1].detail.source), 'user');

H.section('fromConfig：仅首次初始化，绝不覆盖用户选择');
let a = env();
H.eq('首次 compute_hint=api 初始化', a.M.fromConfig({ compute_hint: 'api' }), 'api');
H.eq('首次事件 source=config', a.events.length === 1 && a.events[0].detail.source, 'config');
let b = env();
H.eq('local.compute_mode 优先于 compute_hint', b.M.fromConfig({ compute_hint: 'api', local: { compute_mode: 'local' } }), 'local');
let c = env('local');
H.eq('★异步旧 api 回包不覆盖刚选的 local', c.M.fromConfig({ compute_hint: 'api', local: { compute_mode: 'api' } }), 'local');
H.eq('覆盖尝试不派发事件', c.events.length, 0);
let d = env('api');
H.eq('空配置返回现有值', d.M.fromConfig({}), 'api');
H.eq('app.compute_source 作为末级投影', env().M.fromConfig({ app: { compute_source: 'third_party' } }), 'api');

H.section('四网页引入一致');
for (const f of ['index.html', 'canvas.html', 'editor.html', 'dashboard.html']) {
  H.ok(f + ' head 引入 SSOT（带内容哈希串）',
    /<script src="\.\/mf-compute-mode\.js\?v=[0-9a-f]{10}"><\/script>/.test(H.file(f)));
}
H.eq('权威键名', env().M.KEY, 'mf_console_compute_hint');
H.summary('compute-mode');
