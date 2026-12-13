/* 空 catch 治理护栏：可度量基线 + 只允许减少、不允许新增（v29.26.s4） */
'use strict';
const cp = require('child_process');
const H = require('./harness');
const BASELINE = 462;   /* 2026-12-13 基线（新增公共模块已把自身 1 处空 catch 改为带说明注释） */

const r = cp.spawnSync(process.execPath, ['tools/empty-catch.js', '--json'],
  { encoding: 'utf8', cwd: H.ROOT });
H.eq('统计工具退出码', r.status, 0);
const data = JSON.parse(r.stdout.trim());
H.ok('统计有效（总量 >= 400）', data.total >= 400);
H.ok('空 catch 总数不超过基线 ' + BASELINE, data.total <= BASELINE);
const guard = { 'index.html': 141, 'editor.html': 130, 'dashboard.html': 83,
  'canvas.html': 61, 'mf-stage.js': 25 };
for (const [f, n] of Object.entries(guard)) {
  H.ok(f + ' 不超过 ' + n + '（实测 ' + (data.files[f] || 0) + '）', (data.files[f] || 0) <= n);
}
console.log('  · 当前总数 ' + data.total + '（基线 ' + BASELINE + '，治理只减不增）');
console.log('  · Top5: ' + Object.entries(data.files).sort((a, b) => b[1] - a[1]).slice(0, 5)
  .map(([f, n]) => f + '=' + n).join(', '));
H.summary('empty-catch');
