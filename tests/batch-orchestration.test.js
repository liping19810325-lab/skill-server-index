/* v29.29：全剧分批编排回归（手动 + 自动化共用链路）
   --------------------------------------------------
   真实加载 mf-batch.js，并从 index.html / mf-stage.js 抽取钩子代码在 vm 沙箱执行；
   覆盖：台账机械扫描、双侧预算、批次计划、交付标记解析、产物合并去重、
   完整性校验、状态机接力、手动自动两条入口、真实 100 集剧本文档（若存在）。 */
'use strict';
const fs = require('fs');
const vm = require('vm');
const H = require('./harness');
const B = require('../mf-batch.js');
const html = H.file('index.html');
const stageJs = H.file('mf-stage.js');

function fnSrc(name, src) {
  const s = src || html;
  const i = s.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('找不到函数 ' + name);
  return s.slice(i, s.indexOf('{', i)) + H.braceBlock(s, s.indexOf('{', i));
}
function script(n, a, b) {
  if (n < 0 || b < 0 || b <= n) throw new Error('抽取失败');
  return a.slice(n, b);
}
/* 合成全剧稿：12 集、每集 3 场、人物/地点/道具可枚举 */
function synthetic(eps) {
  let s = '【大纲与设定】\n剧本正文：\n';
  for (let i = 1; i <= eps; i++) {
    s += `《魔都往事》第${i}集：标题${i}\n`;
    for (let j = 1; j <= 3; j++) {
      s += `${i}-${j} 地点${i}_${j}·清晨·内景\n人物：刘大东、人物${i}号\n`
        + `【场景设计】：地点${i}_${j}的空间描述。\n`
        + `【道具设计】：道具${i}_${j}——材质描述；铜钥匙——旧铜色。\n`
        + `△ 刘大东拿起道具${i}_${j}。\n刘大东（低声）：这是第${i}集。\n`;
    }
    s += `【第${i}集完】\n\n`;
  }
  return s;
}
const DOC = synthetic(12);
const REAL = '/Users/yipingli/Documents/魔都往事-漫剧剧本_2026-12-18-07-28-13.txt';
const hasReal = fs.existsSync(REAL);
const realText = hasReal ? fs.readFileSync(REAL, 'utf8') : '';

H.section('切集与机械台账（分母必须是确定性的）');
{
  const e = B.splitEpisodes(DOC);
  H.eq('集数', e.length, 12);
  H.eq('首集', e[0].n, 1);
  H.eq('末集', e[11].n, 12);
  H.ok('每集独立正文', e[5].text.indexOf('《魔都往事》第6集：') === 0 && e[5].text.indexOf('第5集') < 0);
  const L = B.scanLedger(DOC);
  H.eq('唯一地点', L.scenes.length, 36);
  H.eq('人物称呼', L.characters.length, 13);
  H.eq('可识别道具', L.props.length, 37);
  H.eq('场景设计块', L.sceneBlocks.length, 36);
  H.eq('场次头', L.episodes.length, 12);
  const A = B.assetLedger(DOC, 'c');
  H.eq('c 五类', A.kinds.join(','), '人物,四视图,场景,大远景,道具');
  H.eq('c 台账合计', A.total, 13 + 13 + 36 + 36 + 37);
  H.eq('人物总数', A.totals['人物'], 13);
  H.eq('四视图与人物等数', A.totals['四视图'], A.totals['人物']);
  H.eq('大远景与场景等数', A.totals['大远景'], A.totals['场景']);
  const E = B.assetLedger(DOC, 'e');
  H.eq('e 无四视图', E.kinds.indexOf('四视图'), -1);
  H.eq('e 台账合计', E.total, 122);
  H.ok('每条资产带来源', A.items.every(x => !!x.src && Array.isArray(x.episodes)));
}

H.section('动态预算：输入侧与输出侧同时不越界');
{
  H.eq('ctx 足够时取模型上限', B.dynamicBudget({ ctxLimit: 131072, promptTokens: 40000, maxOutput: 32768, reserve: 6048 }), 32768);
  H.eq('ctx 紧时按剩余额度收缩', B.dynamicBudget({ ctxLimit: 65536, promptTokens: 50000, maxOutput: 32768, reserve: 2048 }), 13488);
  H.eq('下限 1024', B.dynamicBudget({ ctxLimit: 8192, promptTokens: 100000, maxOutput: 32768, reserve: 2048 }), 1024);
  H.ok('粗估 token 单调', B.estTokens('abc') < B.estTokens('abcdef'));
  H.eq('空文本', B.estTokens(''), 0);
}

H.section('批次计划：asset / group 两种模式');
{
  const p2 = B.plan({ stage: 2, text: DOC, budget: 8192, ctxLimit: 65536, overheadTokens: 8000, skillKey: 'c' });
  H.eq('asset 模式', p2.mode, 'asset');
  H.eq('asset 台账单位', p2.totalUnits, B.assetLedger(DOC, 'c').total);
  H.eq('批次覆盖全部资产', p2.batches.reduce((a, b) => a + b.items.length, 0), p2.totalUnits);
  H.ok('批次编号连续', p2.batches.every((b, i) => b.i === i + 1));
  H.ok('每批 estTokens 不超 ctx', p2.batches.every(b => b.estTokens <= 65536));
  H.ok('每批 maxTokens 不大于全局预算', p2.batches.every(b => b.maxTokens <= 8192));
  H.ok('每批素材受额度约束', p2.batches.every(b => b.material.length <= Math.max(1500, p2.materialChars) + 8));
  H.ok('每批指令写明台账分母', p2.batches.every(b => /全剧台账各类总数/.test(b.directive)));
  H.ok('每批清单含分母写法', p2.batches.every(b => /本批清单/.test(b.directive) && /\d+\/\d+/.test(b.material)));
  H.ok('素材限长生效', p2.batches.every(b => b.material.length <= Math.max(1500, p2.materialChars) + 8));

  const p3 = B.plan({ stage: 3, text: DOC, budget: 8192, ctxLimit: 65536, overheadTokens: 8000, skillKey: 'b' });
  H.eq('group 模式', p3.mode, 'group');
  H.eq('group 覆盖全部集', p3.batches.reduce((a, b) => a + b.episodes.length, 0), 12);
  H.ok('每批集号连续不重叠', p3.batches.every((b, i) => i === 0 || b.from === p3.batches[i - 1].to + 1));
  H.ok('每批 estTokens 不超 ctx', p3.batches.every(b => b.estTokens <= 65536));
  H.ok('指令写明集数≠组数', p3.batches.every(b => /集数 ≠ 组数/.test(b.directive)));

  const small = B.plan({ stage: 2, text: DOC, budget: 4096, ctxLimit: 16384, overheadTokens: 4000 });
  const big = B.plan({ stage: 2, text: DOC, budget: 65536, ctxLimit: 1048576, overheadTokens: 40000 });
  H.ok('小上下文自动增批', small.batches.length > big.batches.length);
  H.ok('小上下文每批更窄', small.perBatch < big.perBatch);
  H.eq('预算来源保留', big.budget, 65536);
  H.eq('ctx 来源保留', big.ctxLimit, 1048576);
}

H.section('交付标记解析（诊断用，不作进度权威）');
{
  const m = B.parseDeliveryMark('▌场景 04/08\n...\n【本批交付：人物 1–5 / 共 5；场景 1–4 / 共 8；剩余场景 5–8、大远景 5–8、道具 1–6 未交付】');
  H.ok('识别标记', !!m);
  H.eq('人物分母', m.kinds['人物'].total, 5);
  H.eq('场景分母', m.kinds['场景'].total, 8);
  H.eq('场景已交付到', m.kinds['场景'].to, 4);
  H.eq('未交付标记', m.hasPending, true);
  H.eq('无追问字样', m.forbidden, false);
  const g = B.parseDeliveryMark('【本批交付：第 3 集 组 5–9 / 全片第 12–16 组；共 90 组；剩余第 17–90 组未交付】');
  H.eq('组级集号', g.episode, 3);
  H.eq('组总数', g.totalGroups, 90);
  H.eq('无标记返回 null', B.parseDeliveryMark('普通正文'), null);
  H.eq('待续字样被抓出', B.parseDeliveryMark('【本批交付：待续，是否继续】').forbidden, true);
}

