/* v29.28：半自动阶段②③「只加载最后一批剧本」根治回归
   ------------------------------------------------------------
   真实抽取 mf-stage.js / dashboard.html 的产物索引与阶段编排函数源码，在 vm 沙箱里
   用桩执行：归档合并稿、覆盖度校验、配额失败上报、阶段②③同源完整稿、批次强指令。 */
'use strict';
const vm = require('vm');
const H = require('./harness');
const stageSrc = H.file('mf-stage.js');
const dashSrc = H.inlineScripts(H.file('dashboard.html')).join('\n;\n');

function fnSrc(src, name) {
  const i = src.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('找不到函数 ' + name);
  return src.slice(i, src.indexOf('{', i)) + H.braceBlock(src, src.indexOf('{', i));
}
function script(from, to) {
  let s = '【大纲与设定】\n';
  for (let i = from; i <= to; i++) {
    s += '《魔都往事》第' + i + '集：标题' + i + '\n'
      + '1-1 某地·清晨·内景\n人物：刘大东\n【场景设计】：某地\n【道具设计】：饭盒\n'
      + '【第' + i + '集完】\n\n';
  }
  return s;
}
const FULL = script(1, 100);
const LAST = script(97, 100);
const GAP = script(1, 2) + script(4, 5);
const SHORT = '《魔都往事》\n第一集：男主揣着六十八块钱进城\n剧本正文：\n旧货市场支了个摊。\n';

const CORE_STAGE = [
  'artDrama', 'artAll', 'scriptCoverage', 'mergedScriptText', 'artPut', 'artPick',
  'artFail', 'scriptOnly', 'dramaTitle', 'confirmStageDone', 'prepareAndRun'
].map(n => fnSrc(stageSrc, n)).join('\n');
const CORE_DASH = ['artDrama', 'artAll', 'scriptCoverage', 'artPut', 'artPick']
  .map(n => fnSrc(dashSrc, n)).join('\n');

function mkEnv(opts) {
  opts = opts || {};
  const store = {}, hints = [], signals = [], attached = [], prepared = [];
  const sandbox = {
    console, Math, JSON, String, Number, Object, Array, RegExp, Date,
    parseInt, parseFloat, isNaN,
    localStorage: {
      getItem: k => (k in store ? store[k] : null),
      setItem: (k, v) => { if (opts.quotaFail) throw new Error('QuotaExceededError'); store[k] = String(v); },
      removeItem: k => { delete store[k]; }
    },
    document: { getElementById: () => ({ classList: { add() {}, remove() {} }, onclick: null, textContent: '', style: {} }) },
    window: {},  /* v29.29: 分批编排钩子在自动化网页判空，桩里给空 window 保持旧行为 */
    clearInterval() {},
    ART_KEY: 'mf_stage_artifacts',
    ART_KIND: { 1: 'script', 2: 'asset_prompt', 3: 'video_prompt' },
    runId: 'R1', stage: opts.stage || 1, expectDrama: opts.expectDrama || '', lastCoverage: null,
    isText: true, gateArmed: false, stopped: false, doneSent: false, finished: false, watchTimer: null,
    fullAiText: opts.lastRound === undefined ? LAST : opts.lastRound,
    hint: t => hints.push(String(t)),
    signal: (t, p) => signals.push({ type: t, payload: p || {} }),
    attachTxt: (n, t) => attached.push({ name: n, text: t }),
    prepareInstruction: (k, i, s, f) => prepared.push({ skillKey: k, instruction: i, needStyle: s, fileName: f }),
    openNextInGesture: () => false
  };
  sandbox.callPage = expr => vm.runInContext(String(expr), sandbox);
  if (!opts.noMergeFns) {
    sandbox.collectCreativeOutputs = () => [{ text: FULL }];
    sandbox.buildMergedScriptText = () => (opts.merged === undefined ? FULL : opts.merged);
  }
  vm.createContext(sandbox);
  vm.runInContext(opts.dash ? CORE_DASH : CORE_STAGE, sandbox,
    { filename: opts.dash ? 'dashboard.inline.stub.js' : 'mf-stage.stub.js' });
  return { sandbox, store, hints, signals, attached, prepared,
    idx: () => JSON.parse(store['mf_stage_artifacts'] || '{}') };
}

