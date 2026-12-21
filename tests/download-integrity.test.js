/* v29.46：下载完整性三重回归
   ------------------------------------------------------------
   A 作废粒度降到集号：重写137不该连坐作废同批130-136；重写142/143不该连坐139/140/141/144。
   B 补写/重写语境不覆盖全局目标：缺了第130-136集→total仍150，不会提前收尾。
   C 思考过程块清洗：明确需求/约束确认/Thinking/Let's write/*Check*不进下载，正文一字不动。
   采用真实 index.html 源码抽函数在 vm 沙箱执行，不访问线上服务。 */
'use strict';
const vm = require('vm');
const H = require('./harness');
const html = H.file('index.html');

function fnSrc(name) {
  const i = html.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('找不到函数 ' + name);
  return html.slice(i, html.indexOf('{', i)) + H.braceBlock(html, html.indexOf('{', i));
}
function constSrc(name){
  const i = html.indexOf('const ' + name + ' =');
  if(i < 0) throw new Error('找不到常量 ' + name);
  return html.slice(i, html.indexOf(';', i) + 1);
}
function mockNode(cls, text, attrs){
  const set = new Set(String(cls||'').split(/\s+/).filter(Boolean));
  const a = attrs || {};
  return {
    classList:{ contains:(c)=>set.has(c) }, innerText:text,
    getAttribute:(k)=> (k in a ? a[k] : null)
  };
}
/* 一条消息写多集：每集含标题+正文场景标记+完结标记（贴近真实吐字窗口产物） */
function batch(from, to){
  let s = '';
  for(let n=from;n<=to;n++){
    s += '《魔都往事》第'+n+'集：标题'+n+'\n'
      + n+'-1 某地·清晨·内景\n人物：刘大东\n【场景设计】：某地\n【道具设计】：饭盒\n【人物状态】：刘大东：青年\n'
      + '△ 刘大东推门进去\n刘大东（语气稳）：第'+n+'集台词。\n【第'+n+'集完】\n\n';
  }
  return s.trim();
}

/* ============ A：作废粒度降到集号 ============ */
H.section('★ v29.46 A · 作废按集号剔除');
const aBox = {};
vm.createContext(aBox);
vm.runInContext(
  [constSrc('THINK_MARK_RE')].join('\n') + '\n'
  + 'function msgFullText(dom){ return String(dom && dom.innerText || "").replace(/^【AI】[：:]\\s*/, ""); }\n'
  + ['mfSupersededEpsOf','mfStripSupersededEpisodes','mfStripThinkingBlocks',
     'mfScanEpisodeNosLoose','mfMsgCoversEpisode','mfClassifyMsg'].map(fnSrc).join('\n'),
  aBox
);
{
  /* 第18批一条消息写了130-137；重写137后，整条消息被标灰但只作废第137集 */
  const old137 = batch(130, 137);
  const node = mockNode('msg ai mf-superseded', old137, {
    'data-mf-fix-ep':'137', 'data-mf-superseded-eps':'137'
  });
  const eps = aBox.mfSupersededEpsOf(node);
  H.ok('读出作废集号=137', eps && eps.has(137) && eps.size === 1);

  const stripped = aBox.mfStripSupersededEpisodes(old137, eps).trim();
  const nos = aBox.mfScanEpisodeNosLoose(stripped);
  H.ok('剥离后130-136仍在', [130,131,132,133,134,135,136].every(n=>nos.has(n)));
  H.ok('剥离后137已不在', !nos.has(137));
  H.ok('剥离后正文未丢（第136集台词在）', stripped.indexOf('第136集台词') >= 0);

  /* 部分作废的消息仍判有效（白色，可下载）——不再整条踢出白名单 */
  H.eq('部分作废消息判有效', aBox.mfClassifyMsg(node).reason, 'ok');
  /* 全部集号都作废时仍整条无效（向后兼容） */
  const allOld = mockNode('msg ai mf-superseded', batch(137,137), {'data-mf-superseded-eps':'137'});
  H.eq('全部集作废仍判无效', aBox.mfClassifyMsg(allOld).reason, 'superseded');
  /* 老标记无 data 属性：维持整条无效 */
  const legacy = mockNode('msg ai mf-superseded', batch(5,5), {});
  H.eq('老标记无集号仍整条无效', aBox.mfClassifyMsg(legacy).reason, 'superseded');

  /* 换线重写142-143：同批139/140/141/144保留 */
  const oldBatch = batch(139, 144);
  const rew = mockNode('msg ai mf-superseded', oldBatch, {
    'data-mf-rewind':'142-143', 'data-mf-superseded-eps':'142,143'
  });
  const rewEps = aBox.mfSupersededEpsOf(rew);
  H.ok('读出作废集号=142/143', rewEps.has(142) && rewEps.has(143) && rewEps.size === 2);
  const rewStripped = aBox.mfScanEpisodeNosLoose(aBox.mfStripSupersededEpisodes(oldBatch, rewEps));
  H.ok('剥离后139/140/141/144仍在', [139,140,141,144].every(n=>rewStripped.has(n)));
  H.ok('剥离后142/143已不在', !rewStripped.has(142) && !rewStripped.has(143));

  /* 认不出集结构时原样返回，绝不误删 */
  H.eq('无集结构原样返回', aBox.mfStripSupersededEpisodes('一段没有集标题的说明文字', rewEps), '一段没有集标题的说明文字');
}