H.section('产物合并去重与完整性校验');
{
  const A = B.assetLedger(DOC, 'c');
  const parts = [];
  for (let i = 0; i < A.items.length; i += 20) {
    parts.push(A.items.slice(i, i + 20).map(x =>
      `▌${x.kind} ${String(x.seq).padStart(2, '0')}/${String(A.totals[x.kind]).padStart(2, '0')} ｜ ${x.name}\nscene: 场景\nsubject: 主体\ndetails: 细节\nconstraints: 约束\n生成参数：--ar 16:9\n参考图：无`).join('\n\n'));
  }
  const M = B.mergeArtifacts(parts, 'asset');
  H.eq('合并条数等于台账', M.total, A.total);
  H.eq('无重复', M.dropped, 0);
  H.ok('按类型与序号排序', M.blocks[0].seq === 1);
  const cov = B.checkCoverage({ mode: 'asset', ledger: { totals: A.totals, total: A.total } }, M);
  H.eq('覆盖校验通过', cov.ok, true);
  H.eq('实得', cov.got, A.total);
  H.eq('应有', cov.want, A.total);
  /* 缺条 / 重复 / 断号 / 交付标记噪声 */
  const miss = B.mergeArtifacts(parts.slice(0, parts.length - 1), 'asset');
  const cov2 = B.checkCoverage({ mode: 'asset', ledger: { totals: A.totals, total: A.total } }, miss);
  H.eq('缺条被判不通过', cov2.ok, false);
  H.ok('缺条给明类别', cov2.missing.length > 0);
  const dup = B.mergeArtifacts([parts[0], parts[0]], 'asset');
  H.eq('重复被丢弃', dup.dropped, parts[0].split('▌').length - 1);
  const noise = B.mergeArtifacts(['🔄 提示行\n' + parts[0] + '\n【本批交付：场景 1–4 / 共 8；剩余 5–8 未交付】'], 'asset');
  H.ok('噪声与交付标记不进产物', noise.text.indexOf('【本批交付') < 0 && noise.text.indexOf('🔄') < 0);
  const brok = B.mergeArtifacts(['▌人物 01/13 ｜ A\nscene: x', '▌人物 03/13 ｜ C\nscene: y'], 'asset');
  H.ok('序号断裂被检出', B.checkCoverage({ mode: 'asset', ledger: { totals: { '人物': 13 }, total: 13 } }, brok).broken.length > 0);
  /* v29.29 实测修复：group 标记行「组 12/396」的分母不能被当成序号 */
  const G = B.mergeArtifacts(['【组 1/396｜第1集 场1 镜1】\n提示词：A', '【组 12/396｜第3集 场2 镜4】\n提示词：B'], 'group');
  H.eq('group 合并块数', G.total, 2);
  H.eq('group 第1块序号', G.blocks[0].seq, 1);
  H.eq('group 第2块序号=12', G.blocks[1].seq, 12);
  H.eq('group 分母保留', G.blocks[1].total, 396);
  const gseq = B.mergeArtifacts([Array.from({ length: 20 }, (_, i) => `【组 ${i + 1}/20｜第1集】\n提示词：x`).join('\n\n')], 'group');
  H.ok('group 序号连续', gseq.blocks.every((b, i) => b.seq === i + 1));
}

H.section('状态机：确定性游标接力（不信模型自报）');
{
  B.reset();
  H.eq('初始未编排', B.active(), false);
  const p = B.begin({ stage: 2, text: DOC, budget: 8192, ctxLimit: 65536, overheadTokens: 8000, skillKey: 'c' });
  H.eq('已编排', B.active(), true);
  H.eq('游标起始', B.progress().cursor, 0);
  H.eq('批数', B.progress().total, p.batches.length);
  H.ok('有本批指令', B.directive().indexOf('本批清单') >= 0 || B.directive().indexOf('全剧分批交付') >= 0);
  H.ok('本批素材受额度约束', B.materialFor().length <= Math.max(1500, p.materialChars) + 8);
  const total = p.batches.length;
  let n = 0;
  while (B.shouldContinue()) {
    const cur = B.current();
    const text = cur.items.map(x =>
      `▌${x.kind} ${String(x.seq).padStart(2, '0')}/${String(cur.totals[x.kind]).padStart(2, '0')} ｜ ${x.name}\nscene: 场景\nsubject: 主体\ndetails: 细节\nconstraints: 约束\n生成参数：--ar 16:9\n参考图：无`).join('\n\n');
    B.advance(text);
    n++;
    if (n > 300) throw new Error('接力未收敛');
  }
  H.eq('跑完所有批次', n, total);
  H.eq('游标到末', B.progress().cursor, total);
  H.eq('不再接力', B.shouldContinue(), false);
  const C = B.coverage();
  H.eq('合并覆盖通过', C.ok, true);
  H.eq('合并产物条数', C.got, p.totalUnits);
  H.ok('合并正文非空', B.merged().text.length > 1000);
  B.reset();
  H.eq('reset 后清空', B.active(), false);
}

H.section('漏项自动补齐批次（真实模型会少出条目）');
{
  B.reset();
  const p = B.begin({ stage: 2, text: DOC, budget: 8192, ctxLimit: 65536, overheadTokens: 8000, skillKey: 'c' });
  const A = B.assetLedger(DOC, 'c');
  /* 模拟：每批都忠实出词，但故意漏掉全台账里的 3 条 */
  const skip = new Set([A.items[3], A.items[20], A.items[40]].map(x => x.kind + ':' + x.seq));
  const emit = b => b.items.filter(x => b.repair || !skip.has(x.kind + ':' + x.seq)).map(x =>
    `▌${x.kind} ${String(x.seq).padStart(2, '0')}/${String(b.totals[x.kind]).padStart(2, '0')} ｜ ${x.name}\nscene: s\nsubject: j\ndetails: d\nconstraints: c\n生成参数：--ar 16:9\n参考图：无`).join('\n\n');
  let guard = 0;
  while (B.shouldContinue()) { B.advance(emit(B.current())); if (++guard > 400) throw new Error('未收敛'); }
  const cov0 = B.coverage();
  H.eq('漏 3 条被闸门拦下', cov0.ok, false);
  H.eq('定位到 3 个具体条目', B.missingItems().length, 3);
  H.ok('缺失条目带类型/序号/名称', B.missingItems().every(x => x.kind && x.seq && x.name));
  const fixed = B.appendRepair(B.missingItems());
  H.ok('追加补齐批', !!fixed);
  H.eq('补齐批标记', fixed.repair, true);
  H.eq('补齐批轮次', fixed.repairRound, 1);
  H.ok('补齐批只带缺失条目', fixed.items.length === 3);
  H.ok('补齐批指令写明缺失清单', /缺失清单/.test(fixed.directive));
  H.ok('补齐批不超 ctx', fixed.estTokens <= 65536);
  H.eq('接力重新可用', B.shouldContinue(), true);
  B.advance(emit(fixed));
  const cov1 = B.coverage();
  H.eq('补齐后覆盖通过', cov1.ok, true);
  H.eq('补齐后实得=台账', cov1.got, p.totalUnits);
  H.eq('无重复丢弃', cov1.dropped, 0);
  /* 上限 3 轮 */
  B.appendRepair(B.missingItems().length ? B.missingItems() : A.items.slice(0, 1));
  B.appendRepair(A.items.slice(0, 1));
  B.appendRepair(A.items.slice(0, 1));
  H.eq('补齐轮次上限 3', B.appendRepair(A.items.slice(0, 1)), null);
  B.reset();
}

