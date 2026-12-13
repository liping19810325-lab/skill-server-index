/* 自动化弹窗算力档位闭环（mf-stage.js 整文件桩）—— v29.26.s1
   ★核心：总控台选 local、创作台上次停 api，且 boot 时页面未就绪，也必须纠正为 local。 */
'use strict';
const H = require('./harness');
const cmd = (type, extra) => Object.assign({ __mfStage: 1, from: 'bus', type }, extra || {});
const userReports = e => e.signals.filter(s => s.type === 'compute' && s.reason === 'user');

H.section('A. 总控台 local / 创作台 api / boot 未落地（历史锁死路径）');
const a = H.makeStageEnv('?mfStage=1&mfRun=R1&mfCompute=local&mfnew=1', 'api', { pageReady: false });
H.eq('boot 未落地时页面仍为 api', a.mode, 'api');
H.eq('boot applyMode 已回写 SSOT=local', a.ssot(), 'local');
a.setReady(true); a.clear();
a.msg(cmd('start', { skillKey: 'a', cmd: '写剧本' }));
H.eq('★prepareInstruction 纠正为 local', a.mode, 'local');
H.eq('start 期间无 reason:user 误报', userReports(a).length, 0);
a.tick();
H.eq('自身应用档位后轮询不重复上报', userReports(a).length, 0);

H.section('B. 用户在弹窗手动切档 → 不被总控台旧档位拉回');
a.clear(); a.setMode('api'); a.tick();
H.eq('上报 reason:user 一条', userReports(a).length, 1);
H.eq('上报档位=api', userReports(a)[0] && userReports(a)[0].mode, 'api');
H.eq('SSOT 回写api', a.ssot(), 'api');
a.clear(); a.msg(cmd('start', { skillKey: 'a', cmd: '写剧本' }));
H.eq('★用户手动切档受保护', a.mode, 'api');

H.section('C. 总控台广播 → 清覆盖标记、以总控台为准');
a.msg(cmd('compute', { mode: 'api' }));
H.eq('广播后 api', a.mode, 'api');
a.msg(cmd('compute', { mode: 'local' }));
H.eq('总控台主动切 local 生效', a.mode, 'local');
H.eq('SSOT=local', a.ssot(), 'local');
a.clear(); a.msg(cmd('start', { skillKey: 'a', cmd: '写剧本' }));
H.eq('★start 保持 local', a.mode, 'local');

H.section('D. manflow 占位档不污染 SSOT');
a.msg(cmd('compute', { mode: 'manflow' }));
H.eq('应用 manflow', a.mode, 'manflow');
H.eq('SSOT 仍为 local', a.ssot(), 'local');

H.section('E. 手动网页零影响');
const m = H.makeStageEnv('?foo=1', 'api');
H.eq('未激活 __MF_STAGE_UI__', m.sandbox.__MF_STAGE_UI__, undefined);
H.eq('未注册 message 监听', (m.listeners.message || []).length, 0);
H.eq('手动页档位不变', m.mode, 'api');
H.eq('SSOT 未被手动页改写', m.store['mf_console_compute_hint'], undefined);

H.section('F. 无下发档位、基线未建立 → 首次按 init 上报');
const f = H.makeStageEnv('?mfStage=2&mfRun=R2', '', { pageReady: false });
f.clear(); f.setReady(true); f.setMode('local'); f.tick();
H.eq('无基线时不上报 user', userReports(f).length, 0);
H.eq('以 init 上报', f.signals.filter(s => s.type === 'compute' && s.reason === 'init').length, 1);

H.section('G. 消息来源字段与阶段不变量');
const g = H.makeStageEnv('?mfStage=3&mfRun=R3&mfCompute=api', 'api');
g.clear(); g.setMode('local'); g.tick();
H.eq('上报带 runId', userReports(g)[0] && userReports(g)[0].runId, 'R3');
H.eq('上报带 stage', userReports(g)[0] && userReports(g)[0].stage, 3);
H.eq('上报带 page', userReports(g)[0] && userReports(g)[0].page, 'creative');

H.section('H. SSOT 事件来源语义（system / user 不混淆）');
const h = H.makeStageEnv('?mfStage=1&mfRun=R4&mfCompute=api', 'api');
const srcs = [];
(h.listeners['mfComputeModeChanged'] || (h.listeners['mfComputeModeChanged'] = []))
  .push(e => srcs.push(e.detail.source));
h.msg(cmd('compute', { mode: 'local' }));   /* 总控台广播 → applyMode → system */
H.eq('程序化应用派发 system', srcs[0], 'system');
h.setMode('api'); h.tick();                 /* 用户手动切档 → user */
H.eq('用户切档派发 user', srcs[1], 'user');
H.eq('SSOT 最终值=api', h.ssot(), 'api');

H.section('I. 指令框内容不被档位串污染（v29.26.s6 回归）');
const PROMPT = '我要做一部红果漫剧：男主六十八块钱起步闯出亿万身家，第一集180秒，第2-100集每集90秒';
const i1 = H.makeStageEnv('?mfStage=1&mfRun=R9&mfCompute=local&mfnew=1', 'api', { pageReady: false });
i1.setReady(true); i1.clear();
i1.msg(cmd('start', { skillKey: 'a', cmd: PROMPT }));
H.eq('★总控台提示词完整写入指令框', i1.input(), PROMPT);
H.eq('档位仍正确纠正为 local', i1.mode, 'local');
H.ok('指令框不是档位串 local/api/manflow', ['local', 'api', 'manflow'].indexOf(i1.input()) < 0);
H.eq('闸门面板显示原指令', i1.sandbox.document.getElementById('mfGateCmd').textContent, PROMPT);
const i2 = H.makeStageEnv('?mfStage=1&mfRun=R10&mfCompute=api&mfnew=1', 'local');
i2.msg(cmd('start', { skillKey: 'a', cmd: PROMPT }));
H.eq('api 档位下指令仍完整', i2.input(), PROMPT);
H.eq('api 档位纠正仍生效', i2.mode, 'api');

const stageSrc = H.file('mf-stage.js');
const prepBody = H.braceBlock(stageSrc, stageSrc.indexOf('{', stageSrc.indexOf('function prepareInstruction(')));
H.eq('prepareInstruction 内 var want 只声明一次', (prepBody.match(/var want\s*=/g) || []).length, 1);
H.ok('指令框写入使用指令变量 want', prepBody.indexOf('JSON.stringify(want)') >= 0);
H.ok('档位变量独立命名 targetMode', prepBody.indexOf('var targetMode') >= 0);
H.ok('档位纠正不再复用 want', prepBody.indexOf('var want = userOverrideMode') < 0);
H.summary('stage-compute');
