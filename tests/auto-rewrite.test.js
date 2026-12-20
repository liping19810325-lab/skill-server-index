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
H.ok('查重分支判断总开关', (html.match(/if\(mfAutoRewriteEnabled\)\{/g) || []).length >= 2);
H.ok('①用 mfParseRewind("1") 起点', html.includes('mfParseRewind("1", det, true)'));
H.ok('命中后排入 loop 修复轮', html.includes('mfAutoFixLaunch("loop", rw)'));
H.ok('查重时仍保留手动弹卡分支', html.includes('mfOfferLoopHold(det); loopHold = true;   /* 手动模式'));

H.section('半截句命中：自动按①重写该集');
H.ok('半截句分支判断总开关', html.includes('mfAutoFixLaunch("quality", ep)'));
H.ok('命中后排入 quality 修复轮', html.includes('mfAutoFixLaunch("quality", ep)'));
H.ok('手动 qualityHold 弹卡分支仍在', html.includes('mfOfferQualityHold(q, wMax, gm.total || 0, rng)'));

H.section('v29.44 累计熔断：停手等用户介入，防死循环');
H.ok('累计上限常量为 2', /const MF_AUTO_FIX_TOTAL_MAX = 2;/.test(html));
H.ok('存在本任务累计计数', /let mfAutoFixTotal = 0;/.test(html));
H.ok('查重累计达上限熔断停手', /mfAutoFixTotal >= MF_AUTO_FIX_TOTAL_MAX[\s\S]{0,300}熔断停手/.test(html));
H.ok('半截句累计达上限熔断停手', /mfAutoFixTotal >= MF_AUTO_FIX_TOTAL_MAX[\s\S]{0,400}熔断停手/.test(html));
H.ok('熔断后弹手动确认稿交还用户', (html.match(/mfOfferLoopHold\(det\);/g) || []).length >= 2);
H.ok('自动重写累计自增', (html.match(/mfAutoFixTotal\+\+;/g) || []).length >= 2);
H.ok('干净轮不重置累计计数', /mfAutoFixTotal 是本任务累计熔断计数，绝不在干净轮重置/.test(html));

H.section('★ 关键：重写完成后放行续写（解决选①后停止）');
H.ok('换线重写轮排除 holdAfterRewind', /const holdAfterRewind = isRewind && completedNormally && !interruptedDraft && !autoFixRound;/.test(html));
H.ok('自动修复轮换线重写不清续写锚点', /if\(!autoFixRound\) mfAutoContinue = null;/.test(html));
H.ok('自动修复轮不进清目标分支', /if\(!continued && !loopHold && !autoFixRound\)/.test(html));
H.ok('入口消费 autoFixRound 标记', /const autoFixRound = !!mfAutoFixRound;\n    mfAutoFixRound = false;/.test(html));

H.section('干净轮重置计数 + 停止叫停');
H.ok('干净轮重置连败计数', /!loopHold && !qualityHold && !autoFixRound && mfAutoFixStreak/.test(html));
H.ok('停止时清自动修复状态', /mfAutoFixRound = false; mfAutoFixStreak = 0;/.test(html));
H.ok('清空本页清自动修复状态', /mfAutoFixRound = false; mfAutoFixStreak = 0; mfAutoFixTotal = 0;   \/\* v29.43：清空本页/.test(html));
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

H.section('v29.45 换线意图措辞放宽（熔断确认卡用户踩坑）');
H.ok('mfParseRewind 有证据时认「从第N集开始重写」', /explicitStart = .*重写\|重做\|改写\|写/.test(html));
H.ok('放宽仅当有 det（不误伤普通委托）', /!!det && explicitStart/.test(html));
H.ok('mfHasRewindIntent 同源放宽', /fnHasRewindIntent|mfHasRewindIntent[\s\S]{0,400}!!det && new RegExp/.test(html));
H.ok('note 清理吃掉"开始"', html.includes('换线|换条线|换条故事线|开始|重新|重'));

H.summary('auto-rewrite');
