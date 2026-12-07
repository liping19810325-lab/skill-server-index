/* 漫流工作台通用：语音填提示词
 * 用浏览器/本机系统语音识别（SpeechRecognition），把说的话写进主输入框，不调用任何 AI 语音模型。
 * 支持的输入框：#userInput（创作台）、#promptIn / #promptEditArea（总控台）。
 * 浏览器不支持时静默隐藏按钮，不影响原有功能。 */
(function () {
  if (window.__XH_VOICE__) return;
  window.__XH_VOICE__ = true;

  var SR = window.SpeechRecognition || window.webkitSpeechRecognition;

  function inject(input, label) {
    if (!input || input.__xhVoiceBound) return;
    input.__xhVoiceBound = true;

    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ctrl-btn xh-voice-btn";
    btn.textContent = "🎤 语音";
    btn.title = "语音输入提示词（本机系统语音识别，不调用 AI 模型）";
    btn.style.cssText = "flex:none;padding:6px 10px;font-size:11px;white-space:nowrap;" +
      "background:#0d1b2b;border:1px solid rgba(62,232,160,.35);color:#3ee8a0;border-radius:6px;cursor:pointer;";
    input.parentNode.insertBefore(btn, input);

    var rec = null, active = false;

    btn.addEventListener("click", function () {
      if (active) { try { rec.stop(); } catch (e) {} return; }
      if (!SR) { alert("当前浏览器不支持语音识别，请使用 Chrome / Edge 或手动输入。"); return; }
      try {
        rec = new SR();
        rec.lang = "zh-CN";
        rec.continuous = false;
        rec.interimResults = true;
        rec.maxAlternatives = 1;
        var base = input.value || "", got = "";
        rec.onresult = function (ev) {
          var txt = "";
          for (var i = 0; i < ev.results.length; i++) txt += ev.results[i][0].transcript;
          got = txt;
          input.value = base ? (base + " " + txt) : txt;
          input.dispatchEvent(new Event("input", { bubbles: true }));
        };
        rec.onerror = function () { stop(); };
        rec.onend = function () { stop(); };
        rec.start();
        active = true;
        btn.textContent = "■ 聆听中";
        btn.style.color = "#ff8a96";
        btn.style.borderColor = "rgba(255,92,108,.5)";
      } catch (e) { stop(); }
    });

    function stop() {
      active = false;
      btn.textContent = "🎤 语音";
      btn.style.color = "#3ee8a0";
      btn.style.borderColor = "rgba(62,232,160,.35)";
      try { input.dispatchEvent(new Event("change", { bubbles: true })); } catch (e) {}
    }
  }

  function boot() {
    inject(document.getElementById("userInput"), "创作台");
    inject(document.getElementById("promptIn"), "总控台");
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