H.section('scriptCoverage：全剧覆盖度判定');
{
  const e = mkEnv();
  const f = e.sandbox.scriptCoverage;
  const a = f(FULL);
  H.eq('100 集首集', a.first, 1);
  H.eq('100 集末集', a.last, 100);
  H.eq('100 集条数', a.count, 100);
  H.eq('100 集无缺集', a.missing.length, 0);
  H.eq('100 集合法', a.ok, true);
  H.eq('100 集可判定', a.unknown, false);
  const b = f(LAST);
  H.eq('只 97–100 集首集', b.first, 97);
  H.eq('只 97–100 集条数', b.count, 4);
  H.eq('只 97–100 集判不完整', b.ok, false);
  const c = f(GAP);
  H.eq('缺第3集', JSON.stringify(c.missing), '[3]');
  H.eq('缺集判不完整', c.ok, false);
  const d = f(FULL + '\n《魔都往事》第3集：重复稿\n');
  H.eq('重复集号去重', d.count, 100);
  const u = f(SHORT);
  H.eq('无集标题不可判定', u.unknown, true);
  H.eq('无集标题不拦截', u.ok, true);
  H.eq('空文本不拦截', f('').ok, true);
}

H.section('artPut：合并稿只留最新一条 + 配额失败不静默');
{
  const e = mkEnv();
  const s = e.sandbox;
  H.ok('首次归档成功', !!s.artPut(1, FULL));
  H.ok('二次归档成功', !!s.artPut(1, LAST));
  const arr = e.idx()['R1'] || [];
  H.eq('script 类只留一条', arr.filter(x => x.kind === 'script').length, 1);
  H.eq('留下的是最新合并稿', arr.filter(x => x.kind === 'script')[0].text, LAST);
  s.artPut(2, 'ASSET');
  s.artPut(3, 'VIDEO');
  H.eq('其它类产物保留', (e.idx()['R1'] || []).length, 3);
  H.eq('其它类不删 script', (e.idx()['R1'] || []).filter(x => x.kind === 'script').length, 1);

  const q = mkEnv({ quotaFail: true });
  H.eq('配额失败返回 null', q.sandbox.artPut(1, FULL), null);
  H.eq('配额失败索引未写', JSON.stringify(q.idx()), '{}');
}

H.section('confirmStageDone：阶段①归档全剧合并稿（不是最后一条 AI 消息）');
{
  const e = mkEnv({ stage: 1 });
  e.sandbox.confirmStageDone();
  const done = e.signals.filter(x => x.type === 'stage_done')[0];
  H.eq('发出 stage_done', !!done, true);
  H.eq('stage_done.text 是全剧合并稿', done.payload.text, FULL);
  H.eq('stage_done.chars 与全稿一致', done.payload.chars, FULL.length);
  H.eq('stage_done.coverage 首集', done.payload.coverage.first, 1);
  H.eq('stage_done.coverage 条数', done.payload.coverage.count, 100);
  H.eq('stage_done.coverage 合法', done.payload.coverage.ok, true);
  H.eq('索引里归档全稿', e.idx()['R1'][0].text, FULL);
  H.eq('归档未报错', e.signals.filter(x => x.type === 'stage_error').length, 0);

  const old = mkEnv({ stage: 1, noMergeFns: true });
  old.sandbox.confirmStageDone();
  H.eq('老页面无合并函数仍回落最后一条（零影响）',
    old.signals.filter(x => x.type === 'stage_done')[0].payload.text, LAST);

  const short = mkEnv({ stage: 1, merged: '短' });
  short.sandbox.confirmStageDone();
  H.eq('合并稿更短时不替换', short.signals.filter(x => x.type === 'stage_done')[0].payload.text, LAST);

  const quota = mkEnv({ stage: 1, quotaFail: true });
  quota.sandbox.confirmStageDone();
  H.eq('配额失败上报 stage_error',
    quota.signals.filter(x => x.type === 'stage_error')[0].payload.reason, 'artifact_quota');
  H.ok('配额失败给出明确提示', quota.hints.join('').indexOf('本地存储配额') >= 0);
}

