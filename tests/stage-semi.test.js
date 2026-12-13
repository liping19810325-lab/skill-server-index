/* 半自动阶段②（生图提示词）/ 阶段③（生视频提示词）弹窗链路（v29.26.s6 专项排查）
   ★覆盖：总控台预写指令 → 弹窗自举闸门 → 产物 TXT 载入 → 指令框 → 确认放行 → 加载 Skill。
   用于回答/长期护栏：v29.26.s1 的变量遮蔽是否污染后续两阶段，以及流程、加载内容、Skill 是否被改动。 */
'use strict';
const H = require('./harness');

const DRAMA = '六十八块钱';
const SCRIPT = '《六十八块钱》\n第一集：男主揣着六十八块钱进城\n剧本正文：\n他先在旧货市场支了个摊，三年后有了第一家厂。\n';
const CMD = { 2: '提取全剧的人物、场景、道具的文生图提示词', 3: '把全剧剧本转为分镜生视频提示词' };
const KEY = { 2: 'c', 3: 'b' };
const FILE = {
  2: '项目1剧本《' + DRAMA + '》-总纲剧本正文全套.txt',
  3: '项目1剧本《' + DRAMA + '》-剧本正文.txt'
};

function env(stage, stageFile) {
  const seed = {
    ['mf_auto_pending_' + stage]: JSON.stringify({
      runId: 'R' + stage, step: stage, skillKey: KEY[stage], cmd: CMD[stage],
      material: SCRIPT, materialKind: 'script', materialDrama: DRAMA, ts: Date.now()
    }),
    'mf_stage_artifacts': JSON.stringify({
      ['R' + stage]: [{ kind: 'script', stage: 1, text: SCRIPT, ts: Date.now() - 1000, drama: DRAMA }]
    })
  };
  const q = '?mfStage=' + stage + '&mfRun=R' + stage + '&mfCompute=local&mfnew=1'
    + '&mfDrama=' + encodeURIComponent(DRAMA);
  return H.makeStageEnv(q, 'api', { seedStore: seed, stageFile });
}

for (const stage of [2, 3]) {
  H.section('阶段' + stage + '（' + (stage === 2 ? '生图提示词' : '生视频提示词') + '）半自动弹窗全链路');
  const e = env(stage);
  const doc = e.sandbox.document;
  const skills = [];
  /* 放行链路所需的原网页桩：loadSkill 的调用发生在 fireGenerate 的同步段，可立即断言 */
  e.sandbox.mfInputVal = () => e.sandbox.userInput.value;
  e.sandbox.loadSkill = k => { skills.push(k); return Promise.resolve(); };
  e.sandbox.selectedStylePresets = () => [1];

  H.eq('自举闸门显示本阶段指令', doc.getElementById('mfGateCmd').textContent, CMD[stage]);
  H.eq('★指令框写入本阶段指令（非档位串）', e.input(), CMD[stage]);
  H.ok('指令框不是档位串', ['local', 'api', 'manflow'].indexOf(e.input()) < 0);
  H.eq('档位纠正为 local', e.mode, 'local');
  H.eq('SSOT=local', e.ssot(), 'local');

  /* 加载内容：attachTxt 把产物写进原网页 fileStore（桩里 eval 赋值可见） */
  const fs0 = (e.sandbox.fileStore || [])[0] || {};
  H.eq('产物 TXT 文件名', fs0.name, FILE[stage]);
  /* 阶段③按 scriptOnly 只取「剧本正文」之后的部分，标题/剧名应被裁掉（v29.13 设计） */
  H.eq('产物 TXT 内容是否含剧名（阶段③裁掉）', String(fs0.content || '').indexOf(DRAMA) >= 0, stage === 2);
  H.ok('产物 TXT 内容非空', String(fs0.content || '').length > 0);
  H.eq('阶段' + stage + '载入内容', String(fs0.content || ''),
    stage === 2 ? SCRIPT : SCRIPT.slice(SCRIPT.indexOf('剧本正文')).trim());
  H.ok('闸门面板显示已载入文件', doc.getElementById('mfGateFile').textContent.indexOf(FILE[stage]) >= 0);
  H.eq('画风要求（阶段②才需要）', doc.getElementById('mfGateStyle').style.display, stage === 2 ? '' : 'none');
  H.eq('跳过画风按钮（阶段②才显示）', doc.getElementById('mfGateSkip').style.display, stage === 2 ? '' : 'none');

  /* 幂等总闸：重复 start 不重复弹窗、不覆盖指令框 */
  e.msg({ __mfStage: 1, from: 'bus', type: 'start', stage: stage, skillKey: KEY[stage], cmd: CMD[stage] });
  H.eq('重复 start 后指令框不变', e.input(), CMD[stage]);

  /* 点确认 → releaseGate → fireGenerate：Skill key 必须正确 */
  doc.getElementById('mfGateGo').onclick();
  H.eq('放行时加载正确 Skill', skills[0], KEY[stage]);
  H.eq('Skill 只加载一次', skills.length, 1);
}
H.summary('stage-semi');
