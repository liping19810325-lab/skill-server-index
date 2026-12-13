/* 四网页 + 总控台副本的内联脚本语法与结构不变量 */
'use strict';
const H = require('./harness');

H.section('内联脚本语法');
const htmls = ['index.html', 'canvas.html', 'editor.html', 'dashboard.html',
  'xinghe-console/api/dashboard.html', 'xinghe-console/web/creative/index.html',
  'xinghe-console/web/creative/canvas.html', 'xinghe-console/web/creative/editor.html'];
for (const f of htmls) {
  const err = H.checkSyntax(H.inlineScripts(H.file(f)).join('\n;\n'), f);
  H.eq(f + ' 内联 JS 语法', err, '');
}
for (const f of ['mf-compute-mode.js', 'mf-stage.js', 'mf-compute-bridge.js', 'mf-bridge.js',
  'mf-global-ctl.js', 'xh-console-btn.js', 'xinghe-console/web/creative/mf-compute-mode.js',
  'xinghe-console/web/creative/mf-stage.js']) {
  const err = H.checkSyntax(H.file(f), f);
  H.eq(f + ' 语法', err, '');
}

H.section('结构不变量');
for (const f of ['index.html', 'canvas.html', 'editor.html', 'dashboard.html']) {
  const s = H.file(f);
  H.ok(f + ' 引入 SSOT（带内容哈希串）',
    /<script src="\.\/mf-compute-mode\.js\?v=[0-9a-f]{10}"><\/script>/.test(s));
}
const dash = H.file('dashboard.html');
H.ok('STUDIO_MAP 无扩展名路由 /canvas', dash.includes("canvas:STUDIO_PUBLIC+'/canvas'"));
H.ok('STUDIO_MAP 无扩展名路由 /editor', dash.includes("editor:STUDIO_PUBLIC+'/editor'"));
H.ok('半自动弹窗不下发 mfCid', !dash.includes('&mfCid='));
H.ok('半自动弹窗带 mfCompute', dash.includes("+'&mfCompute='+encodeURIComponent(S.compute||inferCompute())"));
H.ok('半自动模式带 mfnew=1', dash.includes("S.mode==='semi'?'&mfnew=1':''"));
for (const f of ['index.html', 'canvas.html', 'editor.html']) {
  H.ok(f + ' 引用 mf-stage.js 带版本串', /<script src="\.\/mf-stage\.js\?v=[^"]+"><\/script>/.test(H.file(f)));
}
H.summary('html-syntax');