H.section('★ v29.33：artPick 一律放行上阶段产物（剧名/集号不再拦截）');
{
  /* 只归档最后一批：仍须放行，覆盖度仅记录不拦截 */
  const e = mkEnv({ stage: 2 });
  e.sandbox.artPut(1, LAST);
  H.eq('只归档最后一批也放行', e.sandbox.artPick('script').text, LAST);
  H.eq('覆盖度仅作证据记录', e.sandbox.lastCoverage.first, 97);

  /* 缺集稿：放行 */
  const g = mkEnv({ stage: 2 });
  g.sandbox.artPut(1, GAP);
  H.eq('缺集稿也放行', g.sandbox.artPick('script').text, GAP);
  H.eq('缺集证据仍记录', JSON.stringify(g.sandbox.lastCoverage.missing), '[3]');

  const f = mkEnv({ stage: 2 });
  f.sandbox.artPut(1, FULL);
  H.eq('全剧合并稿可取', f.sandbox.artPick('script').text, FULL);
  H.eq('覆盖度记录为合法', f.sandbox.lastCoverage.ok, true);

  /* 剧名不一致：不再拦截（产物照给，剧名只用于命名） */
  const d = mkEnv({ stage: 2, expectDrama: '另一部剧' });
  d.sandbox.artPut(1, FULL);
  H.eq('★剧名不一致也放行', d.sandbox.artPick('script').text, FULL);

  const short = mkEnv({ stage: 2 });
  short.sandbox.artPut(1, SHORT);
  H.eq('短素材放行', short.sandbox.artPick('script').text, SHORT);

  /* artFail：真无产物时才报，且走 material_missing（不再是 material_incomplete） */
  const n = mkEnv({ stage: 2 });
  n.sandbox.artFail('剧本类');
  const err = n.signals.filter(x => x.type === 'stage_error')[0];
  H.eq('无产物上报 material_missing', err.payload.reason, 'material_missing');
}

