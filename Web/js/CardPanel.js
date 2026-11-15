/* CardPanel — cdb 카드 검색 + 갱신 확인
   v1.10.2: 카드 썸네일(이 화면의 유일한 색) · 출처 셀 한 줄 · 색 토큰화 · 불러오는 중. */
window.MR = window.MR || {};

MR.cardPanel = {
  /* 썸네일은 브라우저가 images.ygoprodeck.com 에서 직접 받는다.
     커스텀/프리릴리즈 카드는 404 → 빗금 자리표시로 조용히 대체된다. */
  THUMBS: true,
  THUMB_URL: 'https://images.ygoprodeck.com/images/cards_small/',

  load: function () {
    MR.cardPanel.loadChanges();
    MR.cardPanel.search();
  },

  loadChanges: async function () {
    var r = await MR.api('GET', '/api/cards/changes');
    if (r.status !== 200 || !r.data) { MR.$('cardChangeSummary').textContent = '조회 실패'; return; }
    var d = r.data;
    MR.$('cardFiles').innerHTML = (d.files || []).map(function (f) {
      return '<tr><td><code>' + MR.esc(f.name) + '</code></td><td>' + MR.size(f.bytes) +
        '</td><td class="muted">' + MR.esc(f.mtime) + '</td></tr>';
    }).join('') || '<tr><td colspan="3" class="muted">cdb 없음</td></tr>';

    var c = d.counts;
    if (!c) {
      MR.$('cardChangeSummary').textContent = '아직 스냅샷 없음';
      MR.$('cardChanges').innerHTML = '<span class="muted">저장소를 한 번 갱신하면 기준 스냅샷이 자동으로 만들어집니다.</span>';
      return;
    }
    MR.$('cardChangeSummary').textContent = '(' + (d.at || '') + ' 기준)';
    var html = '<div>전체 <b>' + c.total + '</b>장 · ' +
      '추가 <b style="color:var(--ok)">' + c.added + '</b> · ' +
      '변경 <b style="color:var(--warn)">' + c.changed + '</b> · ' +
      '삭제 <b style="color:var(--err)">' + c.removed + '</b></div>';

    function rows(list, fmt) {
      if (!list || !list.length) return '';
      return '<ul style="margin:6px 0 0;padding-left:18px">' +
        list.slice(0, 20).map(fmt).join('') +
        (list.length > 20 ? '<li class="muted">외 ' + (list.length - 20) + '장</li>' : '') + '</ul>';
    }
    html += rows(d.added, function (x) {
      return '<li>+ <code>' + x.id + '</code> ' + MR.esc(x.name || '') + '</li>';
    });
    html += rows(d.changed, function (x) {
      return '<li>~ <code>' + x.id + '</code> ' + MR.esc(x.name || '') +
        ' <span class="muted">(' + MR.esc((x.fields || []).join(', ')) + ')</span></li>';
    });
    html += rows(d.removed, function (id) {
      return '<li>- <code>' + id + '</code></li>';
    });
    MR.$('cardChanges').innerHTML = html;
  },

  _seq: 0,

  thumb: function (id) {
    if (!MR.cardPanel.THUMBS) return '';
    var s = String(id || '');
    if (!/^\d+$/.test(s)) return '';
    return '<span class="thumb"><img loading="lazy" decoding="async" referrerpolicy="no-referrer" alt="" src="' +
      MR.cardPanel.THUMB_URL + s + '.jpg"></span>';
  },

  search: async function () {
    var q = (MR.$('cardQuery') || {}).value || '';
    var seq = ++MR.cardPanel._seq;
    var body = MR.$('cardBody');
    if (body && !body.children.length) {
      body.innerHTML = '<tr class="loading"><td colspan="7">불러오는 중…</td></tr>';
    }
    var r = await MR.api('GET', '/api/cards?limit=100&q=' + encodeURIComponent(q));
    if (seq !== MR.cardPanel._seq) return;      // 탭 진입 시의 빈 검색이 뒤늦게 도착해 덮어쓰는 것 방지
    if (r.status !== 200 || !r.data) {
      MR.$('cardHint').textContent = '검색 실패 (' + r.status + ')';
      return;
    }
    var items = r.data.items || [];
    MR.$('cardHint').textContent = (r.data.files || []).length + '개 cdb';
    MR.$('cardCount').textContent = items.length ? '(' + items.length + ')' : '';
    body.innerHTML = items.map(function (x) {
      return '<tr data-cid="' + x.id + '" style="cursor:pointer">' +
        '<td class="nowrap"><code>' + x.id + '</code></td>' +
        '<td><span class="cellname">' + MR.cardPanel.thumb(x.id) +
        '<span class="t">' + MR.esc(x.name) + '</span></span></td>' +
        '<td class="muted nowrap">' + MR.esc(x.kind) + '</td>' +
        '<td>' + (x.level === undefined || x.level === null ? '' : x.level) + '</td>' +
        '<td class="muted nowrap">' + (x.atk || 0) + ' / ' + (x.def || 0) + '</td>' +
        '<td class="tight" title="' + MR.esc((x.src || '') + (x.mtime ? ' · ' + x.mtime : '')) + '">' +
        MR.esc(x.src || '') + '</td>' +
        '<td class="desc"><span class="d">' + MR.esc(x.desc || '') + '</span></td></tr>';
    }).join('') || '<tr><td colspan="7" class="muted">조건에 맞는 카드가 없습니다.</td></tr>';

    /* 썸네일 실패는 조용히 빗금으로 (외부 이미지 의존이 화면을 깨지 않게) */
    Array.prototype.forEach.call(body.querySelectorAll('.thumb img'), function (im) {
      im.onerror = function () {
        var p = im.parentNode;
        if (p) { p.className = 'thumb noimg'; }
        im.remove();
      };
    });

    Array.prototype.forEach.call(body.querySelectorAll('tr[data-cid]'), function (tr) {
      tr.onclick = function () { MR.cardPanel.detail(tr.getAttribute('data-cid')); };
    });
  },

  detail: async function (cid) {
    var r = await MR.api('GET', '/api/cards/' + cid);
    var box = MR.$('cardDetail');
    if (r.status !== 200 || !r.data) { box.textContent = '상세 조회 실패 (' + r.status + ')'; return; }
    var d = r.data;
    var str = [];
    for (var i = 1; i <= 5; i++) {
      if (d['str' + i]) str.push('<div>#' + i + ' ' + MR.esc(d['str' + i]) + '</div>');
    }
    box.innerHTML = '<div style="color:var(--fg);font-size:14px;margin-bottom:6px"><b>' +
      MR.esc(d.name) + '</b> <code>' + d.id + '</code> ' +
      '<span class="tag">' + MR.esc(d.kind) + '</span>' +
      (d.attr ? ' <span class="tag">' + MR.esc(d.attr) + '</span>' : '') +
      (d.race ? ' <span class="tag">' + MR.esc(d.race) + '</span>' : '') + '</div>' +
      '<div style="white-space:pre-wrap;line-height:1.6">' + MR.esc(d.desc || '') + '</div>' +
      (str.length ? '<div style="margin-top:8px;color:var(--muted);font-size:12px">' + str.join('') + '</div>' : '') +
      '<div class="muted" style="margin-top:8px">출처 ' + MR.esc((d.cdb || {}).name || '?') +
      ' · 갱신 ' + MR.esc((d.cdb || {}).mtime || '?') + '</div>';
  },

  snapshot: async function () {
    var r = await MR.api('POST', '/api/cards/snapshot', {});
    MR.$('cardChangeSummary').textContent = (r.status === 200 && r.data && r.data.ok)
      ? '스냅샷 저장됨' : '스냅샷 실패';
    MR.cardPanel.loadChanges();
  },

  bind: function () {
    MR.$('btnCardSearch').onclick = function () { MR.cardPanel.search(); };
    MR.$('cardQuery').onkeydown = function (e) { if (e.key === 'Enter') MR.cardPanel.search(); };
    MR.$('btnCardChanges').onclick = function () { MR.cardPanel.loadChanges(); };
    MR.$('btnCardSnapshot').onclick = function () { MR.cardPanel.snapshot(); };
  }
};
