/* v29.27：半截句自检(qualityHold) 与换线重写(rewind) 状态机抢占的根治回归
   ------------------------------------------------------------
   真实抽取 index.html 内联脚本里的函数源码与「发送入口守卫」「qualityHold 确认分支」两段代码，
   在 vm 沙箱里用桩执行，覆盖用户实际踩到的输入序列，而不是只做静态字符串断言。 */
'use strict';
const vm = require('vm');
const H = require('./harness');
const html = H.file('index.html');

/* 按函数名抽取完整函数体（含声明头之外的 {...}），与 harness.braceBlock 同源口径 */
function fnSrc(name) {
  const i = html.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('找不到函数 ' + name);
  return html.slice(i, html.indexOf('{', i)) + H.braceBlock(html, html.indexOf('{', i));
}
const epNumLine = (html.match(/^const MF_EP_NUM = .*;$/m) || [])[0];
if (!epNumLine) throw new Error('找不到 MF_EP_NUM 声明');

const core = [
  epNumLine,
  fnSrc('mfLoopSpan'), fnSrc('mfLoopAvoidPoints'), fnSrc('mfCnNumber'),
  fnSrc('mfHasRewindIntent'), fnSrc('mfParseRewind')
].join('\n');

/* 发送入口的「换线重写通用拦截」整块：从 rwTyped 到「若上轮已吐理解稿待确认」之前 */
function entrySrc() {
  const start = html.indexOf('        const rwTyped = mfInputVal().trim();');
  const end = html.indexOf('        /* 若上轮已吐理解稿待确认', start);
  if (start < 0 || end < 0) throw new Error('找不到发送入口守卫');
  return 'function entry(){\n' + html.slice(start, end) + '\nreturn "FELL_THROUGH";\n}';
}
/* qualityHold 三选项确认分支整块 */
function qualityBranchSrc() {
  const marker = '            if(p.qualityHold){';
  const i = html.indexOf(marker);
  if (i < 0) throw new Error('找不到 qualityHold 分支');
  return 'function qualityBranch(p){\n' + H.braceBlock(html, html.indexOf('{', i)) + '\nreturn "END";\n}';
}

function makeEnv(state) {
  const logs = [], calls = [];
  const sandbox = {
    console, Math, JSON, parseInt, parseFloat, isNaN, String, Number, Array, Object, RegExp, Date,
    typed: state.typed, skill: state.skill === undefined ? 'a' : state.skill,
    mfClarifyPending: state.pending || null,
    mfLastUploadLoopDet: state.lastDet || null,
    mfRewindPlan: null, mfAutoContinue: null, mfScriptGoal: null,
    mfResumeMode: false, mfResumeDom: null, mfResumeUserNote: '', mfResumeHoldAfter: false,
    mfFixEpisodeTarget: 0, mfQualityFixContinue: false,
    currentSkillKey: state.skill === undefined ? 'a' : state.skill,
    userInput: { value: state.typed },
    mfInputVal: () => String(sandbox.typed || ''),
    mfEchoSubmittedCommand: cmd => { calls.push('echo:' + cmd); sandbox.typed = ''; },
    append: (t, k) => { logs.push(String(t)); calls.push('append:' + k); },
    sendMessage: () => { calls.push('sendMessage'); },
    maybeAutoContinue: () => { calls.push('maybeAutoContinue'); return true; },
    mfAlignIsConfirm: () => false,
    collectWrittenEpisodeSet: () => new Set([1, 2, 3, 4, 5]),
    buildResumeContext: () => 'CTX',
    lastAiMsg: () => ({ id: 'ai-msg-stub' }),
    fullAiText: ''
  };
  vm.createContext(sandbox);
  vm.runInContext(core + '\n' + entrySrc() + '\n' + qualityBranchSrc(), sandbox, { filename: 'index.inline.stub.js' });
  return { sandbox, logs, calls };
}

const LOOP_DET = { episode: 71, occurrences: [{ ep: 71, text: '△ 甲转身' }, { ep: 74, text: '△ 乙进门' }] };
const QUALITY_PENDING = { qualityHold: true, qualityDet: { missingEnd: [5] } };
const LOOP_PENDING = { loopHold: true, loopDet: LOOP_DET };

H.section('中文数字集号归一化');
{
  const { sandbox } = makeEnv({ typed: '' });
  for (const [s, n] of [['5', 5], ['五', 5], ['五十六', 56], ['一百', 100],
    ['一百零五', 105], ['十', 10], ['十一', 11], ['二十', 20], ['两', 2], ['〇', 0]]) {
    H.eq('mfCnNumber(' + s + ')', sandbox.mfCnNumber(s), n);
  }
  /* NaN !== NaN，非法输入用 ok 兜住 */
  H.ok('mfCnNumber(abc) 为 NaN', Number.isNaN(sandbox.mfCnNumber('abc')));
  H.ok('mfCnNumber(第五) 为 NaN', Number.isNaN(sandbox.mfCnNumber('第五')));
}