H.section('prepareAndRun：阶段②③载入同一份全剧合并稿');
for (const stage of [2, 3]) {
  const e = mkEnv({ stage: stage });
  e.sandbox.artPut(1, FULL);
  e.sandbox.prepareAndRun(stage === 2 ? 'c' : 'b',
    stage === 2 ? '提取全剧的人物、场景、道具的文生图提示词' : '把全剧剧本转为分镜生视频提示词', '');
  const at = e.attached[0], pr = e.prepared[0];
  H.ok('阶段' + stage + '已载入素材', !!at);
  H.ok('阶段' + stage + '素材含第1集', at.text.indexOf('第1集：') >= 0);
  H.ok('阶段' + stage + '素材含第100集', at.text.indexOf('第100集：') >= 0);
  H.ok('阶段' + stage + '文件名带剧名', at.name.indexOf('魔都往事') >= 0);
  H.ok('阶段' + stage + '指令含全剧素材说明', pr.instruction.indexOf('全部剧本合并稿') >= 0);
  H.ok('阶段' + stage + '指令含覆盖集数', pr.instruction.indexOf('共 100 集') >= 0);
  H.ok('阶段' + stage + '指令禁止只按最后一集', pr.instruction.indexOf('严禁只依据末尾几集') >= 0);
  H.ok('阶段' + stage + '指令允许分批补齐', pr.instruction.indexOf('分批交付标记') >= 0);
  H.eq('阶段' + stage + '技能 key', pr.skillKey, stage === 2 ? 'c' : 'b');
  H.eq('阶段' + stage + '画风要求', pr.needStyle, stage === 2);
  H.eq('阶段' + stage + '未触发缺素材报错', e.signals.filter(x => x.type === 'stage_error').length, 0);
  if (stage === 3) {
    /* ★ v29.33：阶段③只要正文，无「正文」标记时回退到第一个集标题截取，剥掉大纲区 */
    H.eq('阶段③剥离大纲区', at.text.indexOf('【大纲与设定】') < 0, true);
    H.ok('阶段③从第1集开始', at.text.indexOf('第1集：') >= 0);
    H.ok('阶段③仍保留全部集正文', at.text.indexOf('第100集：') >= 0);
  } else {
    H.ok('阶段②保留大纲', at.text.indexOf('【大纲与设定】') >= 0);
    H.eq('阶段②长度不短于全稿', at.text.length >= FULL.length, true);
  }
}
{
  /* 真实下载稿口径：带「剧本正文：」标记时，阶段③裁掉前置大纲但绝不能裁掉集正文 */
  const marked = '【大纲与设定】\n剧本正文：\n' + script(1, 3);
  const e = mkEnv({ stage: 3 });
  e.sandbox.artPut(1, marked);
  e.sandbox.prepareAndRun('b', '把全剧剧本转为分镜生视频提示词', '');
  const at = e.attached[0];
  H.ok('阶段③带标记时裁掉前置大纲', at.text.slice(0, 10).indexOf('【大纲与设定】') < 0);
  H.ok('阶段③带标记时保留正文标题', at.text.indexOf('剧本正文：') >= 0);
  H.ok('阶段③带标记时保留第1集', at.text.indexOf('第1集：') >= 0);
  H.ok('阶段③带标记时保留第3集', at.text.indexOf('第3集：') >= 0);
}

H.section('★ v29.34 双来源兜底：本地产物索引为空时用 material 完整剧本');
for (const stage of [2, 3]) {
  /* 现场状态：阶段①归档缺失（配额/runId/手动上传未走归档），但总控台已把完整剧本放进 material */
  const e = mkEnv({ stage: stage });
  /* 故意不 artPut —— 本地 mf_stage_artifacts 为空 */
  e.sandbox.prepareAndRun(stage === 2 ? 'c' : 'b',
    stage === 2 ? '提取全剧的人物、场景、道具的文生图提示词' : '把全剧剧本转为分镜生视频提示词',
    FULL);
  const at = e.attached[0], pr = e.prepared[0];
  H.ok('阶段' + stage + '无本地产物仍载入', !!at);
  H.ok('阶段' + stage + '兜底素材含第1集', at && at.text.indexOf('第1集：') >= 0);
  H.ok('阶段' + stage + '兜底素材含第100集', at && at.text.indexOf('第100集：') >= 0);
  H.ok('阶段' + stage + '兜底仍发指令', !!pr);
  H.eq('阶段' + stage + '兜底不报缺素材', e.signals.filter(x => x.type === 'stage_error').length, 0);
  if (stage === 3) {
    H.eq('阶段③兜底也剥大纲', at.text.indexOf('【大纲与设定】') < 0, true);
  } else {
    H.ok('阶段②兜底保留大纲', at.text.indexOf('【大纲与设定】') >= 0);
  }
}
{
  /* 两端都空（无本地产物、material 也空）→ 仍要 artFail，不静默放行空文件槽 */
  const e = mkEnv({ stage: 2 });
  e.sandbox.prepareAndRun('c', '提取全剧的人物、场景、道具的文生图提示词', '');
  H.eq('两来源都空不载入', e.attached.length, 0);
  H.eq('两来源都空上报缺素材', e.signals.filter(x => x.type === 'stage_error').length, 1);
}