H.section('创作台钩子：手动上传自动启用（沙箱抽取真实代码）');
{
  const src = fnSrc('mfBatchAutoBegin');
  const run = (opt) => {
    const logs = [];
    /* ★ v29.31：不再注入 isDailyChat 全局。真实浏览器里它只是 sendMessage 内的 const，
       mfBatchAutoBegin 必须靠传参拿到；若函数体里还把它当自由变量，这里会直接抛
       ReferenceError —— 正是上一版本测试假绿、线上半自动却崩掉的根因。 */
    const box = { console, Math, JSON, String, Number, Array, Object, RegExp, Date, parseInt,
      currentSkillKey: opt.key,
      IMAGE_SKILL_KEYS: ['c', 'e'], tokenAutoEnabled: () => true,
      maxTokenInput: { value: '131072' }, location: { search: '' }, URLSearchParams,
      window: { mfBatch: opt.batch, mfComputeBudget: () => 32768 },
      append: t => logs.push(String(t)) };
    vm.createContext(box);
    vm.runInContext(src + '\n' + fnSrc('mfBatchConfig'), box);
    return { got: box.mfBatchAutoBegin(opt.files, !!opt.daily), logs, cfg: box.mfBatchConfig() };
  };
  const B2 = Object.assign({}, B, { begin: (o) => { boxLast = o; return B.plan(o); },
    active: () => false, progress: () => ({ total: 3 }) });
  let boxLast = null;
  let resetCount = 0;
  const r1 = run({ key: 'c', files: [{ name: '全剧.txt', content: DOC + 'x'.repeat(70000) }], batch: B2 });
  H.eq('大稿件启用', r1.got, true);
  H.eq('启用时 stage=2', boxLast.stage, 2);
  H.eq('启用时带 skillKey', boxLast.skillKey, 'c');
  H.eq('预算默认 32768', boxLast.budget, 32768);
  H.ok('给出可见提示', r1.logs.some(t => /已启用分批编排/.test(t)));
  H.ok('批次提示不出现 undefined 批', !r1.logs.some(t => /undefined\s*批/.test(t)));
  H.ok('批次提示含真实批数', r1.logs.some(t => new RegExp(B.plan({ stage: 2, text: DOC + 'x'.repeat(70000), skillKey: 'c' }).batches.length + ' 批').test(t)));
  const r2 = run({ key: 'b', files: [{ name: '全剧.txt', content: DOC + 'x'.repeat(70000) }], batch: B2 });
  H.eq('分镜技能启用', r2.got, true);
  H.eq('分镜 stage=3', boxLast.stage, 3);
  const r3 = run({ key: 'a', files: [{ name: 'x', content: 'x'.repeat(70000) }], batch: B2 });
  H.eq('剧本技能不启用', r3.got, false);
  const r4 = run({ key: 'c', files: [{ name: 'x', content: '短稿' }], batch: B2 });
  H.eq('短稿不启用', r4.got, false);
  const r5 = run({ key: 'c', daily: true, files: [{ name: 'x', content: 'x'.repeat(70000) }], batch: B2 });
  H.eq('日常聊天不启用', r5.got, false);
  const r6 = run({ key: 'c', files: [{ name: 'x', content: 'x'.repeat(70000) }],
    batch: Object.assign({}, B2, { active: () => true,
      progress: () => ({ stage: 2, skillKey: 'c', total: 3 }), shouldContinue: () => true }) });
  H.eq('同阶段同技能的活动计划不重复启用', r6.got, false);
  const big = [{ name: 'x', content: 'x'.repeat(70000) }];
  const r7 = run({ key: 'b', files: big,
    batch: Object.assign({}, B2, { active: () => true,
      progress: () => ({ stage: 2, skillKey: 'c', total: 3 }), shouldContinue: () => true,
      reset: () => { resetCount++; } }) });
  H.eq('换技能时重建计划', r7.got, true);
  H.eq('换技能先清旧计划', resetCount, 1);
  H.eq('换技能后 stage=3', boxLast.stage, 3);
  H.eq('mfBatchConfig 预算', r1.cfg.budget, 32768);
  H.eq('mfBatchConfig 默认 ctx', r1.cfg.ctxLimit, 131072);
  H.eq('mfBatchConfig 技能开销', r1.cfg.overheadTokens, 40000);
}

H.section('创作台钩子：素材注入只带本批 + 批次指令在所有强指令之后');
{
  const marker = '    const attachedFiles = fileStore.filter(x => x.checked);';
  const start = html.indexOf(marker);
  const end = html.indexOf('    if (userCmd) combinedContent', start);
  const injectSrc = script(start, html, end);
  /* 批次指令注入点单独抽一行（避免定长截断造成半截语法） */
  const dline = (html.match(/^    if \(mfBatchOn\) combinedContent \+= .*$/m) || [])[0];
  if (!dline) throw new Error('找不到批次指令注入行');
  const run = (opt) => {
    const box = { console, String, Array, Object, isDailyChat: false,
      fileStore: [{ checked: true, name: '全剧.txt', content: opt.full }],
      mfBatchAutoBegin: () => false,
      window: { mfBatch: { active: () => true, current: () => ({ material: opt.material, directive: opt.directive }),
        materialFor: () => opt.material, directive: () => opt.directive } } };
    vm.createContext(box);
    vm.runInContext('function go(){' + injectSrc + '\nglobalThis.__cc = combinedContent;\nreturn combinedContent;}\n'
      + 'function tail(){var combinedContent = globalThis.__cc; var mfBatchOn = true;\n' + dline + '\nreturn combinedContent;}', box);
    return { head: box.go(), tail: box.tail() };
  };
  const r = run({ full: 'FULL_SCRIPT_MARKER'.repeat(100), material: 'BATCH_MATERIAL', directive: 'BATCH_DIRECTIVE' });
  H.ok('注入本批素材', r.head.indexOf('BATCH_MATERIAL') >= 0);
  H.ok('不注入全剧全文', r.head.indexOf('FULL_SCRIPT_MARKER') < 0);
  H.ok('标注本批切片', r.head.indexOf('（本批切片）') >= 0);
  H.ok('批次指令追加在后', r.tail.indexOf('BATCH_DIRECTIVE') >= 0);
}

H.section('创作台钩子：输出预算优先本批动态预算并显式告知接管');
{
  const start = html.indexOf('    if(typeof window.mfComputeBudget==="function" || (window.mfBatch && window.mfBatch.active())){');
  const end = html.indexOf('    try {\n        const mfPost', start);
  const src = script(start, html, end);
  const run = (cur) => {
    const logs = [];
    const box = { console, Math, Number, String,
      window: { mfBatch: { active: () => !!cur, current: () => cur }, mfComputeBudget: () => 32768 },
      bodyObj: {}, append: t => logs.push(String(t)) };
    vm.createContext(box);
    vm.runInContext('function go(){' + src + '\n}', box);
    box.go();
    return { body: box.bodyObj, logs };
  };
  const a = run({ i: 7, maxTokens: 24576 });
  H.eq('用本批动态预算', a.body.max_tokens, 24576);
  H.ok('提示接管语义', a.logs.some(t => /自适应/.test(t) && /不生效/.test(t)));
  const b = run({ i: 2, maxTokens: 99999 });
  H.eq('不超自动化上限', b.body.max_tokens, 32768);
  const c = run(null);
  H.eq('无计划时退回全局预算', c.body.max_tokens, 32768);
}

H.section('自动化钩子：watchGeneration 分批未完不弹完成卡');
{
  const start = stageJs.indexOf('      var batchBusy = false, batchPr = null;');
  const end = stageJs.indexOf('      if (!generating && text.trim() && !doneSent) {', start);
  const src = script(start, stageJs, end);
  const run = (busy) => {
    const box = { console, JSON, String, Math,
      callPage: e => vm.runInContext(e, box),
      window: { mfBatch: { active: () => true, shouldContinue: () => busy,
        progress: () => ({ cursor: 4, total: 22 }) } },
      hint: () => {}, doneSent: false, generating: false, text: 'some' };
    vm.createContext(box);
    vm.runInContext('function go(){' + src + '\nreturn "REACHED_DONE";}', box);
    return box.go();
  };
  H.eq('批次进行中不判完成', run(true) === undefined, true);
  H.eq('批次跑完可判完成', run(false), 'REACHED_DONE');
}

