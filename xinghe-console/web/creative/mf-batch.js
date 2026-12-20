/* ==================================================================
   漫流 · 全剧分批编排器 (mf-batch.js)  v29.29
   ------------------------------------------------------------------
   解决：100/150 集超大剧本在阶段②③「美术资产提示词 / 分镜生视频提示词」
   一次性注入 + 单次 32768 max_tokens 导致的三处硬伤：
     ① 输入墙：706KB 合并稿 + 87KB 技能 system ≈ 36 万 token，超 n_ctx；
     ② 输出墙：全剧资产约 745 条 ≈ 71 万 token，单次装不下；
     ③ 接力缺口：技能 2.2 交付标记前端没有消费方（原 parseBatchRemainder
        只认「第X–Y集 / 共N集」剧本文体，maybeAutoContinue 守卫只有技能 a）。

   设计要点：
   · 纯计算 + 状态管理分离。plan()/scanLedger()/splitEpisodes()/mergeArtifacts()
     /checkCoverage()/dynamicBudget() 全部为纯函数，可在 vm 沙箱与 Node 下直测。
   · 台账由前端从剧本文档【机械扫描】得出，是确定性的覆盖锚点（分母），
     绝不采信模型自报的交付标记；模型标记只作诊断。
   · 两种编排模式：asset（技能 c/e，按资产台账切批）、group（技能 b/d，按集切批）。
     每批只注入本批素材（资产清单+相关剧本片段 / 本批集正文），不带全剧本。
   · 手动与自动化共用：本模块只挂 window.mfBatch，不依赖 mfStage；
     创作台在素材注入处与 maybeAutoContinue 处各有一个钩子。
   · 进度持久化到 localStorage，页面刷新后计划不丢；批次游标只按
     「本轮吐字正常完成」推进，不按模型写了什么推进。
   ================================================================== */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.mfBatch = api;
})(typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : null), function () {
  'use strict';

  var TOKEN_PER_CHAR = 1.3;      /* 中文为主文本的 token 粗估系数（含标点/格式） */
  var SAFETY = 0.8;              /* 预算安全系数：只按预算的 80% 排产 */
  var ASSET_TOKENS = 959;        /* 单条资产提示词实测均值（23 条产物 / 737 字符 × 1.3） */
  var DEFAULT_BUDGET = 32768;
  var KEY = 'mf_batch_plan_v1';
  var MAX_BATCHES = 240;         /* 防异常空转：150 集资产也远低于此 */

  /* ---------- 基础工具 ---------- */
  function estTokens(s) { return Math.ceil(String(s || '').length * TOKEN_PER_CHAR); }
  function clamp(n, lo, hi) { n = Number(n); return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : lo; }
  function uniq(a) {
    var seen = Object.create(null), out = [];
    for (var i = 0; i < a.length; i++) { var k = String(a[i]); if (!seen[k]) { seen[k] = 1; out.push(a[i]); } }
    return out;
  }
  function storage() {
    try { return (typeof localStorage !== 'undefined') ? localStorage : null; } catch (e) { return null; }
  }

  /* ---------- 集切分 ---------- */
  var EP_RE = /^\s*《[^》\n]{1,60}》第\s*(\d+)\s*集[：:][^\n]*/gm;
  function splitEpisodes(text) {
    var s = String(text || ''), marks = [], m;
    EP_RE.lastIndex = 0;
    while ((m = EP_RE.exec(s))) marks.push({ n: parseInt(m[1], 10), start: m.index, headEnd: EP_RE.lastIndex });
    var out = [];
    for (var i = 0; i < marks.length; i++) {
      out.push({ n: marks[i].n, title: s.slice(marks[i].start, marks[i].headEnd).trim(),
        text: s.slice(marks[i].start, i + 1 < marks.length ? marks[i + 1].start : s.length).trim() });
    }
    return out;
  }

  /* ---------- 台账机械扫描（确定性分母） ---------- */
  var SCENE_HEAD = /^(\d+)-(\d+)\s+(.+?)(?:·(?:清晨|上午|中午|下午|傍晚|夜|深夜|凌晨|同日|次日)[^·]*)?·(?:内景|外景)\s*$/;
  /* 只精确排除元信息标签，不能前缀匹配——「人物1号」这类真实角色名会被误杀 */
  var IGNORE_NAME = /^(?:人物|场景设计|道具设计|人物状态|大纲|设定|分集大纲|本批交付|剧本正文|第\d+集完)$/;
  var VOICE_NOTE = /[（(][^）)]*[）)]/g;
  function addName(set, raw, ep) {
    var s = String(raw || '').replace(VOICE_NOTE, '').trim();
    if (!s || IGNORE_NAME.test(s) || /^(?:△|【|---|file)/.test(s)) return;
    if (/^(?:画外|数十人|若干|等人|众人|全局|同上|旁白)$/.test(s)) return;
    if (s.length > 24) return;
    if (!set[s]) set[s] = [];
    if (ep && set[s].indexOf(ep) < 0) set[s].push(ep);
  }
  function scanLedger(text) {
    var s = String(text || ''), lines = s.split(/\r?\n/);
    var chars = Object.create(null), scenes = Object.create(null), props = Object.create(null);
    var sceneBlocks = [], epOfLine = 0, lineEp = [];
    for (var i = 0; i < lines.length; i++) {
      var L = lines[i];
      var me = L.match(/^\s*《[^》\n]{1,60}》第\s*(\d+)\s*集[：:]/);
      if (me) epOfLine = parseInt(me[1], 10);
      lineEp[i] = epOfLine;
      var ep = epOfLine;
      var h = L.match(SCENE_HEAD);
      if (h) {
        var loc = h[3].replace(/·.*$/, '').trim();
        if (loc) addName(scenes, loc, ep);
        continue;
      }
      if (/^人物[：:]/.test(L)) {
        L.slice(3).split(/[、,，\s]+/).forEach(function (x) { addName(chars, x, ep); });
        continue;
      }
      if (/^【道具设计】[：:]/.test(L.replace(/^\s+/, ''))) {
        var body = L.replace(/^\s*【道具设计】[：:]\s*/, '');
        body.split(/[；;]/).forEach(function (seg) {
          var pm = seg.match(/^\s*([^—\-：:]{1,20}?)\s*——/);
          if (pm) addName(props, pm[1], ep);
        });
        continue;
      }
      if (/^【场景设计】[：:]/.test(L.replace(/^\s+/, ''))) {
        sceneBlocks.push({ ep: ep, line: i, text: L });
        continue;
      }
      /* 集标题 / 结构行 / 元信息标签不得误判成说话人（v29.29 实测修复） */
      if (/^\s*[《【△]/.test(L) || /^(?:人物|剧本正文|大纲|设定|分集大纲)[：:]/.test(L)) continue;
      /* 台词说话人：刘大东（自语）：…… / 门房老头：…… */
      var sp = L.match(/^\s*([^△【\s《][^：:]{0,14})[：:]/);
      if (sp && !/^(?:人物|【|第|file|---)/.test(sp[1])) addName(chars, sp[1], ep);
    }
    function toList(set) {
      return Object.keys(set).map(function (name) {
        return { name: name, episodes: set[name].slice().sort(function (a, b) { return a - b; }) };
      });
    }
    var episodes = splitEpisodes(s);
    return {
      characters: toList(chars), scenes: toList(scenes), props: toList(props),
      sceneBlocks: sceneBlocks, episodes: episodes,
      episodeNumbers: episodes.map(function (e) { return e.n; }),
      chars: s.length
    };
  }

  /* ---------- 资产台账展开（技能 c/e 的五类条目） ---------- */
  var ASSET_KINDS_C = ['人物', '四视图', '场景', '大远景', '道具'];
  var ASSET_KINDS_E = ['人物', '场景', '大远景', '道具'];   /* MJ 无四视图 */
  function assetLedger(text, skillKey) {
    var L = scanLedger(text), kinds = skillKey === 'e' ? ASSET_KINDS_E : ASSET_KINDS_C;
    var items = [], n = 0;
    function push(kind, name, ep) {
      n++;
      items.push({ seq: items.filter(function (x) { return x.kind === kind; }).length + 1,
        id: kind + '_' + String(n).padStart(4, '0'), kind: kind, name: String(name || ''),
        episodes: ep || [], src: (ep && ep.length) ? '第' + ep[0] + '集' : '大纲' });
    }
    L.characters.forEach(function (x) { if (kinds.indexOf('人物') >= 0) push('人物', x.name, x.episodes); });
    L.characters.forEach(function (x) { if (kinds.indexOf('四视图') >= 0) push('四视图', x.name, x.episodes); });
    L.scenes.forEach(function (x) { push('场景', x.name, x.episodes); });
    L.scenes.forEach(function (x) { push('大远景', x.name + '·大远景', x.episodes); });
    L.props.forEach(function (x) { if (kinds.indexOf('道具') >= 0) push('道具', x.name, x.episodes); });
    var totals = {};
    kinds.forEach(function (k) { totals[k] = items.filter(function (x) { return x.kind === k; }).length; });
    return { kinds: kinds, items: items, totals: totals, total: items.length, source: L };
  }

  /* ---------- 动态预算：每批 max_tokens ≤ n_ctx − prompt − 余量 ---------- */
  function dynamicBudget(o) {
    o = o || {};
    var modelMax = clamp(o.maxOutput || DEFAULT_BUDGET, 1024, 1048576);
    var ctx = clamp(o.ctxLimit || 0, 0, 1048576);
    var prompt = clamp(o.promptChars ? estTokens(String(o.promptText || '')) : (o.promptTokens || 0), 0, 1048576);
    var reserve = clamp(o.reserve || 2048, 0, 65536);
    var room = ctx ? Math.max(1024, ctx - prompt - reserve) : modelMax;
    return Math.max(1024, Math.min(modelMax, Math.floor(room)));
  }

  /* ---------- 批次计划 ---------- */
  function plan(o) {
    o = o || {};
    var stage = clamp(o.stage || 2, 2, 3);
    var skillKey = o.skillKey || (stage === 2 ? 'c' : 'b');
    var mode = stage === 2 ? 'asset' : 'group';
    var budget = clamp(o.budget || DEFAULT_BUDGET, 1024, 1048576);
    /* ★ 输入侧额度：ctxLimit − 技能 system 等固定开销 − 本批输出预算 − 余量。
       没有这层，把全剧稿塞进单批仍会撞 n_ctx（这正是「输入墙」）。 */
    var ctx = clamp(o.ctxLimit || 131072, 8192, 1048576);
    var overhead = clamp(o.overheadTokens || 0, 0, 262144);
    var reserve = clamp(o.reserve || 2048, 0, 65536);
    var materialTokens = Math.max(2048, ctx - overhead - budget - reserve);
    var materialChars = Math.floor(materialTokens / TOKEN_PER_CHAR);
    var text = String(o.text || '');
    var L = scanLedger(text), batches = [];
    var perBatch;
    function finishBatch(b) {
      /* 每批实际可发 max_tokens = min(全局预算, n_ctx − 本批 prompt − 余量) */
      b.promptTokens = overhead + estTokens(b.material) + estTokens(b.directive);
      b.maxTokens = Math.max(1024, Math.min(budget,
        dynamicBudget({ ctxLimit: ctx, promptTokens: estTokens(b.material) + estTokens(b.directive),
          maxOutput: budget, reserve: overhead + reserve })));
      b.estTokens = b.promptTokens + b.maxTokens;
      return b;
    }
    if (mode === 'asset') {
      var A = assetLedger(text, skillKey);
      perBatch = Math.max(1, Math.floor(budget * SAFETY / ASSET_TOKENS));
      var totalBatches = Math.ceil(A.items.length / perBatch);
      for (var st = 0; st < A.items.length; st += perBatch) {
        var chunk = A.items.slice(st, st + perBatch);
        var dir = assetDirective(batches.length + 1, totalBatches, chunk, A, budget);
        batches.push(finishBatch({ i: batches.length + 1, mode: mode, from: st + 1, to: st + chunk.length,
          items: chunk, kinds: A.kinds, totals: A.totals, total: A.total,
          directive: dir, material: assetMaterial(text, L, chunk, A, materialChars) }));
      }
      return { stage: stage, skillKey: skillKey, mode: mode, budget: budget, perBatch: perBatch,
        ctxLimit: ctx, overheadTokens: overhead, materialChars: materialChars,
        totalUnits: A.total, batches: batches, ledger: { kinds: A.kinds, totals: A.totals, total: A.total },
        episodeNumbers: L.episodeNumbers, estBatches: batches.length };
    }
    var eps = L.episodes.length ? L.episodes : [{ n: 1, text: text, title: '' }];
    var perEpTokens = Math.max(1, Math.ceil(eps.reduce(function (a, e) { return a + estTokens(e.text); }, 0) / eps.length));
    var avgEpChars = Math.max(1, Math.ceil(eps.reduce(function (a, e) { return a + e.text.length; }, 0) / eps.length));
    /* 输出预算与输入额度同时约束每批集数，取较小者 */
    perBatch = Math.max(1, Math.min(Math.floor(budget * SAFETY / perEpTokens),
      Math.floor(Math.max(1, materialChars - 500) / avgEpChars)));
    for (var k = 0; k < eps.length; k += perBatch) {
      var part = eps.slice(k, k + perBatch);
      var body = part.map(function (e) { return e.text; }).join('\n\n');
      if (body.length > materialChars) body = body.slice(0, materialChars);
      var gdir = groupDirective(batches.length + 1, part, eps.length, budget);
      batches.push(finishBatch({ i: batches.length + 1, mode: mode, from: part[0].n, to: part[part.length - 1].n,
        episodes: part.map(function (e) { return e.n; }), total: eps.length,
        directive: gdir, material: body }));
    }
    return { stage: stage, skillKey: skillKey, mode: mode, budget: budget, perBatch: perBatch,
      ctxLimit: ctx, overheadTokens: overhead, materialChars: materialChars,
      totalUnits: eps.length, batches: batches, ledger: { episodes: eps.length },
      episodeNumbers: L.episodeNumbers, estBatches: batches.length };
  }

  function assetDirective(i, totalBatches, chunk, A, budget) {
    var lines = ['【全剧分批交付 · 美术资产第 ' + i + '/' + totalBatches + ' 批】',
      '本批只出下方清单里的 ' + chunk.length + ' 条资产，逐条按技能规定的块结构完整写出（标记行 + scene/subject/details/constraints 四段 + 生成参数行 + 参考图行）。',
      '全剧台账各类总数：' + A.kinds.map(function (k) { return k + ' ' + A.totals[k] + ' 条'; }).join('；') + '；台账合计 ' + A.total + ' 条。',
      '标记行的分母必须写【全剧台账该类总数】，不是本批条数；序号沿用台账全局序号，禁止从 01 重排。',
      '本批清单：' + chunk.map(function (x) { return x.kind + ' ' + pad(x.seq) + '/' + pad(A.totals[x.kind]) + ' ' + x.name + '（' + x.src + '）'; }).join('；'),
      '风格锚、画风预选、参考图要求、外观定式一律沿用本轮指令与技能；不得只给代表性资产、不得合并或压缩条数、不得写「待续/是否继续」。',
      '单次输出预算约 ' + budget + ' token；写满本批清单即正常收尾，剩余批次由创作台自动接力，无需用户确认。'];
    return lines.join('\n');
  }
  function pad(n) { return String(n).padStart(2, '0'); }
  function groupDirective(i, part, total, budget) {
    return ['【全剧分批交付 · 分镜生视频提示词】',
      '剧本共 ' + total + ' 集；本批只转第 ' + part[0].n + '–' + part[part.length - 1].n + ' 集（下方素材），其余集由创作台自动接力，不在本批处理。',
      '每集按技能规定先切组再逐组输出：组标记行带集号、每组一条提示词与素材清单；集数 ≠ 组数，不得按集压缩成一组。',
      '组编号沿用全片连续编号，分母写全片总组数；禁止重出已交付组、禁止写「待续/是否继续」。',
      '单次输出预算约 ' + budget + ' token；本批各组写满即正常收尾。'].join('\n');
  }

  /* 本批素材 = 资产清单 + 与该批资产相关的剧本片段（严格限长，杜绝输入墙） */
  function assetMaterial(text, L, chunk, A, limitChars) {
    var cap = Math.max(1500, clamp(limitChars || 24000, 1500, 400000));
    var head = '【本批资产清单（唯一对照源）】\n'
      + chunk.map(function (x) { return x.kind + ' ' + pad(x.seq) + '/' + pad(A.totals[x.kind] || 0) + ' ' + x.name + '｜' + x.src; }).join('\n')
      + '\n\n【本批相关剧本正文（仅供核对视觉细节，不是全剧）】\n';
    var room = cap - head.length;
    var eps = uniq(chunk.reduce(function (a, x) { return a.concat(x.episodes || []); }, [])).sort(function (a, b) { return a - b; });
    var byN = {}; L.episodes.forEach(function (e) { byN[e.n] = e.text; });
    var picks = [], used = 0;
    for (var i = 0; i < eps.length && used < room; i++) {
      var t = byN[eps[i]] || '';
      if (!t) continue;
      var take = Math.min(t.length, room - used);
      picks.push(t.slice(0, take));
      used += take;
    }
    return head + (picks.join('\n\n') || '（无对应正文，按大纲已给信息出基础版资产）');
  }

  /* ---------- 交付标记解析（诊断用，不作进度权威） ---------- */
  function parseDeliveryMark(text) {
    var s = String(text || ''), tail = s.slice(-4000);
    var lines = tail.split(/\r?\n/).map(function (x) { return x.trim(); }).filter(Boolean);
    var line = null;
    for (var i = lines.length - 1; i >= 0; i--) if (/^【本批交付[：:]/.test(lines[i])) { line = lines[i]; break; }
    if (!line) return null;
    var kinds = {}, m, re = /(人物|四视图|场景|大远景|道具|组)\s*(\d+)\s*[-–—~到至]\s*(\d+)\s*\/\s*共\s*(\d+)/g;
    while ((m = re.exec(line))) kinds[m[1]] = { from: +m[2], to: +m[3], total: +m[4] };
    var ep = line.match(/第\s*(\d+)\s*集\s*组\s*(\d+)\s*[-–—~到至]\s*(\d+)/);
    var totalG = line.match(/共\s*(\d+)\s*组/);
    var totalE = line.match(/共\s*(\d+)\s*集/);
    return { raw: line, kinds: kinds, episode: ep ? +ep[1] : null,
      groupFrom: ep ? +ep[2] : null, groupTo: ep ? +ep[3] : null,
      totalGroups: totalG ? +totalG[1] : null, totalEpisodes: totalE ? +totalE[1] : null,
      hasPending: /未交付/.test(line), forbidden: /待续|是否继续/.test(line) };
  }

  /* ---------- 产物合并去重 ---------- */
  var MARK_LINE = /^▌\s*(人物|四视图|场景|大远景|道具)\s+(\d+)\s*\/\s*(\d+)/;
  var GROUP_LINE = /^【?\s*(?:组|镜头)\s*(\d+)\s*\/\s*(\d+)/;
  var NOISE = /^\s*(?:✅|❌|🔄|⚠️|🛑|⏳|🔌|ℹ️|【本批交付[:：]|【待处理)/;
  function mergeArtifacts(parts, mode) {
    mode = mode || 'asset';
    var blocks = [], seen = Object.create(null), dropped = 0;
    (parts || []).forEach(function (p) {
      var text = String((p && p.text) ? p.text : p || '');
      var lines = text.split(/\r?\n/), cur = null;
      function flush() { if (cur && cur.body.join('').trim()) blocks.push(cur); cur = null; }
      lines.forEach(function (L) {
        if (NOISE.test(L)) { flush(); return; }
        var m = mode === 'asset' ? L.match(MARK_LINE) : L.match(GROUP_LINE);
        if (m) {
          flush();
          /* asset 标记行「▌人物 03/13」：m[1]=类型,m[2]=序号,m[3]=分母；
             group 标记行「【组 12/396」：m[1]=序号,m[2]=分母，两者口径不同，勿混用。 */
          var key, seq, total, kind;
          if (mode === 'asset') { kind = m[1]; seq = +m[2]; total = +m[3]; key = kind + ':' + seq; }
          else { kind = '组'; seq = +m[1]; total = +m[2]; key = 'group:' + seq; }
          cur = { key: key, kind: kind, seq: seq, total: total, head: L, body: [L] };
          return;
        }
        if (cur) cur.body.push(L);
      });
      flush();
    });
    blocks.forEach(function (b) { if (seen[b.key]) { dropped++; b.dup = true; } else seen[b.key] = 1; });
    var kept = blocks.filter(function (b) { return !b.dup; });
    kept.sort(function (a, b) {
      if (a.kind !== b.kind) return (a.kind < b.kind) ? -1 : 1;
      return a.seq - b.seq;
    });
    return { text: kept.map(function (b) { return b.body.join('\n').replace(/\n+$/, ''); }).join('\n\n'),
      blocks: kept, dropped: dropped, total: kept.length,
      kinds: kept.reduce(function (a, b) { a[b.kind] = (a[b.kind] || 0) + 1; return a; }, {}) };
  }

  /* ---------- 完整性校验：对照机械台账，不信模型自报 ---------- */
  function checkCoverage(planObj, merged) {
    var M = merged && merged.blocks ? merged : mergeArtifacts([merged], planObj && planObj.mode);
    var want = (planObj && planObj.ledger) || {};
    var missing = [], duplicated = [], broken = [];
    if (planObj && planObj.mode === 'asset') {
      var totals = want.totals || {};
      Object.keys(totals).forEach(function (k) {
        var got = M.kinds[k] || 0;
        if (got < totals[k]) missing.push(k + ' 缺 ' + (totals[k] - got) + ' 条');
        if (got > totals[k]) duplicated.push(k + ' 多 ' + (got - totals[k]) + ' 条');
        var seqs = M.blocks.filter(function (b) { return b.kind === k; }).map(function (b) { return b.seq; });
        for (var i = 0; i < seqs.length; i++) if (seqs[i] !== i + 1) { broken.push(k + ' 序号断在 ' + seqs[i] + '（应为 ' + (i + 1) + '）'); break; }
      });
    } else {
      var gseq = M.blocks.map(function (b) { return b.seq; });
      for (var j = 0; j < gseq.length; j++) if (gseq[j] !== j + 1) { broken.push('组序号断在 ' + gseq[j]); break; }
    }
    return { ok: missing.length === 0 && duplicated.length === 0 && broken.length === 0 && M.dropped === 0,
      got: M.total, want: want.total || want.episodes || 0, missing: missing, duplicated: duplicated,
      broken: broken, dropped: M.dropped, kinds: M.kinds };
  }

  /* ---------- 漏项定位与自动补齐批次 ----------
     真实模型即便给了清单也会少出几条（实测：请求 5 条只出 4 条）。
     只提示「缺 N 条」不算闭环；把缺失条目做成新的补齐批，接在批次末尾自动跑。 */
  function missingItems(planObj, mergedArg) {
    /* 无参调用（创作台接力钩子）时默认取当前状态：活动计划 + 已合并产物 */
    planObj = planObj || state.plan;
    var M = (mergedArg && mergedArg.blocks) ? mergedArg
      : (mergedArg ? mergeArtifacts([mergedArg], planObj && planObj.mode)
                   : mergeArtifacts(state.parts, state.plan ? state.plan.mode : 'asset'));
    if (!planObj || planObj.mode !== 'asset') return [];
    var have = Object.create(null);
    M.blocks.forEach(function (b) { have[b.kind + ':' + b.seq] = 1; });
    var all = [];
    (planObj.batches || []).forEach(function (b) {
      if (b.repair) return;                 /* 补齐批不重复计入台账全集 */
      (b.items || []).forEach(function (x) { all.push(x); });
    });
    return all.filter(function (x) { return !have[x.kind + ':' + x.seq]; });
  }
  function appendRepair(units) {
    if (!active() || !units || !units.length) return null;
    var P = state.plan;
    P.repairRounds = (P.repairRounds || 0) + 1;
    if (P.repairRounds > 3) return null;      /* 防模型持续漏出造成无限接力 */
    var A = { kinds: P.ledger.kinds, totals: P.ledger.totals, total: P.ledger.total };
    var chunk = units.slice(0, Math.max(1, P.perBatch));
    var dir = '【全剧分批交付 · 漏项补齐批 ' + P.repairRounds + '/3】\n'
      + '上一轮覆盖校验发现以下台账条目没有交付，本批【只补这些条目】，序号与分母沿用全剧台账，不得重出已交付条目。\n'
      + '缺失清单：' + chunk.map(function (x) { return x.kind + ' ' + pad(x.seq) + '/' + pad(A.totals[x.kind] || 0) + ' ' + x.name + '（' + x.src + '）'; }).join('；') + '\n'
      + '每条按技能规定的块结构完整写出（标记行 + scene/subject/details/constraints 四段 + 生成参数行 + 参考图行）；不得合并、压缩或写「待续」。';
    var material = '【本批补齐清单（唯一对照源）】\n'
      + chunk.map(function (x) { return x.kind + ' ' + pad(x.seq) + '/' + pad(A.totals[x.kind] || 0) + ' ' + x.name + '｜' + x.src; }).join('\n')
      + '\n\n（补齐批只带上列名称与来源；风格锚、画风预选、参考图要求沿用本轮指令与技能。）';
    var promptTokens = estTokens(material) + estTokens(dir);
    var b = { i: P.batches.length + 1, mode: 'asset', repair: true, repairRound: P.repairRounds,
      from: chunk[0].seq, to: chunk[chunk.length - 1].seq, items: chunk,
      kinds: A.kinds, totals: A.totals, total: A.total, directive: dir, material: material,
      promptTokens: promptTokens,
      maxTokens: Math.max(1024, Math.min(P.budget,
        dynamicBudget({ ctxLimit: P.ctxLimit, promptTokens: promptTokens, maxOutput: P.budget,
          reserve: P.overheadTokens + 2048 }))) };
    b.estTokens = promptTokens + b.maxTokens;
    P.batches.push(b);
    save();
    return b;
  }

  /* ---------- 状态管理（手动/自动化共用） ---------- */
  var state = { plan: null, cursor: 0, parts: [], skillKey: '', stage: 0, budget: 0, runs: 0,
    saveFailed: false, partsPersisted: true, delivered: [], partsMissing: false };
  /* ★ v29.36：delivered = 已交付坐标清单（如 "人物:3"/"group:12"），极轻量（350 条≈3.5KB），
     永远随状态落盘。它是断点续写的权威锚点：即便 parts 正文因 localStorage 配额丢失，
     刷新后仍能从 cursor + delivered 精确续接，不会退回第 1 批从第一个人物重出。 */
  function payload(withParts) {
    return JSON.stringify({ plan: state.plan, cursor: state.cursor, skillKey: state.skillKey,
      stage: state.stage, budget: state.budget, runs: state.runs,
      delivered: state.delivered || [], partsMissing: !!state.partsMissing,
      parts: withParts ? state.parts : [], partsPersisted: withParts });
  }
  /* ★ v29.30（150 集压力测试）：只存 plan/cursor 不存 parts 时，刷新后已交付批次产物全丢，
     覆盖闸门误判缺项并触发重复补齐批。故 parts 随状态一起持久化；
     配额不足时降级为「只存计划」，由 storageStatus() 明确上报，不静默吞掉。 */
  function save() {
    var s = storage(); if (!s) { state.saveFailed = true; state.partsPersisted = false; return false; }
    try { s.setItem(KEY, payload(true)); state.saveFailed = false; state.partsPersisted = true; return true; }
    catch (e) { /* v29.30: 全量超配额时降级为只存计划，内存接力照常继续 */ }
    try { s.setItem(KEY, payload(false)); state.saveFailed = true; state.partsPersisted = false; return true; }
    catch (e2) { state.saveFailed = true; state.partsPersisted = false; return false; }
  }
  function storageStatus() { return { ok: !state.saveFailed, failed: state.saveFailed,
    partsPersisted: state.partsPersisted, key: KEY }; }
  function load(o) {
    var s = storage(); if (!s) return false;
    try {
      var d = JSON.parse(s.getItem(KEY) || 'null');
      if (!d || !d.plan || !d.plan.batches || !d.plan.batches.length) return false;
      /* 不同阶段/技能的旧计划不能复用到新素材（换技能时的素材串味） */
      if (o && o.stage && +d.stage !== +o.stage) return false;
      if (o && o.skillKey && String(d.skillKey || '') !== String(o.skillKey)) return false;
      /* ★ v29.36（断点续写修复）：旧逻辑「降级丢过 parts 就 reset」是 150 集从头重出的元凶——
         parts 正文超配额被丢，但 cursor/delivered 仍在，完全足够从断点续接。现在只标记
         partsMissing（供覆盖校验兜底），保留 cursor 与 delivered，绝不因正文丢失而清零进度。 */
      state.plan = d.plan; state.cursor = clamp(d.cursor || 0, 0, d.plan.batches.length);
      state.parts = Array.isArray(d.parts) ? d.parts.filter(function (x) { return typeof x === 'string'; }) : [];
      state.skillKey = d.skillKey || ''; state.stage = d.stage || 0;
      state.budget = d.budget || 0; state.runs = d.runs || 0;
      state.delivered = Array.isArray(d.delivered) ? d.delivered.filter(function (x) { return typeof x === 'string'; }) : [];
      state.partsMissing = !!d.partsMissing || d.partsPersisted === false;
      state.saveFailed = false; state.partsPersisted = true;
      return true;
    } catch (e) { return false; }
  }
  function begin(o) {
    o = o || {};
    state.plan = plan(o); state.cursor = 0; state.parts = [];
    state.skillKey = o.skillKey || state.plan.skillKey;
    state.stage = state.plan.stage; state.budget = state.plan.budget; state.runs = 0;
    state.delivered = []; state.partsMissing = false;
    state.saveFailed = false; state.partsPersisted = true;
    if (state.plan.batches.length > MAX_BATCHES) state.plan.batches.length = MAX_BATCHES;
    save();
    return state.plan;
  }
  function reset() { state = { plan: null, cursor: 0, parts: [], skillKey: '', stage: 0, budget: 0, runs: 0,
    saveFailed: false, partsPersisted: true, delivered: [], partsMissing: false };
    var s = storage(); if (s) { try { s.removeItem(KEY); } catch (e) { /* v29.29: 存储不可用时状态仍已在内存清空 */ } } }
  function active() { return !!(state.plan && state.plan.batches && state.plan.batches.length); }
  function current() { return active() ? state.plan.batches[state.cursor] || null : null; }
  /* cursor 指向「当前待交付批」；cursor === 批数 表示全部交付完。
     用 cursor+1 < 批数 会让最后一批永远不被接力（实测发现的边界 bug）。 */
  function shouldContinue() { return active() && state.cursor < state.plan.batches.length && state.runs < MAX_BATCHES; }
  function directive() { var b = current(); return b ? b.directive : ''; }
  /* 素材替换：把"附加剧本素材"的全剧正文换成本批素材 */
  function materialFor() { var b = current(); return b ? b.material : ''; }
  function progress() { return { cursor: state.cursor, total: active() ? state.plan.batches.length : 0,
    stage: state.stage, mode: active() ? state.plan.mode : '', budget: state.budget,
    skillKey: state.skillKey, parts: state.parts.length, saveFailed: state.saveFailed,
    partsPersisted: state.partsPersisted, partsMissing: !!state.partsMissing,
    delivered: (state.delivered || []).length,
    units: active() ? state.plan.totalUnits : 0, runs: state.runs }; }
  /* ★ v29.36：登记「已交付坐标」——优先用本批确定性元信息，不解析模型正文
     （分镜技能组标记行格式 ▌第N集·组01/09 与 GROUP_LINE 口径不同，解析不可靠）。
     asset 模式取 b.items 的 "人物:3"/"场景:2"；group 模式取 b.episodes 的 "ep:12"。
     这样即便 parts 正文因配额丢失，delivered 仍精确记录交付到哪一条/哪一集，供续写与覆盖校验使用。 */
  function registerDelivered(b, text) {
    if (!b || !String(text || '').trim()) return;
    var keys = [];
    if (b.mode === 'asset' && Array.isArray(b.items)) {
      keys = b.items.map(function (x) { return x.kind + ':' + x.seq; });
    } else if (Array.isArray(b.episodes)) {
      keys = b.episodes.map(function (n) { return 'ep:' + n; });
    } else if (b.from != null && b.to != null) {
      for (var n = b.from; n <= b.to; n++) keys.push('ep:' + n);
    }
    keys.forEach(function (k) { if (state.delivered.indexOf(k) < 0) state.delivered.push(k); });
  }
  /* 只在「本轮吐字正常完成」时由创作台调用；返回下一批或 null */
  function advance(text) {
    if (!active()) return null;
    var b = current();
    if (b && String(text || '').trim()) { state.parts.push(String(text)); registerDelivered(b, text); }
    state.cursor++; state.runs++;
    save();
    return current();
  }
  function merged() { return mergeArtifacts(state.parts, state.plan ? state.plan.mode : 'asset'); }
  /* ★ v29.36：parts 正文丢失（配额降级）时，用 delivered 坐标合成占位块，让覆盖校验
     按「已交付条目」判定而非误判全缺——否则会误触发补齐批、把已交付资产重出一遍。 */
  function coverage() {
    var M = merged();
    if (state.partsMissing && (state.delivered || []).length) {
      var mode = state.plan ? state.plan.mode : 'asset';
      var phantom = state.delivered.map(function (key) {
        var p = String(key).split(':');
        return { key: key, kind: p[0], seq: +p[1], total: 0, head: '', body: [], phantom: true };
      });
      /* 直接合成 blocks 结构，交由 checkCoverage 按 kind/seq 判定，不依赖正文标记行 */
      var M2 = { blocks: phantom, total: phantom.length, dropped: 0,
        kinds: phantom.reduce(function (a, b) { a[b.kind] = (a[b.kind] || 0) + 1; return a; }, {}), text: '' };
      return checkCoverage(state.plan, M2);
    }
    return checkCoverage(state.plan, M);
  }
  function deliveredKeys() { return (state.delivered || []).slice(); }
  function snapshot() { return { plan: state.plan, cursor: state.cursor, parts: state.parts.slice(),
    skillKey: state.skillKey, stage: state.stage, budget: state.budget, runs: state.runs,
    delivered: deliveredKeys(), partsMissing: !!state.partsMissing }; }

  return { TOKEN_PER_CHAR: TOKEN_PER_CHAR, SAFETY: SAFETY, ASSET_TOKENS: ASSET_TOKENS,
    estTokens: estTokens, splitEpisodes: splitEpisodes, scanLedger: scanLedger, assetLedger: assetLedger,
    dynamicBudget: dynamicBudget, plan: plan, parseDeliveryMark: parseDeliveryMark,
    mergeArtifacts: mergeArtifacts, checkCoverage: checkCoverage,
    missingItems: missingItems, appendRepair: appendRepair,
    begin: begin, reset: reset, load: load, save: save, storageStatus: storageStatus,
    active: active, current: current,
    shouldContinue: shouldContinue, directive: directive, materialFor: materialFor,
    progress: progress, advance: advance, merged: merged, coverage: coverage, snapshot: snapshot,
    deliveredKeys: deliveredKeys, registerDelivered: registerDelivered,
    MAX_BATCHES: MAX_BATCHES, KEY: KEY };
});
