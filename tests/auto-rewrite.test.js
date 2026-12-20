/* v29.43：全自动重写闭环回归
   ------------------------------------------------------------
   目标：查重/半截句命中后默认按①自动重写并继续写后面的集，直到写满目标；
   重写完成后保留续写锚点与目标集数（解决"选①重写后停止"）；
   连续失败达上限降级③带防复读续写；停止/清空可叫停。
   采用真实 index.html 源码的静态护栏 + 关键函数沙箱执行，不访问线上服务。 */
'use strict';
const H = require('./harness');
const html = H.file('index.html');

function fnSrc(name) {
  const i = html.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('找不到函数 ' + name);
  return html.slice(i, html.indexOf('{', i)) + H.braceBlock(html, html.indexOf('{', i));
}

H.section('v29.43 全自动重写：总开关与状态');
H.ok('默认开启', /let mfAutoRewriteEnabled = true;/.test(html));
H.ok('重试上限常量为 3', /const MF_AUTO_FIX_MAX = 3;/.test(html));
H.ok('存在自动修复轮标记', /let mfAutoFixRound = false;/.test(html));
H.ok('存在连败计数', /let mfAutoFixStreak = 0;/.test(html));
H.ok('自动修复入队函数存在', html.includes('function mfAutoFixLaunch('));

H.section('查重命中：自动按①换线重写');
H.ok('查重分支判断总开关', /if\(mfAutoRewriteEnabled\)\{[\s\S]{0,200}mfParseRewind\("1", det, true\)/.test(html));
H.ok('①用 mfParseRewind("1") 起点', html.includes('mfParseRewind("1", det, true)'));
H.ok('命中后排入 loop 修复轮', html.includes('mfAutoFixLaunch("loop", rw)'));
H.ok('查重时仍保留手动弹卡分支', html.includes('mfOfferLoopHold(det); loopHold = true;   /* 手动模式'));

H.section('半截句命中：自动按①重写该集');
H.ok('半截句分支判断总开关', /if\(mfAutoRewriteEnabled\)\{[\s\S]{0,600}mfAutoFixLaunch\("quality"/.test(html));
H.ok('命中后排入 quality 修复轮', html.includes('mfAutoFixLaunch("quality", ep)'));
H.ok('手动 qualityHold 弹卡分支仍在', html.includes('mfOfferQualityHold(q, wMax, gm.total || 0, rng)'));

H.section('连败降级③：带防复读续写，防死循环');
H.ok('查重连败达上限降级', /mfAutoFixStreak < MF_AUTO_FIX_MAX[\s\S]{0,1200}自动降级为③/.test(html));
H.ok('半截句连败达上限降级', /mfAutoFixStreak < MF_AUTO_FIX_MAX[\s\S]{0,900}自动降级为③/.test(html));
H.ok('降级传防复读 note 给续写', /maybeAutoContinue\(true, antiLoop\)/.test(html));
H.ok('降级后计数归零', (html.match(/mfAutoFixStreak = 0;/g) || []).length >= 3);

H.section('★ 关键：重写完成后放行续写（解决选①后停止）');
H.ok('换线重写轮排除 holdAfterRewind', /const holdAfterRewind = isRewind && completedNormally && !interruptedDraft && !autoFixRound;/.test(html));
H.ok('自动修复轮换线重写不清续写锚点', /if\(!autoFixRound\) mfAutoContinue = null;/.test(html));
H.ok('自动修复轮不进清目标分支', /if\(!continued && !loopHold && !autoFixRound\)/.test(html));
H.ok('入口消费 autoFixRound 标记', /const autoFixRound = !!mfAutoFixRound;\n    mfAutoFixRound = false;/.test(html));

H.section('干净轮重置计数 + 停止叫停');
H.ok('干净轮重置连败计数', /!loopHold && !qualityHold && !autoFixRound && mfAutoFixStreak/.test(html));
H.ok('停止时清自动修复状态', /mfAutoFixRound = false; mfAutoFixStreak = 0;/.test(html));
H.ok('清空本页清自动修复状态', html.includes('mfAutoFixRound = false; mfAutoFixStreak = 0;   /* v29.43：清空本页'));
H.ok('入队回调复核停止态', /if\(!mfAutoFixRound \|\| isGenerating\(\)\) return;/.test(html));

H.section('mfAutoFixLaunch 沙箱：置位与入队');
{
  const fns = fnSrc('mfAutoFixLaunch');
  const sandbox = {
    mfAutoFixRound: false, mfRewindPlan: null, mfFixEpisodeTarget: 0, mfQualityFixContinue: false,
    userInput: { value: 'old' },
    isGenerating: () => false,
    enqueueSendTask: function(){ sandbox.__enq = true; },
    drainSendQueue: function(){ sandbox.__drain = true; },
    setTimeout: (fn) => { fn(); },   // 立即执行以便断言
    console
  };
  require('vm').createContext(sandbox);
  require('vm').runInContext(fns, sandbox);
  sandbox.mfAutoFixLaunch('loop', { from: 5, to: 6, note: '', avoid: [] });
  H.eq('loop 分支置换线计划', sandbox.mfRewindPlan.from, 5);
  H.eq('loop 分支置自动修复轮标记', sandbox.mfAutoFixRound, true);
  H.eq('loop 分支指令框写 1', sandbox.userInput.value, '1');
  H.ok('loop 分支入队', sandbox.__enq === true);
}
{
  const fns = fnSrc('mfAutoFixLaunch');
  const sandbox = {
    mfAutoFixRound: false, mfRewindPlan: null, mfFixEpisodeTarget: 0, mfQualityFixContinue: false,
    userInput: { value: 'old' },
    isGenerating: () => false,
    enqueueSendTask: function(){ sandbox.__enq = true; },
    drainSendQueue: function(){ sandbox.__drain = true; },
    setTimeout: (fn) => { fn(); },
    console
  };
  require('vm').createContext(sandbox);
  require('vm').runInContext(fns, sandbox);
  sandbox.mfAutoFixLaunch('quality', 8);
  H.eq('quality 分支置单集重写号', sandbox.mfFixEpisodeTarget, 8);
  H.eq('quality 分支放行续写', sandbox.mfQualityFixContinue, true);
  H.eq('quality 分支置自动修复轮标记', sandbox.mfAutoFixRound, true);
  H.ok('quality 分支入队', sandbox.__enq === true);
}

H.summary('auto-rewrite');