H.section('自动化钩子：prepareAndRun 显式启用编排且沿用同一份全剧稿');
{
  const start = stageJs.indexOf('    /* ★ v29.29 自动化路径：显式启用全剧分批编排');
  const end = stageJs.indexOf('    /* ★ v29.28：素材已是全剧合并稿', start);
  const src = script(start, stageJs, end);
  let begun = null;
  const box = { console, Math, JSON, String, Number, Object,
    window: { mfBatch: { begin: o => { begun = o; return B.plan(o); } } },
    cv: { count: 12 }, stage: 2, skillKey: 'c', payload: DOC,
    callPage: () => ({ budget: 32768, ctxLimit: 131072, overheadTokens: 40000 }),
    hint: () => {} };
  /* 把局部变量改成沙箱全局，便于注入 */
  const fixed = src.replace(/var cv = scriptCoverage\(payload\);/, '').replace(/attachTxt\(fileName, payload\);/, '');
  vm.createContext(box);
  vm.runInContext('var cv={count:12},stage=2,skillKey="c",payload=' + JSON.stringify(DOC) + ';\nfunction go(){' + fixed + '\n}', box);
  box.go();
  H.ok('自动化调用 begin', !!begun);
  H.eq('自动化 stage', begun.stage, 2);
  H.eq('自动化 skillKey', begun.skillKey, 'c');
  H.eq('自动化文本是全剧稿', begun.text, DOC);
  H.eq('自动化预算来自 mfBatchConfig', begun.budget, 32768);
  H.eq('编排批数', B.plan(begun).batches.length > 0, true);
}

H.section('真实 100 集剧本文档：阶段②③能否排满全剧');
if (hasReal) {
  const L = B.scanLedger(realText);
  H.eq('真实集数', L.episodes.length, 99);
  H.ok('真实人物规模', L.characters.length >= 60);
  H.ok('真实地点规模', L.scenes.length >= 50);
  H.ok('真实道具规模', L.props.length >= 200);
  const p2 = B.plan({ stage: 2, text: realText, budget: 32768, ctxLimit: 131072, overheadTokens: 40000, skillKey: 'c' });
  H.eq('阶段②覆盖全部资产', p2.batches.reduce((a, b) => a + b.items.length, 0), p2.totalUnits);
  H.ok('阶段②批次数合理(>=10)', p2.batches.length >= 10);
  H.ok('阶段②每批不超 ctx', p2.batches.every(b => b.estTokens <= 131072));
  H.ok('阶段②每批素材远小于全剧稿', p2.batches.every(b => b.material.length < realText.length / 5));
  H.eq('阶段②五类台账齐全', Object.keys(p2.ledger.totals).length, 5);
  H.eq('阶段②四视图=人物', p2.ledger.totals['四视图'], p2.ledger.totals['人物']);
  H.eq('阶段②大远景=场景', p2.ledger.totals['大远景'], p2.ledger.totals['场景']);
  const p3 = B.plan({ stage: 3, text: realText, budget: 32768, ctxLimit: 131072, overheadTokens: 40000, skillKey: 'b' });
  H.eq('阶段③覆盖全部集', p3.batches.reduce((a, b) => a + b.episodes.length, 0), L.episodes.length);
  H.ok('阶段③每批不超 ctx', p3.batches.every(b => b.estTokens <= 131072));
  H.ok('阶段③集号连续', p3.batches.every((b, i) => i === 0 || b.from === p3.batches[i - 1].to + 1));
  H.ok('阶段③每批素材不是全剧稿', p3.batches.every(b => b.material.length < realText.length / 5));
  console.log(`  · 真实稿 ${realText.length} 字 / ${L.episodes.length} 集；人物 ${L.characters.length}、地点 ${L.scenes.length}、道具 ${L.props.length}`);
  console.log(`  · 阶段② ${p2.totalUnits} 条资产 → ${p2.batches.length} 批；阶段③ ${p3.totalUnits} 集 → ${p3.batches.length} 批`);
} else {
  console.log('  · 真实剧本文档不在本机，跳过真实稿专项（合成稿用例已全绿）');
}

H.section('v29.30 刷新续跑：状态持久化含已交付产物（150 集压力测试暴露）');
{
  const path = require.resolve('../mf-batch.js');
  let store = {}, quota = 5 * 1024 * 1024, bytes = 0;
  global.localStorage = {
    setItem(k, v) { const b = Buffer.byteLength(String(v), 'utf16le'); if (b > quota) throw new Error('QuotaExceededError'); store[k] = String(v); bytes = b; },
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    removeItem(k) { delete store[k]; }
  };
  const fresh = () => { delete require.cache[path]; return require('../mf-batch.js'); };
  const emit = b => b.items.map(x => `▌${x.kind} ${String(x.seq).padStart(2, '0')}/${String(b.totals[x.kind]).padStart(2, '0')} ｜ ${x.name}\nscene: s\nsubject: j\ndetails: d\nconstraints: c\n生成参数：--ar 16:9\n参考图：无`).join('\n\n');
  const C = fresh();
  C.reset();
  C.begin({ stage: 2, text: DOC, skillKey: 'c', budget: 32768, ctxLimit: 131072, overheadTokens: 40000 });
  H.ok('save 体积在配额内', bytes > 0 && bytes < quota);
  C.advance(emit(C.current()));
  const before = C.merged().total, cur = C.progress().cursor;
  H.ok('刷新前已有产物', before > 0);
  const C2 = fresh();
  H.eq('刷新后 load 成功', C2.load({ stage: 2, skillKey: 'c' }), true);
  H.eq('刷新后游标', C2.progress().cursor, cur);
  H.eq('刷新后已交付产物恢复', C2.merged().total, before);
  H.eq('刷新后 progress.parts', C2.progress().parts, 1);
  H.eq('刷新后 progress.skillKey', C2.progress().skillKey, 'c');
  H.eq('storageStatus 正常', C2.storageStatus().ok, true);
  const C3 = fresh();
  H.eq('阶段不匹配不恢复', C3.load({ stage: 3, skillKey: 'c' }), false);
  const C3b = fresh();
  H.eq('技能不匹配不恢复', C3b.load({ stage: 2, skillKey: 'e' }), false);
  /* ★ v29.36 配额降级：parts 丢失但 cursor/delivered 保留，刷新后从断点续写（不再从头重出） */
  quota = 1000; store = {}; bytes = 0;
  const C4 = fresh();
  C4.reset();
  C4.begin({ stage: 2, text: DOC, skillKey: 'c' });
  H.eq('配额不足时 save 降级并上报', C4.storageStatus().failed, true);
  H.eq('配额不足时 partsPersisted=false', C4.storageStatus().partsPersisted, false);
  C4.advance(emit(C4.current()));
  /* 极端 quota=1000 连轻量 plan 都存不下，直接构造「真实降级存档」验证 load 的修复：
     cursor/delivered 在、parts=[]、partsPersisted=false —— 这正是 150 集超配额后的现场。 */
  quota = 5 * 1024 * 1024; store = {};
  const Csrc = fresh(); Csrc.reset();
  Csrc.begin({ stage: 2, text: DOC, skillKey: 'c', budget: 32768, ctxLimit: 131072, overheadTokens: 40000 });
  Csrc.advance(emit(Csrc.current()));
  const realState = JSON.parse(store['mf_batch_plan_v1']);
  realState.parts = []; realState.partsPersisted = false; realState.partsMissing = true;
  store['mf_batch_plan_v1'] = JSON.stringify(realState);
  const curBefore = realState.cursor, delBefore = realState.delivered.length;
  const C5 = fresh();
  H.eq('降级状态刷新后仍可恢复（不再 reset）', C5.load({ stage: 2, skillKey: 'c' }), true);
  H.eq('降级状态刷新后计划仍在', C5.active(), true);
  H.eq('降级状态刷新后游标保留（关键：不从头）', C5.progress().cursor, curBefore);
  H.ok('存档确有已交付坐标', delBefore > 0);
  H.eq('降级状态刷新后已交付坐标保留', C5.deliveredKeys().length, delBefore);
  H.eq('降级状态标记 partsMissing', C5.progress().partsMissing, true);
  /* 坐标合成 coverage：parts 丢失时靠 delivered 判定，不误判全缺 */
  H.ok('parts 丢失时 coverage 靠坐标兜底不报错', typeof C5.coverage().ok === 'boolean');
  store = {}; delete global.localStorage;
  fresh();
}