/* ============ B：补写语境不覆盖全局目标 ============ */
H.section('★ v29.46 B · 补写语境不覆盖全局目标');
const bBox = {};
vm.createContext(bBox);
vm.runInContext(
  ['mfCnNumToInt','mfIsDurationTail','mfMatchEpisodeRange','mfIsGapPatch','parseScriptGoalFromCommand']
    .map(fnSrc).join('\n'),
  bBox
);
{
  const gap = bBox.parseScriptGoalFromCommand('缺了第130-136集，需要补写这6集');
  H.eq('补写指令→null（保留total=150）', gap, null);
  H.ok('识别为补写语境', bBox.mfIsGapPatch('缺了第130-136集，需要补写这6集'));

  const rw = bBox.parseScriptGoalFromCommand('从第32集开始重写');
  H.eq('从第32集重写→null（不覆盖目标）', rw, null);
  H.ok('重写语境识别', bBox.mfIsGapPatch('从第32集开始重写'));

  const one = bBox.parseScriptGoalFromCommand('把第137集重写一遍');
  H.eq('单集重写→null', one, null);

  /* 防误伤：新委托与定向起点续写照常建立目标 */
  const fresh = bBox.parseScriptGoalFromCommand('写一部150集剧本');
  H.ok('新委托150集正常解析', fresh && fresh.total === 150);

  const span = bBox.parseScriptGoalFromCommand('从第12集重写到第100集');
  H.ok('定向起点续写正常解析（起点12/目标100）', span && span.from === 12 && span.total === 100);

  const normal = bBox.parseScriptGoalFromCommand('继续写第130集到第137集（自动续写，共150集）');
  H.ok('普通区间续写正常解析（130-137）', normal && normal.from === 130 && normal.total === 137);
}