H.section('短素材 / 尾部片段稿：★一律载入，不再拦截');
{
  const sh = mkEnv({ stage: 2 });
  sh.sandbox.artPut(1, SHORT);
  sh.sandbox.prepareAndRun('c', '提取全剧的人物、场景、道具的文生图提示词', '');
  H.eq('短素材指令一字不变', sh.prepared[0].instruction, '提取全剧的人物、场景、道具的文生图提示词');
  H.eq('短素材原样载入', sh.attached[0].text, SHORT);

  const bad = mkEnv({ stage: 3 });
  bad.sandbox.artPut(1, LAST);
  bad.sandbox.prepareAndRun('b', '把全剧剧本转为分镜生视频提示词', '');
  H.eq('★尾部片段稿也载入', bad.attached.length, 1);
  H.eq('★尾部片段稿照发指令', bad.prepared.length, 1);
  H.eq('★不再上报缺素材', bad.signals.filter(x => x.type === 'stage_error').length, 0);
}

H.section('dashboard.html 侧与创作台同口径');
{
  const e = mkEnv({ dash: true });
  const s = e.sandbox;
  H.eq('总控台 100 集合法', s.scriptCoverage(FULL).ok, true);
  H.eq('总控台 97–100 集判不完整', s.scriptCoverage(LAST).ok, false);
  H.ok('总控台归档成功', !!s.artPut('R1', 1, FULL));
  H.ok('总控台二次归档成功', !!s.artPut('R1', 1, LAST));
  H.eq('总控台 script 只留一条', (e.idx()['R1'] || []).filter(x => x.kind === 'script').length, 1);
  s.artPut('R1', 2, 'ASSET');
  H.eq('总控台其它类保留', (e.idx()['R1'] || []).length, 2);
  H.eq('★总控台尾部片段稿也放行', s.artPick('R1', 'script', 0, '').text, LAST);
  s.artPut('R1', 1, FULL);
  H.eq('总控台全稿可取', s.artPick('R1', 'script', 0, '').text, FULL);
  H.eq('★总控台剧名冲突也放行', s.artPick('R1', 'script', 0, '另一部剧').text, FULL);

  const q = mkEnv({ dash: true, quotaFail: true });
  H.eq('总控台配额失败返回 null', q.sandbox.artPut('R1', 1, FULL), null);
}
H.section('signal：全剧大正文不重复写进 localStorage 兜底');
{
  const sigSrc = fnSrc(stageSrc, 'signal');
  function sigEnv() {
    const store = {}, posted = [], parent = [];
    const sb = {
      console, JSON, String, Object,
      bus: { postMessage: m => posted.push(m) },
      parentWin: { postMessage: m => parent.push(m) },
      localStorage: { setItem: (k, v) => { store[k] = String(v); } },
      stage: 1, runId: 'R1'
    };
    vm.createContext(sb);
    vm.runInContext(sigSrc, sb);
    return { sb, store, posted, parent };
  }
  const BIG = FULL.repeat(200);
  const big = sigEnv();
  big.sb.signal('stage_done', { stage: 1, text: BIG, chars: BIG.length });
  H.ok('BroadcastChannel 仍带全文', big.posted[0].text === BIG);
  H.ok('opener 仍带全文', big.parent[0].text === BIG);
  const lean = JSON.parse(big.store['mf_auto_bus_msg']);
  H.eq('兜底通道不带正文', lean.text, undefined);
  H.eq('兜底通道标记 textInIndex', lean.textInIndex, true);
  H.eq('兜底通道保留 stage', lean.stage, 1);
  H.ok('兜底通道体积大幅缩小', big.store['mf_auto_bus_msg'].length < BIG.length / 100);
  const small = sigEnv();
  small.sb.signal('ready', { stage: 1 });
  H.eq('普通消息兜底原样', JSON.parse(small.store['mf_auto_bus_msg']).type, 'ready');
  H.eq('普通消息无 textInIndex', JSON.parse(small.store['mf_auto_bus_msg']).textInIndex, undefined);
}
H.summary('material-full-script');