H.section('真实 150 集压力稿：阶段②③排满全剧 + 每批素材含本批集');
const STRESS = '/Users/yipingli/Documents/刘大东012.txt';
if (fs.existsSync(STRESS)) {
  const t = fs.readFileSync(STRESS, 'utf8');
  const SL = B.scanLedger(t);
  H.eq('压力稿集数', SL.episodes.length, 150);
  H.ok('压力稿道具规模', SL.props.length >= 400);
  const s2 = B.plan({ stage: 2, text: t, skillKey: 'c', budget: 32768, ctxLimit: 131072, overheadTokens: 40000 });
  H.eq('压力稿阶段②覆盖全部资产', s2.batches.reduce((a, b) => a + b.items.length, 0), s2.totalUnits);
  H.ok('压力稿阶段②批次数在 240 内', s2.batches.length <= 240);
  H.ok('压力稿阶段②每批不超 ctx', s2.batches.every(b => b.estTokens <= 131072));
  H.ok('压力稿阶段②每批素材远小于全剧稿', s2.batches.every(b => b.material.length < t.length / 5));
  const s3 = B.plan({ stage: 3, text: t, skillKey: 'b', budget: 32768, ctxLimit: 131072, overheadTokens: 40000 });
  H.eq('压力稿阶段③覆盖全部集', s3.batches.reduce((a, b) => a + b.episodes.length, 0), 150);
  H.ok('压力稿阶段③每批不超 ctx', s3.batches.every(b => b.estTokens <= 131072));
  H.ok('压力稿阶段③集号连续', s3.batches.every((b, i) => i === 0 || b.from === s3.batches[i - 1].to + 1));
  const titleRe = n => new RegExp('《[^》\\n]{1,60}》第\\s*' + n + '\\s*集[：:]');
  H.ok('★ 压力稿阶段③每批素材含本批全部集标题',
    s3.batches.every(b => b.episodes.every(n => titleRe(n).test(b.material))));
  console.log(`  · 压力稿 ${t.length} 字 / 150 集；阶段② ${s2.totalUnits} 条 → ${s2.batches.length} 批；阶段③ ${s3.batches.length} 批`);
} else {
  console.log('  · 150 集压力稿不在本机，跳过压力稿专项');
}

H.section('回归：v29.31 半自动作用域崩溃（测试桩此前假绿）');
{
  /* ★ 真实浏览器里 isDailyChat 只是 sendMessage(8052) 内的 const，全局函数
     mfBatchAutoBegin 看不到它。上一版测试桩注入了同名全局，掩盖了线上
     「加载技能点开始即 ReferenceError、请求根本没发出」的致命 bug。 */
  const src = fnSrc('mfBatchAutoBegin');
  H.ok('★ 函数体不再把 isDailyChat 当自由变量',
    !/\bisDailyChat\b/.test(src.replace(/^function mfBatchAutoBegin\([^)]*\)/, ''))
    || /function mfBatchAutoBegin\([^)]*\bisDailyChat\b[^)]*\)/.test(src));
  /* 调用点必须把 sendMessage 的局部 isDailyChat 显式作为第二参数传入 */
  H.ok('★ 调用点显式传入 isDailyChat',
    /mfBatchAutoBegin\(attachedFiles,\s*isDailyChat\)/.test(html));
  /* 沙箱不注入全局 isDailyChat，正常路径仍不抛错（抛错即测试失败） */
  const box = { console, Math, JSON, String, Number, Array, Object, RegExp, Date, parseInt,
    currentSkillKey: 'c', IMAGE_SKILL_KEYS: ['c', 'e'], tokenAutoEnabled: () => true,
    maxTokenInput: { value: '131072' }, location: { search: '' }, URLSearchParams,
    window: { mfBatch: { active: () => false, begin: () => ({ batches: [], episodeNumbers: [] }) },
      mfComputeBudget: () => 32768 },
    append: () => {} };
  vm.createContext(box);
  vm.runInContext(src + '\n' + fnSrc('mfBatchConfig'), box);
  let threw = false;
  try { box.mfBatchAutoBegin([{ content: 'x'.repeat(70000) }], false); }
  catch (e) { threw = true; }
  H.eq('★ 无全局 isDailyChat 时不抛错', threw, false);
}

/* ==================================================================
   ★ v29.35：150 集美术/分镜资产超限修复三处（ctx 错配 / 续写回灌 / 错误诊断）
   ================================================================== */