H.section('证据类型：半截句集号也能取到起点');
{
  const { sandbox } = makeEnv({ typed: '' });
  const a = sandbox.mfLoopSpan({ missingEnd: [5] });
  H.eq('missingEnd 起点', a && a.from, 5);
  H.eq('missingEnd 终点', a && a.to, 5);
  const b = sandbox.mfLoopSpan({ missingEnd: [5, 9] });
  H.eq('多个缺集 from', b && b.from, 5);
  H.eq('多个缺集 to', b && b.to, 9);
  const c = sandbox.mfParseRewind('1', { missingEnd: [5] }, true);
  H.eq('qualityDet 兜底 1 → from', c && c.from, 5);
  const d = sandbox.mfLoopSpan(LOOP_DET);
  H.eq('原查重证据不受影响', d && d.from + '-' + d.to, '71-74');
}

H.section('用户实际输入序列：发送入口守卫');
{
  const e = makeEnv({ typed: '1', pending: QUALITY_PENDING });
  H.eq('qualityHold + 「1」落到确认分支', e.sandbox.entry(), 'FELL_THROUGH');
  H.eq('不回显/不报错', e.calls.length, 0);
  H.eq('不设换线计划', e.sandbox.mfRewindPlan, null);
}
{
  const e = makeEnv({ typed: '从第五集换线重写，然后继续写，直到完整全部100集剧本正文', pending: QUALITY_PENDING });
  H.eq('qualityHold + 中文换线句落到确认分支', e.sandbox.entry(), 'FELL_THROUGH');
  H.eq('不被换线通道吞掉', e.calls.length, 0);
}
{
  const e = makeEnv({ typed: '1', pending: LOOP_PENDING });
  H.eq('loopHold + 「1」仍走换线重写', e.sandbox.entry(), undefined);
  H.eq('换线计划 from', e.sandbox.mfRewindPlan && e.sandbox.mfRewindPlan.from, 71);
  H.eq('换线计划 to', e.sandbox.mfRewindPlan && e.sandbox.mfRewindPlan.to, 74);
  H.ok('调用了 sendMessage', e.calls.includes('sendMessage'));
}
{
  for (const typed of ['2', '3']) {
    const e = makeEnv({ typed, pending: QUALITY_PENDING });
    H.eq('qualityHold + 「' + typed + '」落到确认分支', e.sandbox.entry(), 'FELL_THROUGH');
  }
}
{
  const e = makeEnv({ typed: '1', pending: { resume: true } });
  H.eq('resume 态 + 「1」不再被换线拦截误吃', e.sandbox.entry(), 'FELL_THROUGH');
  H.eq('无报错', e.calls.length, 0);
}
{
  const e = makeEnv({ typed: '1' });
  H.eq('无确认态无证据 + 「1」不再被换线拦截误吃', e.sandbox.entry(), 'FELL_THROUGH');
  H.eq('无报错', e.calls.length, 0);
}
{
  const e = makeEnv({ typed: '从第五集换线重写' });
  e.sandbox.entry();
  H.eq('中文数字换线 from=5', e.sandbox.mfRewindPlan && e.sandbox.mfRewindPlan.from, 5);
  H.eq('中文数字换线 to=5', e.sandbox.mfRewindPlan && e.sandbox.mfRewindPlan.to, 5);
  H.ok('调用了 sendMessage', e.calls.includes('sendMessage'));
}
{
  const e = makeEnv({ typed: '从第56集换线重写到第七十四集' });
  e.sandbox.entry();
  H.eq('混合数字区间 from', e.sandbox.mfRewindPlan && e.sandbox.mfRewindPlan.from, 56);
  H.eq('混合数字区间 to', e.sandbox.mfRewindPlan && e.sandbox.mfRewindPlan.to, 74);
}
{
  const e = makeEnv({ typed: '从第五集换线重写，然后继续写，直到完整全部100集剧本正文' });
  const r = e.sandbox.mfParseRewind(e.sandbox.typed, null, false);
  H.eq('中文句 note 清洗', r && r.note, '，然后继续写，直到完整全部100集剧本正文'.replace(/^，/, ''));
}
{
  const e = makeEnv({ typed: '换线重写' });
  e.sandbox.entry();
  H.ok('无集号无证据仍明确停住', e.calls.includes('append:err'));
  H.ok('文案不再误称证据失效', !e.logs.join('').includes('证据可能在加载技能 / 刷新时失效'));
  H.ok('文案给出留空/1/2/3 指引', e.logs.join('').includes('请留空直接点开始按①重写'));
  H.ok('未调用 sendMessage', !e.calls.includes('sendMessage'));
}

