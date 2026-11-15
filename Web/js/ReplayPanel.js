/* ReplayPanel — replays/*.yrpX 목록 + 다운로드
   v1.10.2: 최근 200개만 그린다(2,200행 DOM 방지) + 불러오는 중 표시. */
window.MR = window.MR || {};

MR.replayPanel = {
  MAX: 200,

  load: async function () {
    var body = MR.$('repBody');
    if (body && !body.children.length) {
      body.innerHTML = '<tr class="loading"><td colspan="4">불러오는 중…</td></tr>';
    }
    var r = await MR.api('GET', '/api/replays');
    if (r.status !== 200 || !r.data) {
      if (body) body.innerHTML = '<tr><td colspan="4" class="muted">목록을 읽지 못했습니다.</td></tr>';
      return;
    }
    var all = r.data.items || [];
    var items = all.slice(0, MR.replayPanel.MAX);
    var capped = all.length >= MR.replayPanel.MAX;
    MR.$('repDir').textContent = (r.data.dir || '') +
      ' · ' + (capped ? '최근 ' + items.length.toLocaleString() + '개' : all.length.toLocaleString() + '개');

    body.innerHTML = items.map(function (it) {
      return '<tr><td class="nowrap">' + MR.esc(it.name) + '</td>' +
        '<td class="nowrap muted">' + MR.size(it.bytes) + '</td>' +
        '<td class="nowrap mono muted">' + MR.esc(it.mtime) + '</td>' +
        '<td class="num"><a href="/api/replay?name=' + encodeURIComponent(it.name) + '">내려받기</a></td></tr>';
    }).join('') || '<tr><td colspan="4" class="muted">리플레이가 없습니다.</td></tr>';
  },

  bind: function () {
    MR.$('btnRep').onclick = MR.replayPanel.load;
  }
};