H.section('★ v29.35 ctx 真实上下文优先：探测值 > 总控台 > 自适应默认 128K');
{
  const src = fnSrc('mfBatchConfig');
  const mkBox = (detected, stageCtx, tokenAuto) => ({
    console, Math, JSON, String, Number, Array, Object, RegExp, Date, parseInt,
    tokenAutoEnabled: () => tokenAuto,
    maxTokenInput: { value: '131072' },
    location: { search: '' }, URLSearchParams,
    safeStorage: { get: (k) => k === 'mf_stage_ctx' ? String(stageCtx || 0) : '' },
    window: { mfDetectedCtx: detected || 0 },
    mfComputeBudget: undefined
  });
  // ① 探测到 64K：应按 65536 排产，不再强制 128K
  let box = mkBox(65536, 0, true);
  vm.createContext(box); vm.runInContext(src, box);
  H.eq('探测值 64K 生效', box.mfBatchConfig().ctxLimit, 65536);
  // ② 无探测、总控台下发 64K：按 65536
  box = mkBox(0, 65536, true);
  vm.createContext(box); vm.runInContext(src, box);
  H.eq('总控台 64K 生效', box.mfBatchConfig().ctxLimit, 65536);
  // ③ 都无、自适应开：退回 128K（旧行为零变化）
  box = mkBox(0, 0, true);
  vm.createContext(box); vm.runInContext(src, box);
  H.eq('无配置退回 128K', box.mfBatchConfig().ctxLimit, 131072);
  // ④ URL 显式 mfCtx 优先级最高
  box = mkBox(65536, 0, true);
  box.location.search = '?mfCtx=98304';
  vm.createContext(box); vm.runInContext(src, box);
  H.eq('URL mfCtx 最高优先', box.mfBatchConfig().ctxLimit, 98304);
}
H.section('★ v29.36 资产/分镜续写认台账坐标：非剧本技能+分批在跑注入坐标摘要');
{
  const src = fnSrc('buildResumeContext');
  const longText = '资产正文'.repeat(3000);   // 12000 字符 > 800
  const mkBox = (skill, batchRunning) => ({
    console, String, Math, Array, Object, RegExp, Date, parseInt,
    currentSkillKey: skill,
    mfBatchActiveForSend: () => batchRunning,
    mfBatchResumeLedger: () => '【断点续写·全剧台账坐标】人物：已交付 3 条（序号 1–3）｜本批交付 4–6。严禁从第一个人物/第一条重新开始，已交付条目严禁重出。',
    mfTurnSnapshot: null,
    collectCreativeOutputs: () => [],
    collectWrittenEpisodeSet: () => new Set(),
    extractCreativeBody: (t) => t,
    buildContinuationContext: () => ''
  });
  // ① 美术技能 + 分批在跑：回灌被截断 + 带坐标 + 不再从第一个人物开始
  let box = mkBox('c', true);
  vm.createContext(box); vm.runInContext(src, box);
  let out = box.buildResumeContext(longText);
  H.ok('美术技能续写不回灌全量', out.indexOf(longText) < 0);
  H.ok('美术技能注入台账坐标', out.indexOf('全剧台账坐标') >= 0);
  H.ok('坐标含已交付条目', out.indexOf('已交付 3 条') >= 0);
  H.ok('明确禁止从头重出', out.indexOf('严禁从第一个人物') >= 0);
  // ② 剧本技能 a 即使分批在跑：行为不变（原样回灌）
  box = mkBox('a', true);
  vm.createContext(box); vm.runInContext(src, box);
  out = box.buildResumeContext(longText);
  H.ok('剧本技能 a 行为不变', out.indexOf(longText) >= 0);
  // ③ 美术技能但无分批：行为不变
  box = mkBox('e', false);
  vm.createContext(box); vm.runInContext(src, box);
  out = box.buildResumeContext(longText);
  H.ok('无分批时长任务原样回灌', out.indexOf(longText) >= 0);
}
H.section('★ v29.36 mfBatchResumeLedger 从分批器取真实坐标');
{
  const src = fnSrc('mfBatchResumeLedger');
  const box = {
    console, String, Math, Array, Object, RegExp, Date, parseInt,
    window: { mfBatch: {
      active: () => true,
      deliveredKeys: () => ['人物:1','人物:2','人物:3','场景:1','场景:2','group:12','group:13'],
      progress: () => ({ mode: 'asset' }),
      directive: () => '【分批】继续交付第 4–6 条（资产 4–6）'
    } }
  };
  vm.createContext(box); vm.runInContext(src, box);
  const out = box.mfBatchResumeLedger();
  H.ok('坐标摘要含人物段', out.indexOf('人物：已交付 3 条（序号 1–3）') >= 0);
  H.ok('坐标摘要含场景段', out.indexOf('场景：已交付 2 条（序号 1–2）') >= 0);
  H.ok('坐标摘要含本批 directive', out.indexOf('继续交付第 4–6 条') >= 0);
  H.ok('坐标摘要含禁止重出铁律', out.indexOf('严禁重出') >= 0);
  /* 分镜模式：ep 坐标显示为「已转完第 N–M 集」，不误报"尚未交付" */
  const box2 = {
    console, String, Math, Array, Object, RegExp, Date, parseInt,
    window: { mfBatch: {
      active: () => true,
      deliveredKeys: () => ['ep:1','ep:2','ep:3','ep:4','ep:5'],
      progress: () => ({ mode: 'group' }),
      directive: () => '【分批】继续交付第 6–8 集'
    } }
  };
  vm.createContext(box2); vm.runInContext(src, box2);
  const out2 = box2.mfBatchResumeLedger();
  H.ok('分镜坐标摘要显示已转完集号', out2.indexOf('已转完第 1–5 集') >= 0);
  H.ok('分镜坐标摘要不含"尚未交付任何条目"', out2.indexOf('尚未交付任何条目') < 0);
  /* 时序修复：B 未 active 时主动 load 恢复（刷新后首次断点续写，buildResumeContext 先于 mfBatchAutoBegin） */
  let loadCalled = false;
  const box3 = {
    console, String, Math, Array, Object, RegExp, Date, parseInt,
    window: { mfBatch: {
      active: () => loadCalled,   // load 前 false，load 后 true
      load: () => { loadCalled = true; },
      deliveredKeys: () => ['人物:1','人物:2'],
      progress: () => ({ mode: 'asset' }),
      directive: () => '继续交付第 3 条'
    } }
  };
  vm.createContext(box3); vm.runInContext(src, box3);
  const out3 = box3.mfBatchResumeLedger();
  H.ok('未active时主动load恢复坐标', loadCalled && out3.indexOf('已交付 2 条') >= 0);
}
H.section('★ v29.36 分批器用本批元信息登记已交付坐标（asset items / group episodes）');
{
  const path = require.resolve('../mf-batch.js');
  let store = {}, quota = 5 * 1024 * 1024;
  global.localStorage = {
    setItem(k, v) { const b = Buffer.byteLength(String(v), 'utf16le'); if (b > quota) throw new Error('QuotaExceededError'); store[k] = String(v); },
    getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
    removeItem(k) { delete store[k]; }
  };
  const fresh = () => { delete require.cache[path]; return require('../mf-batch.js'); };
  /* group 模式：advance 后应登记 ep:N 坐标（不依赖正文组标记行格式） */
  const G = fresh(); G.reset();
  G.begin({ stage: 3, text: DOC, skillKey: 'b', budget: 8192, ctxLimit: 65536, overheadTokens: 8000 });
  const gb = G.current();
  G.advance('▌第 1 集 · 组 01/09\n提示词：x');   // 故意用与 GROUP_LINE 不同的格式
  const epKeys = G.deliveredKeys().filter(k => k.indexOf('ep:') === 0);
  H.ok('group 模式登记 ep 坐标（不依赖解析正文）', epKeys.length === (gb.episodes ? gb.episodes.length : 0) && epKeys.length > 0);
  /* asset 模式：advance 后应登记 kind:seq 坐标 */
  const A = fresh(); A.reset();
  A.begin({ stage: 2, text: DOC, skillKey: 'c', budget: 32768, ctxLimit: 131072, overheadTokens: 40000 });
  const ab = A.current();
  A.advance('任意正文');
  const aKeys = A.deliveredKeys();
  H.ok('asset 模式登记 kind:seq 坐标', aKeys.length === ab.items.length && aKeys[0].indexOf(':') > 0);
  store = {}; delete global.localStorage; fresh();
}
H.section('★ v29.35 错误诊断兼容 OpenAI 错误体：? tokens 显示真实数字');
{
  const reLine = html.match(/const isCtxOverflow = .*;/);
  H.ok('正则含 context_length_exceeded', !!reLine && reLine[0].indexOf('context_length_exceeded') >= 0);
  H.ok('正则含 maximum context', !!reLine && reLine[0].indexOf('maximum\\s+context') >= 0);
  const ctxBlock = html.slice(html.indexOf('const isCtxOverflow'), html.indexOf('append("❌ 上下文超限'));
  H.ok('提取 maximum context length 数字', ctxBlock.indexOf('maximum\\s+context') >= 0);
  H.ok('提取 prompt_tokens 数字', ctxBlock.indexOf('prompt_tokens') >= 0);
  // 用真实 OpenAI 错误体跑一遍正则
  const openaiErr = '{"error":{"code":"context_length_exceeded","message":"This model\'s maximum context length is 65536 tokens. However, your messages resulted in 72100 tokens."}}';
  const isCtx = new RegExp((reLine[0].match(/\/(.*)\/i/) || [])[1], 'i').test(openaiErr);
  H.ok('OpenAI 错误体被识别为上下文超限', isCtx);
  const reqM = openaiErr.match(/messages\s+resulted\s+in\s+(\d+)\s+tokens/i);
  const ncM = openaiErr.match(/maximum\s+context\s+(?:length\s+)?(?:is\s+)?(\d+)\s*tokens/i);
  H.eq('OpenAI 体提取请求 token', reqM ? reqM[1] : '', '72100');
  H.eq('OpenAI 体提取上限 token', ncM ? ncM[1] : '', '65536');
}

