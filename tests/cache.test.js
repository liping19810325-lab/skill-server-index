/* 静态资源缓存串：内容哈希替代手工版本号（v29.26.s3） */
'use strict';
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const cp = require('child_process');
const H = require('./harness');

const ROOT = H.ROOT;
function htmlFiles(dir, out) {
  for (const n of fs.readdirSync(dir)) {
    if (['.git', 'node_modules', '__pycache__'].includes(n)) continue;
    const p = path.join(dir, n);
    if (fs.statSync(p).isDirectory()) htmlFiles(p, out);
    else if (n.endsWith('.html')) out.push(p);
  }
  return out;
}
const RE = /\b(?:src|href)=(["'])(\.\/[^"']+?\.(?:js|css))(?:\?v=([^"']*))?\1/gi;
let refs = 0, badFormat = [], badHash = [], numeric = [], missing = [];
for (const f of htmlFiles(ROOT, [])) {
  const s = fs.readFileSync(f, 'utf8');
  for (const m of s.matchAll(RE)) {
    refs++;
    const target = path.resolve(path.dirname(f), m[2]);
    const v = m[3];
    if (!fs.existsSync(target)) { missing.push(path.relative(ROOT, f) + ':' + m[2]); continue; }
    if (v && /^\d+$/.test(v)) numeric.push(path.relative(ROOT, f) + ':' + m[2] + '?' + v);
    const want = crypto.createHash('sha256').update(fs.readFileSync(target)).digest('hex').slice(0, 10);
    if (!v || !/^[0-9a-f]{10}$/.test(v)) badFormat.push(path.relative(ROOT, f) + ':' + m[2]);
    else if (v !== want) badHash.push(path.relative(ROOT, f) + ':' + m[2]);
  }
}
H.section('缓存串一致性');
const chk = cp.spawnSync(process.execPath, ['tools/cache-bust.js', '--check'], { encoding: 'utf8', cwd: ROOT });
H.eq('cache-bust --check 退出码', chk.status, 0);
H.eq('手工数字版本号残留', numeric.length, 0);
H.eq('格式不符(10位hex)', badFormat.length, 0);
H.eq('哈希与文件内容不符', badHash.length, 0);
H.ok('引用总数 >= 30', refs >= 30);
/* v29.38 起归档副本三页已与根目录逐字节同步，补齐了 mf-batch.js/mf-proxy-url.js/xh-voice.js 等引用，
   缺失从 3 降到 1（仅剩 api/dashboard.html 引用 mf-compute-mode.js 的历史缺口，属总控台非编导台）。 */
H.eq('目标缺失基线=1（归档副本已同步，仅剩 api/dashboard 历史缺口）', missing.length, 1);
if (numeric.length || badFormat.length || badHash.length) {
  console.log('  详情:', numeric, badFormat, badHash);
}
H.summary('cache');
