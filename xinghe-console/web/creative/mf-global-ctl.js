/* ============================================================
   漫流 · 画布/剪辑台顶部「全局自动化」暂停/开始按钮 (mf-global-ctl.js) v1
   ------------------------------------------------------------
   · 与漫流AI自动化总控台通过 mf_auto_bus 双向联动：
       点「暂停」/「开始」→ 广播 pause/resume → 总控台全局挂起/继续
       收到总控台广播 pause/resume/stop/final → 同步按钮状态
   · 只管总控台的全局流程，不碰画布自身的「⚙ 自动执行」开关（两套互不影响）
   · 手动打开网页也能用：总控台没在跑时点按钮不会有实效，属预期行为
   ============================================================ */
(function () {
  "use strict";
  if (window.__MF_GLOBAL_CTL__) return;
  window.__MF_GLOBAL_CTL__ = true;

  var pauseBtn = document.getElementById("mfGlobalPause");
  var startBtn = document.getElementById("mfGlobalStart");
  if (!pauseBtn || !startBtn) return;

  var BUS = "mf_auto_bus";
  var runId = "";
  try { runId = new URLSearchParams(location.search).get("mfRun") || ""; } catch (e) {}
  var ch = null;
  try { if (window.BroadcastChannel) ch = new BroadcastChannel(BUS); } catch (e) {}

  function emit(type) {
    var m = { __mfStage: 1, from: "child", type: type, stage: 4, runId: runId };
    if (ch) { try { ch.postMessage(m); } catch (e) {} }
    try { localStorage.setItem("mf_auto_bus_msg", JSON.stringify(m)); } catch (e) {}
  }
  /* paused=true 显示「开始」、隐藏「暂停」；paused=false 反之 */
  function paint(paused) {
    pauseBtn.style.display = paused ? "none" : "";
    startBtn.style.display = paused ? "" : "none";
  }

  pauseBtn.onclick = function () { paint(true); emit("pause"); };
  startBtn.onclick = function () { paint(false); emit("resume"); };

  function onBus(d) {
    if (!d || d.__mfStage !== 1 || d.from !== "bus") return;
    if (d.runId && runId && d.runId !== runId) return;
    if (d.type === "pause") paint(true);
    else if (d.type === "resume") paint(false);
    else if (d.type === "stop" || d.type === "final") paint(false);
    else if (d.type === "ctl_state") {
      /* 只回应自己的查询：ctl_state 带查询方的 stage，其余网页忽略 */
      if (!d.stage || d.stage === 4) paint(!!d.paused);
    }
  }
  if (ch) ch.onmessage = function (e) { onBus(e.data); };
  window.addEventListener("message", function (e) { onBus(e.data); });
  window.addEventListener("storage", function (e) {
    if (e.key !== "mf_auto_bus_cmd" || !e.newValue) return;
    try { onBus(JSON.parse(e.newValue)); } catch (err) {}
  });

  /* 挂载后问一次总控台当前是否暂停，让新开网页按钮状态与全局一致 */
  function askState() {
    var m = { __mfStage: 1, from: "child", type: "ctl_query", stage: 4, runId: runId };
    if (ch) { try { ch.postMessage(m); } catch (e) {} }
  }
  askState();
  setTimeout(askState, 1200);
})();