H.section('★ v29.37 下载"原文为准"闸门：提纯漏集一律退回原文');
{
  /* 抽取下载提纯相关的纯函数到 vm 沙箱（不触碰 DOM） */
  const names = ['mfScanEpisodeNosLoose','mfConcatRawOutputs','mfPurifyLostEpisodes',
                 'stripBatchTransitionLines','parseScriptBlocks','buildMergedScriptText','mfMergedWithGate'];
  const src = names.map(n => fnSrc(n)).join('\n');
  const box = {}; vm.createContext(box); vm.runInContext(src, box);

  /* 严格正则认不出的标题：markdown # / 加粗 ** / 【AI】：前缀 / 长剧名（>40字）——
     这些正是"窗口可见但下载缺集"的真实形态 */
  const longName = '魔都往事'.repeat(12);           // 48 字剧名，超过 {1,40} 上限
  const rawWithDrift = [
    '《魔都往事》第1集：开场\n正文1',
    '# 《魔都往事》第2集：漂移\n正文2',
    '**《魔都往事》第3集：加粗\n正文3',
    '【AI】：《魔都往事》第4集：前缀\n正文4',
    `《${longName}》第5集：长剧名\n正文5`
  ].join('\n\n');

  H.eq('宽松扫描识别 markdown/加粗/前缀/长剧名全部5集', box.mfScanEpisodeNosLoose(rawWithDrift).size, 5);
  H.ok('宽松扫描集号正确', [1,2,3,4,5].every(n => box.mfScanEpisodeNosLoose(rawWithDrift).has(n)));

  /* buildMergedScriptText 接收输出数组；每条 AI 消息作为独立元素 */
  const asOutputs = (t) => t.split('\n\n').map(x => x);
  /* 提纯（严格正则）只能认出第1集，其余4集全丢 → 闸门必须判定漏集 */
  const purified = box.buildMergedScriptText(asOutputs(rawWithDrift), false);
  H.ok('严格提纯确实漏集（复现 bug）', box.mfScanEpisodeNosLoose(purified).size < 5);
  H.ok('闸门判定漏集', box.mfPurifyLostEpisodes(rawWithDrift, purified) === true);
  H.ok('mfMergedWithGate 退回原文（含全部5集）', box.mfScanEpisodeNosLoose(box.mfMergedWithGate(asOutputs(rawWithDrift), false)).size === 5);

  /* 正常稿：提纯不漏集 → 闸门放行，保持去重排序 */
  const clean = synthetic(6);
  H.ok('正常稿闸门不误触发', box.mfPurifyLostEpisodes(clean, box.buildMergedScriptText(asOutputs(clean), false)) === false);
  H.eq('正常稿提纯仍保留6集', box.mfScanEpisodeNosLoose(box.mfMergedWithGate(asOutputs(clean), false)).size, 6);

  /* 整条消息被解释头吞掉：creative 提纯后为空，原文仍在 → 闸门退回原文 */
  const interrupted = '检测到上次生成中断，我将继续\n《魔都往事》第18集：续写\n正文18';
  H.ok('解释头吞掉的集仍在宽松扫描里', box.mfScanEpisodeNosLoose(interrupted).has(18));
  H.ok('提纯空稿时闸门退回原文', box.mfMergedWithGate([interrupted], false).indexOf('第18集') >= 0);

  /* 字段/函数确实接进了下载主链路 */
  H.ok('resolveDownloadText 用原文拼接', html.indexOf('const all = mfConcatRawOutputs(outputs)') >= 0);
  H.ok('staged 正文有整车闸门', html.indexOf('mfPurifyLostEpisodes(rawAll, probe)') >= 0);
  H.ok('历史读取用 mfHistoryProduct 补齐', html.indexOf('mfHistoryProduct(rec)') >= 0);
  H.ok('历史保存用 mfMergedWithGate', html.indexOf('mfMergedWithGate(creative.length ? creative : outs, true, outs)') >= 0);

  /* ★ v29.37 第二个 bug：全部产物/智能合并都只剩正文，缺总纲/大纲/设定/分集大纲 */
  H.ok('scope=all 不再被阶段筛选拦截（新增 all 分支在 staged 之前）',
    html.indexOf('if(scope === "all")') < html.indexOf('剧本助手：按用户勾选的阶段筛选'));
  H.ok('scope=all 直接原文拼接', html.indexOf('const rawAll = mfConcatRawOutputs(outputs);\n        return rawAll || pendingDownload.text;') >= 0);
  /* 大纲收集：分散在多条消息里的总纲/大纲/设定/分集大纲段都要收进来 */
  const outlineSrc = fnSrc('buildMergedOutlineText');
  const box2 = {}; vm.createContext(box2);
  vm.runInContext(names.map(n => fnSrc(n)).join('\n') + '\n' + outlineSrc, box2);
  const prepOutputs = [
    '【总纲】三季规划：都市奋斗史',
    '【大纲】主角刘大东从浦西到浦东的翻身',
    '【设定】人物：刘大东；世界观：90年代上海',
    '【分集大纲】第1集闯魔都；第2集旧货市场',
    '《魔都往事》第1集：开场\n1-1 某地·清晨·内景\n【场景设计】：x\n△ 动作'
  ].map(x => x);
  const mergedOutline = box2.buildMergedOutlineText(prepOutputs);
  H.ok('大纲收集含总纲', mergedOutline.indexOf('总纲') >= 0);
  H.ok('大纲收集含大纲', mergedOutline.indexOf('剧情') >= 0 || mergedOutline.indexOf('翻身') >= 0);
  H.ok('大纲收集含设定', mergedOutline.indexOf('世界观') >= 0);
  H.ok('大纲收集含分集大纲', mergedOutline.indexOf('分集大纲') >= 0);
  H.ok('大纲段按出现顺序拼接', mergedOutline.indexOf('总纲') < mergedOutline.indexOf('分集大纲'));
  /* "当前这一轮"已从 UI 移除 */
  H.ok('当前这一轮 radio 已移除', html.indexOf('value="current"') < 0);
  H.ok('当前这一轮文案已移除', html.indexOf('当前这一轮') < 0);
}

/* ===== ★ v29.39：生成阶段漏写（吐字窗口缺集）——缺口优先回补 =====
   根因：maybeAutoContinue 曾传"已写最大集+1"下限，writtenSet 有90缺84-89时下一批算成91-98，
   中间缺口永久不回补。修复：去掉下限，nextContinuationRange 从 goal.from 找第一个未写集。 */
H.section('★ v29.39 缺口优先回补');
const gapBox = {}; vm.createContext(gapBox);
vm.runInContext(fnSrc('nextContinuationRange') + '\n' + fnSrc('scanEpisodeNumbers'), gapBox);
const gapGoal = { from:1, total:150, batch:8 };

/* 场景：窗口原文缺84-89，但 writtenSet 里有90（模型跳号/自报） */
const writtenWithGap = new Set();
for(let n=1;n<=83;n++) writtenWithGap.add(n);
writtenWithGap.add(90);
const gMax = Math.max.apply(null, Array.from(writtenWithGap)); // 90
const gapRange = gapBox.nextContinuationRange(gapGoal, writtenWithGap);            // 修复后：不传下限
const oldRange = gapBox.nextContinuationRange(gapGoal, writtenWithGap, gMax+1);     // 旧行为：传下限
H.eq('旧行为下一批起点=91（复现漏写bug）', oldRange.from, 91);
H.eq('修复后下一批起点=84（缺口优先回补）', gapRange.from, 84);
H.eq('修复后本批连续取到89（遇90停）', gapRange.to, 89);
H.ok('修复后覆盖全部6个缺失集', [84,85,86,87,88,89].every(n=>n>=gapRange.from && n<=gapRange.to));

/* 补完缺口后，下一轮从91续写（writtenSet 变成1-90） */
const afterBackfill = new Set(writtenWithGap);
for(let n=84;n<=89;n++) afterBackfill.add(n);
const nextRange = gapBox.nextContinuationRange(gapGoal, afterBackfill);
H.eq('补完缺口后下一批从91续写', nextRange.from, 91);

/* 正常连续稿：补缺口逻辑不误触发（写到83，下一批仍84） */
const contiguous = new Set();
for(let n=1;n<=83;n++) contiguous.add(n);
H.eq('连续稿下一批仍是84（无误判）', gapBox.nextContinuationRange(gapGoal, contiguous).from, 84);

/* minStart 参数仍兼容：显式传入时仍可实现"只往后写" */
H.eq('显式minStart仍生效（兼容性）', gapBox.nextContinuationRange(gapGoal, writtenWithGap, 91).from, 91);

