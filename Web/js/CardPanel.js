/* CardPanel — 카드 DB 브라우저 + cdb 갱신 확인
   v1.11.0: 한국어 이름/설명, 분류·속성·종족·레벨·ATK/DEF·출처 필터, 정렬, 페이지,
            카드 상세 모달(이미지·펜듈럼 스케일·링크 마커·한/영 효과). */
window.MR = window.MR || {};

MR.cardPanel = {
  LIMIT: 50,
  THUMBS: true,
  THUMB_URL: 'https://images.ygoprodeck.com/images/cards_small/',
  BIG_URL: 'https://images.ygoprodeck.com/images/cards/',
  state: {
    q: '', kind: '', sub: '', attr: '', race: '', level: '', group: 'official',
    sort: 'relevance', atk_min: '', atk_max: '', def_min: '', def_max: '',
    offset: 0, limit: 50, total: 0,
  },
  _seq: 0,
  _metaLoaded: false,
  _debounce: null,

  /* ---------- 초기화 ---------- */
  load: function () {
    MR.cardPanel.loadChanges();
    if (!MR.cardPanel._metaLoaded) {
      MR.cardPanel.init();
    } else {
      MR.cardPanel.search(MR.cardPanel.state.offset);
    }
  },

  init: async function () {
    var r = await MR.api('GET', '/api/cards/meta');
    if (r.status === 200 && r.data) {
      MR.cardPanel.fillFilters(r.data);
      MR.cardPanel._metaLoaded = true;
      var d = r.data;
      var koCount = 0;
      (d.groups || []).forEach(function (g) { if (g.key === 'official') koCount = g.count; });
      MR.$('cardHint').textContent =
        '전체 ' + d.total.toLocaleString() + '장 · 공식 ' + koCount.toLocaleString() + '장' +
        (d.ko ? ' · 한국어 DB' : ' · 한국어 이름 없음');
    }
    MR.cardPanel.search(0);
  },

  fillFilters: function (meta) {
    function fill(id, items, keyField, labelField) {
      var el = MR.$(id);
      if (!el) return;
      var first = el.options[0] ? el.options[0].outerHTML : '';
      el.innerHTML = first + items.map(function (it) {
        return '<option value="' + MR.esc(String(it[keyField])) + '">' +
          MR.esc(it[labelField]) + '</option>';
      }).join('');
    }
    fill('cfSub', meta.subs || [], 'key', 'label');
    var attrs = (meta.attrs || []).map(function (a) { return { code: a.code, label: a.label }; });
    fill('cfAttr', attrs, 'code', 'label');
    var races = (meta.races || []).map(function (a) { return { code: a.code, label: a.label }; });
    fill('cfRace', races, 'code', 'label');
    var groups = (meta.groups || []).filter(function (g) { return g.key; });
    fill('cfGroup', groups, 'key', 'label');
    // 레벨 1..13
    var lv = MR.$('cfLevel');
    if (lv) {
      var html = '<option value="">전체</option>';
      for (var i = 1; i <= 13; i++) html += '<option value="' + i + '">' + i + '</option>';
      lv.innerHTML = html;
    }
    MR.cardPanel.applyStateToDom();
  },

  applyStateToDom: function () {
    var s = MR.cardPanel.state;
    function set(id, v) { var el = MR.$(id); if (el) el.value = v; }
    set('cardQuery', s.q); set('cfKind', s.kind); set('cfSub', s.sub); set('cfAttr', s.attr);
    set('cfRace', s.race); set('cfLevel', s.level); set('cfGroup', s.group); set('cfSort', s.sort);
    set('cfAtkMin', s.atk_min); set('cfAtkMax', s.atk_max); set('cfDefMin', s.def_min); set('cfDefMax', s.def_max);
  },

  readFilters: function () {
    var s = MR.cardPanel.state;
    function val(id) { var el = MR.$(id); return el ? String(el.value || '').trim() : ''; }
    s.q = val('cardQuery');
    s.kind = val('cfKind'); s.sub = val('cfSub'); s.attr = val('cfAttr'); s.race = val('cfRace');
    s.level = val('cfLevel'); s.group = val('cfGroup'); s.sort = val('cfSort') || 'relevance';
    s.atk_min = val('cfAtkMin'); s.atk_max = val('cfAtkMax');
    s.def_min = val('cfDefMin'); s.def_max = val('cfDefMax');
  },

  reset: function () {
    var s = MR.cardPanel.state;
    s.q = ''; s.kind = ''; s.sub = ''; s.attr = ''; s.race = ''; s.level = '';
    s.group = 'official'; s.sort = 'relevance';
    s.atk_min = ''; s.atk_max = ''; s.def_min = ''; s.def_max = '';
    s.offset = 0;
    MR.cardPanel.applyStateToDom();
    MR.cardPanel.search(0);
  },

  /* ---------- 검색 ---------- */
  buildQuery: function () {
    var s = MR.cardPanel.state;
    var parts = [];
    function add(k, v) {
      if (v !== '' && v !== null && v !== undefined) {
        parts.push(encodeURIComponent(k) + '=' + encodeURIComponent(v));
      }
    }
    add('q', s.q); add('kind', s.kind); add('sub', s.sub); add('attr', s.attr); add('race', s.race);
    add('level', s.level); add('atk_min', s.atk_min); add('atk_max', s.atk_max);
    add('def_min', s.def_min); add('def_max', s.def_max); add('group', s.group);
    add('sort', s.sort); add('limit', s.limit); add('offset', s.offset);
    return '/api/cards?' + parts.join('&');
  },

  search: function (offset) {
    var s = MR.cardPanel.state;
    MR.cardPanel.readFilters();
    if (offset !== undefined && offset !== null) s.offset = Math.max(0, offset);
    var seq = ++MR.cardPanel._seq;
    var body = MR.$('cardBody');
    if (!body) return;
    if (!body.children.length) {
      body.innerHTML = '<tr class="loading"><td colspan="6">불러오는 중…</td></tr>';
    }
    MR.api('GET', MR.cardPanel.buildQuery()).then(function (r) {
      if (seq !== MR.cardPanel._seq) return;
      if (r.status !== 200 || !r.data) {
        body.innerHTML = '<tr><td colspan="6" class="muted">카드 목록을 불러오지 못했습니다 (' +
          MR.esc(String(r.status)) + ')</td></tr>';
        return;
      }
      var d = r.data;
      s.total = d.total || 0;
      s.offset = d.offset || 0;
      MR.cardPanel.render(d.items || []);
    });
  },

  fmtStat: function (v) {
    if (v === null || v === undefined) return '—';
    return v < 0 ? '?' : String(v);
  },

  statCell: function (x) {
    if (!(x.type & 1)) return '—';
    var atk = MR.cardPanel.fmtStat(x.atk);
    if (x.type & 0x4000000) return atk + ' / —';
    return atk + ' / ' + MR.cardPanel.fmtStat(x.def);
  },

  levelCell: function (x) {
    if (!(x.type & 1)) return '—';
    var label = x.level_mode === 'link' ? '링크 ' + x.level :
      x.level_mode === 'rank' ? '랭크 ' + x.level : 'Lv ' + x.level;
    if (x.lscale !== null && x.lscale !== undefined) {
      label += ' <span class="muted">P ' + x.lscale + '/' + x.rscale + '</span>';
    }
    if (x.markers) label += ' <span class="lmark" title="링크 마커">' + MR.esc(x.markers) + '</span>';
    return label;
  },

  thumb: function (id) {
    if (!MR.cardPanel.THUMBS) return '';
    var s = String(id || '');
    if (!/^\d+$/.test(s)) return '';
    return '<span class="thumb"><img loading="lazy" decoding="async" referrerpolicy="no-referrer" alt="" src="' +
      MR.cardPanel.THUMB_URL + s + '.jpg"></span>';
  },

  render: function (items) {
    var s = MR.cardPanel.state;
    var body = MR.$('cardBody');
    MR.$('cardCount').textContent = '(총 ' + s.total.toLocaleString() + '장)';
    if (!items.length) {
      body.innerHTML = '<tr><td colspan="6" class="muted">조건에 맞는 카드가 없습니다.</td></tr>';
    } else {
      body.innerHTML = items.map(function (x) {
        var main = x.name_ko || x.name;
        var sub = '#' + x.id + (x.name_ko && x.name && x.name_ko !== x.name ? ' · ' + x.name : '');
        var attrRace = [x.attr, x.race].filter(Boolean).join(' · ') || '—';
        return '<tr class="crow" data-cid="' + x.id + '" tabindex="0" role="button" title="클릭하여 상세 보기">' +
          '<td><span class="cellname">' + MR.cardPanel.thumb(x.id) +
          '<span class="cnamestack"><span class="t">' + MR.esc(main) + '</span>' +
          '<span class="tsub">' + MR.esc(sub) + '</span></span></span></td>' +
          '<td class="nowrap">' + MR.esc(x.kind || '?') + '</td>' +
          '<td class="nowrap muted">' + MR.esc(attrRace) + '</td>' +
          '<td class="nowrap">' + MR.cardPanel.levelCell(x) + '</td>' +
          '<td class="nowrap num">' + MR.esc(MR.cardPanel.statCell(x)) + '</td>' +
          '<td class="tight" title="' + MR.esc((x.src || '') + (x.mtime ? ' · ' + x.mtime : '')) + '">' +
          MR.esc(x.src || '') + '</td></tr>';
      }).join('');
    }

    Array.prototype.forEach.call(body.querySelectorAll('.thumb img'), function (im) {
      im.onerror = function () {
        var p = im.parentNode;
        if (p) { p.className = 'thumb noimg'; }
        im.remove();
      };
    });

    var openDetail = function (cid) { MR.cardPanel.detail(cid); };
    Array.prototype.forEach.call(body.querySelectorAll('tr[data-cid]'), function (tr) {
      tr.onclick = function () { openDetail(tr.getAttribute('data-cid')); };
      tr.onkeydown = function (e) {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openDetail(tr.getAttribute('data-cid')); }
      };
    });

    MR.cardPanel.renderPager();
  },

  pagerHtml: function () {
    var s = MR.cardPanel.state;
    if (!s.total) return '';
    var pages = Math.max(1, Math.ceil(s.total / s.limit));
    var page = Math.floor(s.offset / s.limit) + 1;
    var from = s.offset + 1;
    var to = Math.min(s.total, s.offset + s.limit);
    return '<span class="pinfo">' + from.toLocaleString() + '–' + to.toLocaleString() +
      ' / ' + s.total.toLocaleString() + '장</span>' +
      '<button class="sm" data-pg="first"' + (page <= 1 ? ' disabled' : '') + ' aria-label="처음">«</button>' +
      '<button class="sm" data-pg="prev"' + (page <= 1 ? ' disabled' : '') + '>‹ 이전</button>' +
      '<span class="pinfo">' + page + ' / ' + pages + '</span>' +
      '<button class="sm" data-pg="next"' + (page >= pages ? ' disabled' : '') + '>다음 ›</button>' +
      '<button class="sm" data-pg="last"' + (page >= pages ? ' disabled' : '') + ' aria-label="끝">»</button>';
  },

  renderPager: function () {
    var s = MR.cardPanel.state;
    var pages = Math.max(1, Math.ceil(s.total / s.limit));
    var page = Math.floor(s.offset / s.limit) + 1;
    var html = MR.cardPanel.pagerHtml();
    ['cardPagerTop', 'cardPager'].forEach(function (id) {
      var el = MR.$(id);
      if (!el) return;
      el.innerHTML = html;
      Array.prototype.forEach.call(el.querySelectorAll('button[data-pg]'), function (b) {
        b.onclick = function () {
          var act = b.getAttribute('data-pg');
          var target = page;
          if (act === 'first') target = 1;
          else if (act === 'prev') target = page - 1;
          else if (act === 'next') target = page + 1;
          else if (act === 'last') target = pages;
          target = Math.max(1, Math.min(pages, target));
          MR.cardPanel.search((target - 1) * s.limit);
        };
      });
    });
  },

  /* ---------- 상세 ---------- */
  detail: async function (cid) {
    var r = await MR.api('GET', '/api/cards/' + cid);
    if (r.status !== 200 || !r.data) { MR.cardPanel.toast('상세 조회 실패 (' + r.status + ')'); return; }
    var d = r.data;
    var modal = MR.$('cardModal');
    if (!modal) return;
    MR.$('cmTitle').textContent = d.name_ko || d.name || ('#' + d.id);
    MR.$('cmSub').textContent = (d.name_ko && d.name && d.name_ko !== d.name ? d.name + ' · ' : '') + '#' + d.id;

    var isMonster = !!(d.type & 1);
    var kind = d.kind || '?';
    var tags = '<span class="tag">' + MR.esc(kind) + '</span>';
    if (d.attr) tags += '<span class="tag">' + MR.esc(d.attr) + '</span>';
    if (d.race) tags += '<span class="tag">' + MR.esc(d.race) + '</span>';
    if (isMonster) {
      var lv = d.level_mode === 'link' ? '링크 ' + d.level :
        d.level_mode === 'rank' ? '랭크 ' + d.level : '레벨 ' + d.level;
      tags += '<span class="tag">' + MR.esc(lv) + '</span>';
      if (d.lscale !== null && d.lscale !== undefined) {
        tags += '<span class="tag">펜듈럼 ' + d.lscale + '/' + d.rscale + '</span>';
      }
      if (d.markers) tags += '<span class="tag">마커 ' + MR.esc(d.markers) + '</span>';
    }

    var rows = '';
    rows += '<dt>종류</dt><dd>' + MR.esc(kind) + '</dd>';
    if (isMonster) {
      rows += '<dt>속성 / 종족</dt><dd>' + MR.esc([d.attr, d.race].filter(Boolean).join(' · ') || '—') + '</dd>';
      rows += '<dt>ATK / DEF</dt><dd>' + (d.type & 0x4000000
        ? MR.esc(MR.cardPanel.fmtStat(d.atk)) + ' / — (링크)'
        : MR.esc(MR.cardPanel.fmtStat(d.atk)) + ' / ' + MR.esc(MR.cardPanel.fmtStat(d.def))) + '</dd>';
    }
    var cdb = d.cdb || {};
    rows += '<dt>출처</dt><dd>' + MR.esc(cdb.name || d.src || '?') +
      (cdb.mtime ? ' <span class="muted">' + MR.esc(cdb.mtime) + '</span>' : '') + '</dd>';

    var descKo = (d.desc_ko || '').trim();
    var descEn = (d.desc || '').trim();
    var descHtml = '';
    if (descKo) descHtml += '<div class="cdesc">' + MR.esc(descKo) + '</div>';
    if (descEn && descEn !== descKo) {
      descHtml += '<div class="cdesc en">' + (descKo ? '<span class="clabel">English</span>' : '') +
        MR.esc(descEn) + '</div>';
    }
    if (!descHtml) descHtml = '<div class="muted">효과 문구가 없습니다.</div>';

    var strs = [];
    for (var i = 1; i <= 16; i++) {
      var v = d['str' + i];
      if (v) strs.push('<div class="cstr"><b>#' + i + '</b> ' + MR.esc(v) + '</div>');
    }
    var strHtml = strs.length
      ? '<details class="cstrs"><summary>보조 문자열 ' + strs.length + '개</summary>' + strs.join('') + '</details>'
      : '';

    MR.$('cmBody').innerHTML =
      '<div class="cardmodal-grid">' +
        '<div class="cm-imgwrap"><span class="thumb big" id="cmImgWrap">' +
          '<img id="cmImg" alt="" referrerpolicy="no-referrer" src="' +
          MR.cardPanel.BIG_URL + encodeURIComponent(String(d.id)) + '.jpg"></span></div>' +
        '<div>' +
          '<div class="cardmodal-tags">' + tags + '</div>' +
          '<dl class="cstats">' + rows + '</dl>' +
          descHtml + strHtml +
        '</div>' +
      '</div>';

    var im = MR.$('cmImg');
    if (im) {
      im.onerror = function () {
        if (im.getAttribute('data-small') !== '1') {
          im.setAttribute('data-small', '1');
          im.src = MR.cardPanel.THUMB_URL + d.id + '.jpg';
        } else {
          var wrap = MR.$('cmImgWrap');
          if (wrap) wrap.className = 'thumb big noimg';
          im.remove();
        }
      };
    }
    modal.classList.add('on');
  },

  closeDetail: function () {
    var modal = MR.$('cardModal');
    if (modal) modal.classList.remove('on');
  },

  toast: function (text) {
    var el = MR.$('cardHint');
    if (el) el.textContent = text;
  },

  /* ---------- cdb 갱신 확인 ---------- */
  loadChanges: async function () {
    var r = await MR.api('GET', '/api/cards/changes');
    if (r.status !== 200 || !r.data) { MR.$('cardChangeSummary').textContent = '조회 실패'; return; }
    var d = r.data;
    MR.$('cardFiles').innerHTML = (d.files || []).map(function (f) {
      return '<tr><td><code>' + MR.esc(f.name) + '</code></td><td>' + MR.size(f.bytes) +
        '</td><td class="muted">' + MR.esc(f.mtime || '') + '</td></tr>';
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

  snapshot: async function () {
    var r = await MR.api('POST', '/api/cards/snapshot', {});
    MR.$('cardChangeSummary').textContent = (r.status === 200 && r.data && r.data.ok)
      ? '스냅샷 저장됨' : '스냅샷 실패';
    MR.cardPanel.loadChanges();
  },

  bind: function () {
    var btn = MR.$('btnCardSearch');
    if (btn) btn.onclick = function () { MR.cardPanel.search(0); };
    var q = MR.$('cardQuery');
    if (q) {
      q.onkeydown = function (e) { if (e.key === 'Enter') MR.cardPanel.search(0); };
      q.oninput = function () {
        clearTimeout(MR.cardPanel._debounce);
        MR.cardPanel._debounce = setTimeout(function () { MR.cardPanel.search(0); }, 350);
      };
    }
    var reset = MR.$('btnCardReset');
    if (reset) reset.onclick = function () { MR.cardPanel.reset(); };
    ['cfKind', 'cfSub', 'cfAttr', 'cfRace', 'cfLevel', 'cfGroup', 'cfSort'].forEach(function (id) {
      var el = MR.$(id);
      if (el) el.onchange = function () { MR.cardPanel.search(0); };
    });
    ['cfAtkMin', 'cfAtkMax', 'cfDefMin', 'cfDefMax'].forEach(function (id) {
      var el = MR.$(id);
      if (el) {
        el.onchange = function () { MR.cardPanel.search(0); };
        el.onkeydown = function (e) { if (e.key === 'Enter') MR.cardPanel.search(0); };
      }
    });
    var snap = MR.$('btnCardSnapshot');
    if (snap) snap.onclick = function () { MR.cardPanel.snapshot(); };
    var chg = MR.$('btnCardChanges');
    if (chg) chg.onclick = function () { MR.cardPanel.loadChanges(); };

    var close = MR.$('cmClose');
    if (close) close.onclick = function () { MR.cardPanel.closeDetail(); };
    var modal = MR.$('cardModal');
    if (modal) modal.onclick = function (e) { if (e.target === modal) MR.cardPanel.closeDetail(); };
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') MR.cardPanel.closeDetail();
    });
  }
};
