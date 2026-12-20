/* v29.44：自动重写死循环 / 卡顿回归
   ------------------------------------------------------------
   症状：查重命中后自动①换线重写，重写的新稿与"被打灰但仍在窗口"的旧稿
   同剧同设定必然再次命中 → 又重写同一批（用户实测反复重写2-9集）→ 无限自激、
   DOM 与超长历史无限膨胀导致卡顿。本测试锁死三处根治点与熔断闭环。
   采用真实 index.html 源码静态护栏 + 关键函数沙箱执行，不访问线上服务。 */
'use strict';
const H = require('./harness');
const html = H.file('index.html');

function fnSrc(name) {
  const i = html.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('找不到函数 ' + name);
  return html.slice(i, html.indexOf('{', i)) + H.braceBlock(html, html.indexOf('{', i));
}

H.section('根治①：作废稿不再当查重燃料');
H.ok('查重历史排除 mf-superseded', /querySelectorAll\("\.msg\.ai"\)\.forEach\(n=>\{[\s\S]{0,200}mf-superseded[\s\S]{0,120}return;/.test(html));
H.ok('排除注释写明死循环原因', /排除被 mf-superseded 标记作废的旧稿/.test(html));

H.section('根治②：重写范围取本轮实际写出的集号');
H.ok('存在 mfAutoFixSpan 函数', html.includes('function mfAutoFixSpan('));
H.ok('重写计划用本轮集号覆盖 from/to', /const span = mfAutoFixSpan\(det, fullAiText\);[\s\S]{0,160}rw\.from = span\.from; rw\.to = span\.to;/.test(html));
H.ok('注释写明不回溯历史那一处', /绝不回溯到证据里「历史那一处」的旧集号/.test(html));

H.section('根治③：本任务累计熔断停手');
H.ok('累计上限 2 次', /const MF_AUTO_FIX_TOTAL_MAX = 2;/.test(html));
H.ok('查重分支先判累计再决定重写', /if\(mfAutoFixTotal >= MF_AUTO_FIX_TOTAL_MAX\)\{[\s\S]{0,400}mfOfferLoopHold\(det\);/.test(html));
H.ok('半截句分支先判累计再决定重写', /if\(mfAutoFixTotal >= MF_AUTO_FIX_TOTAL_MAX\)\{[\s\S]{0,400}mfOfferQualityHold\(q/.test(html));
H.ok('累计计数随现场保存', /mfAutoFixTotal: mfAutoFixTotal,/.test(html));
H.ok('累计计数随现场恢复', /mfAutoFixTotal = \(typeof s\.mfAutoFixTotal === "number"/.test(html));
H.ok('停止时清累计计数', /mfAutoFixRound = false; mfAutoFixStreak = 0; mfAutoFixTotal = 0;/.test(html));
H.ok('清空本页清累计计数', html.includes('mfAutoFixRound = false; mfAutoFixStreak = 0; mfAutoFixTotal = 0;   /* v29.43'));

H.section('mfAutoFixSpan 沙箱：范围取本轮集号且 ∩ 证据集号');
{
  const fns = fnSrc('mfAutoFixSpan') + '\n' + fnSrc('mfScanEpisodeNosLoose');
  const sandbox = { console };
  require('vm').createContext(sandbox);
  require('vm').runInContext(fns, sandbox);
  /* 本轮写出 90-97；证据里既有历史那一处(2-9)又有本轮(90-97) → 只取交集 90-97，绝不回到 2-9 */
  const text = ['《剧》第90集：', '《剧》第91集：', '《剧》第92集：'].join('\n');
  const det = { occurrences: [ { ep: 2 }, { ep: 3 }, { ep: 90 }, { ep: 91 }, { ep: 92 } ] };
  const span = sandbox.mfAutoFixSpan(det, text);
  H.eq('起点取本轮交集最小集号', span.from, 90);
  H.eq('终点取本轮交集最大集号', span.to, 92);
  /* 证据只有历史那一处(2-9)、本轮写出的是 90-97 → 无交集，退回本轮全部集号，仍不回溯 2-9 */
  const det2 = { occurrences: [ { ep: 2 }, { ep: 9 } ] };
  const span2 = sandbox.mfAutoFixSpan(det2, text);
  H.eq('无交集时起点退回本轮最小集号', span2.from, 90);
  H.eq('无交集时终点退回本轮最大集号', span2.to, 92);
  /* 半截句证据 missingEnd 也能定位 */
  const span3 = sandbox.mfAutoFixSpan({ missingEnd: [91, 92] }, text);
  H.eq('missingEnd 证据起点', span3.from, 91);
  H.eq('missingEnd 证据终点', span3.to, 92);
}

H.summary('auto-rewrite-loop');