/* ============ C：思考块清洗 ============ */
H.section('★ v29.46 C · 思考过程块清洗');
{
  /* 还原用户日志里那段 142-143 换线重写的思考 preamble + 尾巴 */
  const thinkMsg = [
    '**明确需求**: 用户要求对已作废的第142–143集进行换线重写。',
    '',
    '**约束确认**:',
    '1.  **交付范围**: 仅第142–143集，严禁输出第144集。',
    '2.  **衔接要求**: 紧接第141集结尾。',
    '',
    '**剧情路线图推导（142-143集）**:',
    '*   **现状**: 141集结尾刘大东过江。',
    '*   **新线构思**: 抵达与下马威。',
    '',
    '**校验与执行**:',
    '*Check*: 检查负面清单，避免重复描写。',
    '',
    '**最终输出构建**:',
    '(Thinking: 确认所有约束满足，开始撰写正文)',
    '',
    'Let\'s write.',
    '',
    '《魔都往事》第142集：下马威 ｜ 预估成片：105秒 ｜ 画幅：横屏',
    '142-1 上海·浦东金桥路渡口·傍晚·外景',
    '人物：刘大东',
    '【场景设计】：渡口跳板狭窄，江风卷着泥沙。',
    '【道具设计】：棕色公文包——深棕色人造革材质。',
    '【人物状态】：刘大东：23岁感，安徽农村青年。',
    '△ 刘大东的双脚踩在浦东的泥地上。',
    '刘大东（语气稳）：我来了。',
    '【第142集完】',
    '',
    '《魔都往事》第143集：深夜拼图 ｜ 预估成片：105秒 ｜ 画幅：横屏',
    '143-1 上海·浦东金桥路分厂·设备仓库·次日上午·内景',
    '人物：刘大东',
    '【场景设计】：仓库空间狭长。',
    '△ 刘大东把旧热电偶举到眼前。',
    '【第143集完】',
    '',
    '(Refining content to ensure no forbidden phrases and correct format)',
    '*Check*: "已演情节点"里有"目光看着刘大东的脸"，新稿必须避开。',
    'Let\'s write.'
  ].join('\n');

  const clean = aBox.mfStripThinkingBlocks(thinkMsg).trim();
  H.ok('思考：明确需求已清除', clean.indexOf('明确需求') < 0);
  H.ok('思考：约束确认已清除', clean.indexOf('约束确认') < 0);
  H.ok('思考：剧情路线图已清除', clean.indexOf('剧情路线图') < 0);
  H.ok('思考：校验与执行已清除', clean.indexOf('校验与执行') < 0);
  H.ok('思考：最终输出构建已清除', clean.indexOf('最终输出构建') < 0);
  H.ok('思考：Thinking 已清除', clean.indexOf('Thinking') < 0);
  H.ok('思考：Let\'s write 已清除', clean.indexOf("Let's write") < 0);
  H.ok('思考：Refining content 已清除', clean.indexOf('Refining content') < 0);
  H.ok('思考：*Check* 已清除', clean.indexOf('*Check*') < 0);
  /* 正文一个字不动 */
  H.ok('正文：第142集标题保留', clean.indexOf('第142集：下马威') >= 0);
  H.ok('正文：第143集标题保留', clean.indexOf('第143集：深夜拼图') >= 0);
  H.ok('正文：△动作保留', clean.indexOf('△ 刘大东的双脚踩在浦东的泥地上') >= 0);
  H.ok('正文：场景设计保留', clean.indexOf('【场景设计】：渡口跳板狭窄') >= 0);
  H.ok('正文：道具设计保留', clean.indexOf('【道具设计】：棕色公文包') >= 0);
  H.ok('正文：人物状态保留', clean.indexOf('【人物状态】：刘大东') >= 0);
  H.ok('正文：台词保留', clean.indexOf('我来了') >= 0);
  H.ok('正文：两个完结标记保留', (clean.match(/【第14[23]集完】/g)||[]).length === 2);
  const cleanNos = aBox.mfScanEpisodeNosLoose(clean);
  H.ok('正文：集号142/143齐全', cleanNos.has(142) && cleanNos.has(143));

  /* 正常批次（无思考）不被清洗误伤：正文逐字不变（仅【第N集完】后的空行被规范化） */
  const normalBatch = batch(1, 3);
  const normalClean = aBox.mfStripThinkingBlocks(normalBatch);
  H.eq('正常批次正文逐字不变', normalClean.replace(/\n+/g,''), normalBatch.replace(/\n+/g,''));
  H.ok('正常批次无思考标记', normalClean.indexOf('明确需求') < 0 && normalClean.indexOf('Thinking') < 0);
  /* 纯大纲条（无集标题、无思考）保留 */
  H.eq('纯大纲条保留', aBox.mfStripThinkingBlocks('【总纲】三季规划\n【大纲】主角翻身'), '【总纲】三季规划\n【大纲】主角翻身');
}

/* ============ 源码级接线断言 ============ */
H.section('★ v29.46 下载链路接线');
{
  H.ok('collectAllAiOutputs 接 A 集号剔除', html.indexOf('if(sup && typeof mfStripSupersededEpisodes === "function")') >= 0);
  H.ok('collectAllAiOutputs 接 C 思考清洗', html.indexOf('if(t && typeof mfStripThinkingBlocks === "function") t = mfStripThinkingBlocks(t).trim();') >= 0);
  H.ok('mfCollectValidOutputs 接 A 集号剔除', html.indexOf('if(sup) t = mfStripSupersededEpisodes(t, sup).trim();') >= 0);
  H.ok('历史重建接 A 部分作废剔除', html.indexOf('t = mfStripSupersededEpisodes(t, sup).trim();') >= 0);
  H.ok('fix 打标记写集号属性', html.indexOf('n.setAttribute("data-mf-superseded-eps", String(fixEp));') >= 0);
  H.ok('rewind 打标记写集号属性', html.indexOf('n.setAttribute("data-mf-superseded-eps", eps.join(","));') >= 0);
  H.ok('parseScriptGoalFromCommand 加补写守卫', html.indexOf('if(mfIsGapPatch(s)) return null;') >= 0);
  H.ok('调用点加补写守卫', html.indexOf('&& !isRewind && !gapPatchRound){') >= 0);
}

H.summary('download-integrity');
