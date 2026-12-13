/* 空 catch 统计（长期治理的第一步：可度量基线 + 防新增护栏）
   用法：node tools/empty-catch.js [--json]
   只统计 catch(e){} 这种完全空的块（含 catch{}），不统计带注释/日志的块。
   排除 tests/、tools/、.git/、node_modules/、__pycache__/ 与归档副本目录。 */
'use strict';
const fs = require('fs');
const path = require('path');
const ROOT = path.resolve(__dirname, '..');
const SKIP = new Set(['.git', 'node_modules', '__pycache__', 'tests', 'tools', 'xinghe-console']);
const RE = /\bcatch\s*\([^)]*\)\s*\{\s*\}|\bcatch\s*\{\s*\}/g;

function walk(dir, out) {
  for (const n of fs.readdirSync(dir)) {
    if (SKIP.has(n)) continue;
    const p = path.join(dir, n);
    if (fs.statSync(p).isDirectory()) walk(p, out);
    else if (/\.(html|js)$/i.test(n)) out.push(p);
  }
  return out;
}
const files = {};
let total = 0;
for (const p of walk(ROOT, [])) {
  const rel = path.relative(ROOT, p);
  const n = (fs.readFileSync(p, 'utf8').match(RE) || []).length;
  if (n) { files[rel] = n; total += n; }
}
if (process.argv.includes('--json')) {
  console.log(JSON.stringify({ total, files }));
} else {
  console.log('空 catch 总数: ' + total);
  Object.entries(files).sort((a, b) => b[1] - a[1]).slice(0, 12)
    .forEach(([f, n]) => console.log('  ' + String(n).padStart(4) + '  ' + f));
  console.log('（基线护栏在 tests/empty-catch.test.js，新增空 catch 会让回归失败）');
}
