/* 漫流四前端 · 静态资源缓存串生成器（替代手工 v=30）
   ------------------------------------------------------------
   用法：
     node tools/cache-bust.js          按文件内容刷新所有 HTML 里的 .js/.css 引用串
     node tools/cache-bust.js --check  只校验不写，引用串与文件内容不一致时退出码 1

   规则：对每个本地 .js/.css 引用，取其文件字节的 SHA-256 前 10 位作为 ?v=，
   因此内容不变则串不变（幂等）、内容一变则必换串；不再需要人工递增版本号。
   目标文件不存在的引用（归档副本既有缺口）保留原样并提示，不作为失败项。
   logo.png 等图片不纳入（不随代码发版变化）。 */
'use strict';
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const ROOT = path.resolve(__dirname, '..');
const CHECK = process.argv.includes('--check');
const DIGITS = 10;

function walk(dir, out) {
  for (const name of fs.readdirSync(dir)) {
    if (name === '.git' || name === 'node_modules' || name === '__pycache__') continue;
    const p = path.join(dir, name);
    const st = fs.statSync(p);
    if (st.isDirectory()) walk(p, out);
    else if (name.toLowerCase().endsWith('.html')) out.push(p);
  }
  return out;
}
function hash(p) {
  return crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex').slice(0, DIGITS);
}
/* 只匹配本地相对 .js/.css 引用；已有 ?v= 一并吃掉 */
const RE = /\b(src|href)=(["'])(\.\/[^"']+?\.(?:js|css))(?:\?v=[^"']*)?\2/gi;

const htmls = walk(ROOT, []);
let changed = 0, missing = 0, total = 0;
for (const f of htmls) {
  const src = fs.readFileSync(f, 'utf8');
  const rel = path.relative(ROOT, f);
  const misses = [];
  const out = src.replace(RE, (m, attr, quote, ref) => {
    total++;
    const target = path.resolve(path.dirname(f), ref);
    if (!fs.existsSync(target)) {
      missing++;
      if (misses.indexOf(ref) < 0) misses.push(ref);
      return attr + '=' + quote + ref + quote;   /* 保留原样：归档副本既有缺口，不在本轮收口 */
    }
    const want = attr + '=' + quote + ref + '?v=' + hash(target) + quote;
    if (want !== m) changed++;
    return want;
  });
  if (!CHECK && out !== src) fs.writeFileSync(f, out);
  if (misses.length) console.log('  · ' + rel + ' 目标缺失(保留原样): ' + misses.join(', '));
}
console.log((CHECK ? '[check] ' : '[write] ') + '引用 ' + total + ' 处，需更新 ' + changed
  + ' 处，目标缺失 ' + missing + ' 处');
if (CHECK && changed) process.exit(1);