/* 源码级断言：maybeAutoContinue 不再传 floorMax+1 下限 */
H.ok('maybeAutoContinue 不再传已写最大集+1下限',
  !/nextContinuationRange\(goal,\s*written,\s*floorMax\s*\+\s*1\)/.test(html));
H.ok('maybeAutoContinue 用无下限调用',
  html.indexOf('const range = nextContinuationRange(goal, written);') >= 0);
H.ok('补齐判定改为起点非紧邻即补缺口', html.indexOf('const isBackfill = range.from !== writtenMax + 1;') >= 0);

/* ===== ★ v29.40：内容有效性机制（显示变灰 + 下载白名单共用 mfClassifyMsg）=====
   有效=总纲/大纲/设定/分集大纲/完整正文；无效=提示/用户输入/半截稿/废弃稿/纯解释。 */
H.section('★ v29.40 内容有效性机制');
function constSrc(name){
  const i = html.indexOf('const ' + name + ' =');
  if(i < 0) throw new Error('找不到常量 ' + name);
  return html.slice(i, html.indexOf(';', i) + 1);
}
const vBox = {}; vm.createContext(vBox);
vm.runInContext(
  [constSrc('SCRIPT_BODY_ANCHOR'), constSrc('NON_CREATIVE_RE')].join('\n') + '\n'
  + ['msgFullText','mfScanEpisodeNosLoose','stripBatchTransitionLines','extractCreativeBody','mfClassifyMsg']
      .map(n=>fnSrc(n)).join('\n'),
  vBox
);
function mockNode(cls, text){
  const set = new Set(String(cls||'').split(/\s+/).filter(Boolean));
  return { classList:{ contains:(c)=>set.has(c) }, innerText:text, getAttribute:()=>null };
}
const classify = (cls,text)=> vBox.mfClassifyMsg(mockNode(cls,text)).reason;
H.eq('用户输入→无效', classify('msg user','【用户】：继续写'), 'user');
H.eq('系统提示→无效', classify('msg tip','🔄 自动续写第84-89集'), 'notice');
H.eq('错误→无效', classify('msg err','❌ network error'), 'notice');
H.eq('废弃稿→无效', classify('msg ai mf-superseded','《剧》第5集：旧\n△ 旧'), 'superseded');
H.eq('纯解释→无效', classify('msg ai','好的，我将为你构建通用模板'), 'noncreative');
H.eq('半截稿→无效（缺【第N集完】）', classify('msg ai','《剧》第5集：未完成\n5-1 场景\n△ 没写完'), 'partial');
H.eq('完整正文→有效', classify('msg ai','《剧》第5集：完成\n5-1 场景\n△ 动作\n【第5集完】'), 'ok');
H.eq('大纲→有效', classify('msg ai','【总纲】三季规划\n【大纲】主角翻身'), 'ok');
H.eq('加粗长剧名正文→有效（不误判）', classify('msg ai','**《超长剧名测试》第5集：漂移\n△ 动作\n【第5集完】'), 'ok');
H.eq('【AI】：前缀正文→有效（不误判）', classify('msg ai','【AI】：《剧》第5集：前缀\n△ 动作\n【第5集完】'), 'ok');
/* 半截稿补完：同一节点追加【第N集完】后自动恢复有效 */
H.eq('半截稿补完后→恢复有效', classify('msg ai','《剧》第5集：未完成\n5-1 场景\n△ 写完\n【第5集完】'), 'ok');
/* 源码级断言：下载链路统一用有效收集 */
H.ok('resolveDownloadText 用有效收集', html.indexOf('const validOutputs = mfCollectValidOutputs();') >= 0);
H.ok('历史产物存有效正文', html.indexOf('validOuts = mfCollectValidOutputs();') >= 0);
H.ok('历史读取重判有效性', html.indexOf('if(mfClassifyMsg(n).valid) validOuts.push(t);') >= 0);
H.ok('显示重算挂到吐字结束', html.indexOf('try{ mfRefreshMsgDim(); }catch(e){ /* v29.40：重算失败不阻断吐字收尾 */ }') >= 0);
H.ok('新消息即时判定变灰', html.indexOf('const c = mfClassifyMsg(div);') >= 0);
H.ok('CSS .mf-dim 亮度减半', html.indexOf('.msg.mf-dim { opacity: .5; }') >= 0);

/* ★ v29.41：分集大纲整段是"第N集：简介"，无正文场景标记，不得判半截稿变灰 */
H.section('v29.41 分集大纲不误判半截稿');
H.eq('分集大纲（裸第N集行）→有效', classify('msg ai','【分集大纲】\n第1集：进厂\n第2集：旧货市场\n第3集：第一桶金'), 'ok');
H.eq('分集大纲（书名号第N集行）→有效', classify('msg ai','【分集大纲】\n《魔都往事》第1集：进厂\n《魔都往事》第2集：淘宝'), 'ok');
H.eq('分集大纲（加粗第N集行）→有效', classify('msg ai','【分集大纲】\n**第1集：进厂\n**第2集：淘宝'), 'ok');
H.eq('半截稿仍判无效（有场景标记无完结）', classify('msg ai','《剧》第5集：未完成\n5-1 场景\n△ 没写完'), 'partial');
H.eq('纯正文半截（仅△无集完）→无效', classify('msg ai','《剧》第5集：x\n△ 动作没写完'), 'partial');

/* ★ v29.42：查重重写打废弃标记——宽松口径认旧稿，避免旧稿漏标后白色混入下载 */
H.section('v29.42 查重重写废弃稿宽松识别');
(function(){
  const cBox = {}; require('vm').createContext(cBox);
  require('vm').runInContext(
    ['msgFullText','mfScanEpisodeNosLoose','parseScriptBlocks','mfMsgCoversEpisode','mfClassifyMsg']
      .map(n=>fnSrc(n)).join('\n'),
    cBox
  );
  const covers = (text,eps)=> cBox.mfMsgCoversEpisode(text,eps);
  H.ok('裸标题旧稿→可标废弃', covers('《剧》第5集：旧\n5-1 场景\n△ 复读',[5]));
  H.ok('markdown加粗旧稿→可标废弃', covers('**《剧》第5集：旧\n5-1 场景\n△ 复读',[5]));
  H.ok('【AI】前缀旧稿→可标废弃', covers('【AI】：《剧》第5集：旧\n5-1 场景\n△ 复读',[5]));
  H.ok('长剧名旧稿→可标废弃', covers('《魔都往事：宁要浦西一平方不要浦东一套房》第5集：旧\n5-1 场景\n△ 复读',[5]));
  H.ok('井号标题旧稿→可标废弃', covers('## 《剧》第5集：旧\n5-1 场景\n△ 复读',[5]));
  H.ok('续写无标题旧稿（场次号归属）→可标废弃', covers('5-2 场景\n△ 复读接第5集后半',[5]));
  H.ok('总纲不被误标为废弃稿', !covers('【总纲】三季规划',[5,6]));
  H.ok('分集大纲不被误标为废弃稿', !covers('【分集大纲】\n第5集：进厂\n第6集：淘宝',[5,6]));
  const oldNode = mockNode('msg ai mf-superseded','《剧》第5集：旧\n5-1 场景\n△ 复读');
  H.eq('废弃稿判无效→下载白名单排除', cBox.mfClassifyMsg(oldNode).reason, 'superseded');
  /* 源码级断言：两处打标记都改用宽松口径；历史重建排除废弃稿作闸门基准 */
  H.ok('单集重写打标记用宽松口径', html.indexOf('if(mfMsgCoversEpisode(msgFullText(n), [fixEp])){') >= 0);
  H.ok('换线重写打标记用宽松口径', html.indexOf('if(mfMsgCoversEpisode(msgFullText(n), eps)){') >= 0);
  H.ok('历史重建排除废弃稿作闸门基准', html.indexOf('if(n.classList && n.classList.contains("mf-superseded")) return;') >= 0);
})();

H.summary('batch-orchestration');
