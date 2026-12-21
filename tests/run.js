/* 一键回归：node tests/run.js （零依赖，不需要 npm install）
   每个 suite 独立进程执行，任一失败立即以非 0 退出。 */
'use strict';
const cp = require('child_process');
const path = require('path');

const suites = [
  'compute-mode.test.js',
  'stage-compute.test.js',
  'stage-semi.test.js',
  'stage-machine.test.js',
  'quality-rewind.test.js',
  'auto-rewrite.test.js',
  'auto-rewrite-loop.test.js',
  'material-full-script.test.js',
  'batch-orchestration.test.js',
  'stability-bc.test.js',
  'proxy-guard.test.js',
  'html-syntax.test.js',
  'cache.test.js',
  'empty-catch.test.js',
  'download-integrity.test.js'
];
let failed = 0, ran = 0;
for (const s of suites) {
  const p = path.join(__dirname, s);
  if (!require('fs').existsSync(p)) continue;   /* 尚未落地的 suite 自动跳过 */
  ran++;
  console.log('\n########## ' + s + ' ##########');
  const r = cp.spawnSync(process.execPath, [p], { encoding: 'utf8', cwd: path.resolve(__dirname, '..') });
  if (r.stdout) process.stdout.write(r.stdout);
  if (r.stderr) process.stderr.write(r.stderr);
  if (r.status !== 0) { failed++; console.log('!! ' + s + ' 失败'); }
}
console.log('\n================ 汇总：' + (ran - failed) + '/' + ran + ' 个 suite 通过 ================');
process.exit(failed ? 1 : 0);
