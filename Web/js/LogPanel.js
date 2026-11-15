/* LogPanel — 자식 프로세스 로그 tail (2초 폴링)
   v1.10.2: 레벨별 색(오류/경고) + 중복 타임스탬프 흐리게. */
window.MR = window.MR || {};

MR.logPanel = {
  TS_RE: /^\[\d{4}-\d{2}-\d{2}[ T][\d:.]+\]$/,
  TS_SPLIT: /(\[\d{4}-\d{2}-\d{2}[ T][\d:.]+\]|\[Level:[A-Za-z]+\])/,
  LEVEL_RE: /^\[Level:[A-Za-z]+\]$/,

  line: function (text) {
    var el = document.createElement('span');
    el.className = 'ln';
    if (/\[Level:(Error|Fatal)\]/.test(text)) el.className = 'ln err';
    else if (/\[Level:Warn(ing)?\]/.test(text)) el.className = 'ln warn';

    var parts = text.split(MR.logPanel.TS_SPLIT);
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i];
      if (!p) continue;
      if (MR.logPanel.TS_RE.test(p) || MR.logPanel.LEVEL_RE.test(p)) {
        var ts = document.createElement('span');
        /* Info 태그는 흐리게 — 오류/경고가 한눈에 걸리게 */
        ts.className = (p === '[Level:Info]') ? 'ts lvl-info' : 'ts';
        ts.textContent = p;
        el.appendChild(ts);
      } else {
        el.appendChild(document.createTextNode(p));
      }
    }
    return el;
  },

  load: async function () {
    var r = await MR.api('GET', '/api/logs?tail=500');
    if (r.status !== 200 || !r.data) return;
    var box = MR.$('logbox');
    var atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
    var lines = r.data.lines || [];
    var frag = document.createDocumentFragment();
    for (var i = 0; i < lines.length; i++) frag.appendChild(MR.logPanel.line(lines[i]));
    box.textContent = '';
    box.appendChild(frag);
    if (atBottom) box.scrollTop = box.scrollHeight;
    MR.$('logPath').textContent = r.data.path || '';
  },

  start: function () {
    MR.logPanel.stop();
    MR.state.LOGTIMER = setInterval(function () {
      if (MR.$('autoLog').checked && MR.state.TAB === 'logs') MR.logPanel.load();
    }, 2000);
  },

  stop: function () {
    if (MR.state.LOGTIMER) {
      clearInterval(MR.state.LOGTIMER);
      MR.state.LOGTIMER = null;
    }
  },

  bind: function () {
    MR.$('btnLogRefresh').onclick = MR.logPanel.load;
    MR.$('btnLogBottom').onclick = function () {
      var b = MR.$('logbox');
      b.scrollTop = b.scrollHeight;
    };
  }
};