H.section('qualityHold 确认分支：① 真的置位重写+续写');
{
  const e = makeEnv({ typed: '' });
  e.sandbox.qualityBranch(QUALITY_PENDING);
  H.eq('mfFixEpisodeTarget', e.sandbox.mfFixEpisodeTarget, 5);
  H.eq('mfQualityFixContinue', e.sandbox.mfQualityFixContinue, true);
  H.ok('提示为重写第5集并续写', e.logs.join('').includes('重写第 5 集并替换'));
  H.ok('调用了 sendMessage', e.calls.includes('sendMessage'));
  H.eq('未启动 maybeAutoContinue（本轮只重写）', e.calls.includes('maybeAutoContinue'), false);
}
{
  const e = makeEnv({ typed: '2' });
  e.sandbox.qualityBranch(QUALITY_PENDING);
  H.eq('② 不置单集重写标记', e.sandbox.mfFixEpisodeTarget, 0);
  H.ok('② 走断点续写 sendMessage', e.calls.includes('sendMessage'));
}
{
  const e = makeEnv({ typed: '3' });
  e.sandbox.qualityBranch(QUALITY_PENDING);
  H.eq('③ 不置单集重写标记', e.sandbox.mfFixEpisodeTarget, 0);
  H.ok('③ 走 maybeAutoContinue', e.calls.includes('maybeAutoContinue'));
}

H.section('v29.45「从第N集开始重写」措辞：有复读证据即按换线重写（用户踩坑回归）');
{
  /* 用户原话：熔断确认卡里输入「从第32集开始重写」，旧口径只认"换线"二字 → 被当成普通续写从第36集写起。
     现在有 loopDet 时应识别为换线重写，from 取指令里的 32、to 取证据区间 35。 */
  const e = makeEnv({ typed: '从第32集开始重写', pending: LOOP_PENDING });
  e.sandbox.entry();
  H.eq('loopHold + 从第32集开始重写 → from=32', e.sandbox.mfRewindPlan && e.sandbox.mfRewindPlan.from, 32);
  H.eq('loopHold + 从第32集开始重写 → to=证据区间', e.sandbox.mfRewindPlan && e.sandbox.mfRewindPlan.to, 74);
  H.ok('走了 sendMessage 而非续写', e.calls.includes('sendMessage') && !e.calls.includes('maybeAutoContinue'));
  H.eq('note 不残留"开始"', e.sandbox.mfRewindPlan && e.sandbox.mfRewindPlan.note, '');
}
{
  /* 变体措辞都认：重新写 / 重写 / 改写 / 中文数字 */
  for (const typed of ['从第55集重写', '从第55集重新写', '从第55集改写', '从第五十五集开始重写']) {
    const r = makeEnv({ typed }).sandbox.mfParseRewind(typed, LOOP_DET, false);
    H.ok('有证据识别换线意图：' + typed, !!(r && r.from === 55));
  }
}
{
  /* 关键防误伤：无复读证据的普通委托里，「从第N集重写到第M集」是定向起点续写，绝不能被当换线吞掉。 */
  for (const typed of ['从第32集开始重写', '从第12集重写到第100集', '从第55集改写']) {
    const r = makeEnv({ typed }).sandbox.mfParseRewind(typed, null, false);
    H.eq('无证据不误伤普通委托：' + typed, r, null);
  }
  const e = makeEnv({ typed: '从第32集开始重写', pending: QUALITY_PENDING });
  H.eq('qualityHold 态不被换线通道吞掉', e.sandbox.entry(), 'FELL_THROUGH');
}
{
  /* mfHasRewindIntent 兜底同源：有证据认、无证据不认 */
  const s = makeEnv({ typed: '' }).sandbox;
  H.ok('hasRewindIntent 有证据认', s.mfHasRewindIntent('从第32集开始重写', false, LOOP_DET));
  H.eq('hasRewindIntent 无证据不认', s.mfHasRewindIntent('从第32集开始重写', false, null), false);
}

H.section('静态护栏');
H.ok('mfParseRewind 有 det 时放宽措辞', /const explicitStart = .*重写\|重做\|改写/.test(html));
H.ok('通用拦截带 qualityHold 守卫', /if\(rwTyped && !rwQHold\)/.test(html));
H.ok('opt1 受 allowOpt1 限定', /const opt1 = !!allowOpt1 &&/.test(html));
H.ok('文案已改正', html.includes('没有可用的检测证据，或指令里没写集号'));
H.ok('mfLoopSpan 支持 missingEnd', /Array\.isArray\(det\.missingEnd\)/.test(html));

H.summary('quality-rewind');
