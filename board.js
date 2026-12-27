/* 活动库存监控 · OPPO —— 前端逻辑 */
(function () {
  'use strict';

  var S = {
    items: [],
    snaps: {},        // sid -> snapshot
    cfg: { muted: [], monitored: {} },
    hasToken: false,
    hasDing: false,
    filter: 'all',
    q: '',
    cur: null,
    busy: false,
    liveErr: null,
    now: Math.floor(Date.now() / 1000)
  };

  var $ = function (id) { return document.getElementById(id); };
  var esc = function (s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c];
    });
  };
  var fmt = function (n) {
    if (n == null || isNaN(n)) return '—';
    return Number(n).toLocaleString('en-US');
  };
  var pad = function (n) { return String(n).padStart(2, '0'); };

  function parseDate(s) {
    if (!s) return null;
    var m = String(s).match(/^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?/);
    if (!m) return null;
    return new Date(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0), +(m[6] || 0));
  }
  function ago(ts) {
    if (!ts) return '尚未查询';
    var s = Math.max(0, Math.floor(Date.now() / 1000) - ts);
    if (s < 10) return '刚刚刷新';
    if (s < 60) return s + ' 秒前';
    if (s < 3600) return Math.floor(s / 60) + ' 分钟前';
    if (s < 86400) return Math.floor(s / 3600) + ' 小时前';
    return Math.floor(s / 86400) + ' 天前';
  }
  function fmtRange(a) {
    var s = parseDate(a.start), e = parseDate(a.end);
    if (!s || !e) return '';
    var t = pad(s.getMonth() + 1) + '/' + pad(s.getDate()) + ' ~ ' + pad(e.getMonth() + 1) + '/' + pad(e.getDate());
    var days = Math.ceil((e.getTime() - Date.now()) / 86400000);
    if (days >= 0) t += '（剩 ' + days + ' 天）';
    else t += '（已结束）';
    return t;
  }
  function fmtProb(p) {
    if (p == null || p === '') return '';
    var v = parseFloat(p);
    if (isNaN(v)) return String(p);
    var pct = v * 100;
    var s = pct.toFixed(5).replace(/\.?0+$/, '');
    if (s === '0') s = '0';
    return s + '%';
  }
  function isChance(p) {
    return /抽奖机会|抽奖次数|抽奖券/.test(p.name || '');
  }

  // ---------- 数据合并 ----------
  function getSnap(sid) { return S.snaps[sid] || null; }

  function mergePrizes(a) {
    var snap = getSnap(a.sid);
    var stat = {};
    (a.awards || []).forEach(function (x) { stat[x.name] = x; });
    var out = [], seen = {};
    if (snap && snap.prizes && snap.prizes.length) {
      snap.prizes.forEach(function (p) {
        var st = stat[p.name] || {};
        var o = {
          name: p.name,
          left: p.left,
          prev: p.prev,
          store: (p.store != null ? p.store : st.store),
          prob: p.prob || st.prob || '',
          type: p.type != null ? p.type : st.type,
          id: p.id
        };
        o.chance = isChance(o);
        out.push(o); seen[p.name] = 1;
      });
    }
    (a.awards || []).forEach(function (x) {
      if (seen[x.name]) return;
      if (!(snap && snap.prizes && snap.prizes.length) || /抽奖机会|抽奖次数/.test(x.name)) {
        out.push({ name: x.name, left: null, prev: null, store: x.store, prob: x.prob, type: x.type, chance: isChance(x) });
      }
    });
    return out;
  }

  function isEnded(a) {
    var e = parseDate(a.end);
    return !!(e && e.getTime() < Date.now());
  }
  function actStatus(a) {
    if (S.cfg.muted.indexOf(a.sid) >= 0) return 'muted';
    if (isEnded(a)) return 'ended';
    var snap = getSnap(a.sid);
    if (!snap || !snap.ok) return 'unk';
    var ps = mergePrizes(a);
    var hasLeft = ps.some(function (p) { return p.left != null && p.left > 0 && !/谢谢参与/.test(p.name); });
    var anyLeft = ps.some(function (p) { return p.left != null; });
    if (!anyLeft) return 'unk';
    return hasLeft ? 'has' : 'none';
  }

  function monList(sid) { return (S.cfg.monitored || {})[sid] || []; }

  // 当前筛选 + 搜索 + 排序后的可见列表（列表和详情弹层共用，保证编号一致）
  function visibleList() {
    var muted = S.cfg.muted || [];
    var q = (S.q || '').trim().toLowerCase();
    var all = S.items.slice();
    var list = all.filter(function (a) {
      var st = actStatus(a);
      if (S.filter === 'muted') { if (st !== 'muted') return false; }
      else {
        if (st === 'muted') return false;
        if (S.filter === 'stock' && st !== 'has') return false;
        if (S.filter === 'empty' && st !== 'none') return false;
        if (S.filter === 'ended') { if (st !== 'ended') return false; }
        else if (st === 'ended' && S.filter !== 'all') return false;
      }
      if (q) {
        var hay = (a.name || '') + ' ' + (a.externalId || '') + ' ' + (a.awards || []).map(function (x) { return x.name; }).join(' ');
        if (hay.toLowerCase().indexOf(q) < 0) return false;
      }
      return true;
    });
    var startTs = function (a) { var d = parseDate(a.start); return d ? d.getTime() : 0; };
    list.sort(function (x, y) {
      var ex = actStatus(x) === 'ended' ? 1 : 0, ey = actStatus(y) === 'ended' ? 1 : 0;
      if (ex !== ey) return ex - ey;
      var sx = startTs(x), sy = startTs(y);
      if (sx !== sy) return sy - sx;
      return (y.updatedAt || 0) - (x.updatedAt || 0);
    });
    return list;
  }

  // ---------- 渲染：列表 ----------
  function renderList() {
    var muted = S.cfg.muted || [];
    var all = S.items.slice();

    // 计数（被屏蔽的活动不算进「全部」——「全部」列表本来就不显示它们）
    var nStock = 0, nEmpty = 0, nEnded = 0, nMuted = 0, nAll = 0;
    all.forEach(function (a) {
      var st = actStatus(a);
      if (st === 'muted') { nMuted++; return; }
      nAll++;
      if (st === 'has') nStock++;
      if (st === 'none') nEmpty++;
      if (st === 'ended') nEnded++;
    });
    $('cAll').textContent = nAll;
    $('cStock').textContent = nStock;
    $('cEmpty').textContent = nEmpty;
    $('cEnded').textContent = nEnded;
    $('cMuted').textContent = nMuted;

    var list = visibleList();

    var box = $('list');
    if (!list.length) {
      box.innerHTML = '<div class="empty">' + (all.length ? '没有符合条件的活动' : '还没有活动，点右上角「＋ 添加」') + '</div>';
      return;
    }
    var html = '';
    list.forEach(function (a, pos) {
      var st = actStatus(a);
      var idx = pos + 1;   // 序号跟随当前排序
      var snap = getSnap(a.sid);
      var ps = mergePrizes(a);
      var mon = monList(a.sid);
      var noPool = !(a.awards && a.awards.length) && !(snap && snap.ok);
      var badge = st === 'has' ? '<span class="cbadge has">有货</span>'
        : st === 'none' ? '<span class="cbadge none">已抽完</span>'
        : st === 'muted' ? '<span class="cbadge muted">已屏蔽</span>'
        : st === 'ended' ? '<span class="cbadge muted">已结束</span>'
        : noPool ? '<span class="cbadge muted">无奖池</span>'
        : '<span class="cbadge unk">待查库存</span>';

      // 奖品摘要：前 3 项（跳谢谢参与，有变化/有货优先）
      var show = ps.filter(function (p) { return !/谢谢参与/.test(p.name); });
      show.sort(function (x, y) {
        var cx = (x.prev != null && x.prev !== x.left) ? 1 : 0, cy = (y.prev != null && y.prev !== y.left) ? 1 : 0;
        return cy - cx;
      });
      show = show.slice(0, 3);
      var prHtml = show.map(function (p) {
        var rt;
        if (p.left != null) {
          rt = p.left === 0 ? '<span class="l done">已抽完</span>'
            : '<span class="l">剩 <b>' + fmt(p.left) + '</b>' + (p.store ? '/' + fmt(p.store) : '') + '</span>';
        } else {
          rt = p.store != null ? '<span class="l">投放 ' + fmt(p.store) + ' 件</span>' : '<span class="l">—</span>';
        }
        return '<div class="cp"><span class="n">' + esc(p.name) + '</span>' + rt + '</div>';
      }).join('');

      var foot = [];
      if (mon.length) foot.push('<span class="mon">监控 ' + mon.length + ' 项</span>');
      if (snap && snap.ok) foot.push('实时 ' + ago(snap.at) + '（' + snap.elapsed + 's）');
      else foot.push(noPool ? '页面里没有奖池配置' : '未查实时库存');
      foot.push('<span style="margin-left:auto">详情 ›</span>');

      html += '<div class="card' + (st === 'muted' || st === 'ended' ? ' muted' : '') + '" data-sid="' + esc(a.sid) + '">'

        + '<div class="crow"><span class="cidx">#' + idx + '</span><div class="cname">' + esc(a.name || a.sid) + '</div>' + badge + '</div>'
        + '<div class="cmeta"><span>ID ' + esc(a.externalId || '—') + '</span><span>' + (ps.length) + ' 项奖品</span><span>' + esc(fmtRange(a).replace(/（.*/, '')) + '</span>'
        + (snap && snap.ok && snap.drawn != null ? '<span>已抽 <b style="color:#374151">' + snap.drawn + '</b> 次</span>' : '')
        + '</div>'
        + (prHtml ? '<div class="cprizes">' + prHtml + '</div>' : '')
        + '<div class="cfoot">' + foot.join('') + '</div>'
        + '</div>';
    });
    box.innerHTML = html;

    // 头部副标题
    var snaps = Object.keys(S.snaps).filter(function (k) { return S.snaps[k] && S.snaps[k].ok; });
    var latest = snaps.map(function (k) { return S.snaps[k].at; }).sort().pop();
    $('subInfo').textContent = all.length + ' 个活动 · ' + snaps.length + ' 个已实时 · '
      + (latest ? '最近更新 ' + ago(latest) : '还没有实时数据') + ' · ' + (S.hasToken ? '凭证已配置' : '未配置凭证')
      + (S.cloud && S.cloud.at ? ' · 云同步 ' + ago(S.cloud.at) : '');
  }

  // ---------- 渲染：详情弹层 ----------
  var ICO = {
    bolt: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M13 2 4 14h7l-1 8 9-12h-7l1-8z"/></svg>',
    open: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 4h6v6"/><path d="M20 4 10 14"/><path d="M19 13v6a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h6"/></svg>',
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a1 1 0 0 1 1-1h10"/></svg>',
    ban: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/><path d="M5.6 5.6 18.4 18.4"/></svg>',
    phone: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="7" y="2.5" width="10" height="19" rx="2.5"/><path d="M11 18.5h2"/></svg>'
  };

  function findAct(sid) {
    for (var i = 0; i < S.items.length; i++) if (S.items[i].sid === sid) return S.items[i];
    return null;
  }

  function liveStatHtml(a) {
    if (S.busy) return '<div class="live-stat ok"><span class="spin" style="border-color:rgba(0,0,0,.15);border-top-color:#0f8a5c"></span>正在查询实时库存…</div>';
    if (S.liveErr) {
      return '<div class="live-stat err"><span class="ld"></span>' + esc(S.liveErr) + '</div>';
    }
    var snap = getSnap(a.sid);
    if (snap && snap.ok) {
      return '<div class="live-stat ok"><span class="ld"></span>实时库存（耗时 ' + snap.elapsed + 's，' + ago(snap.at) + '）</div>';
    }
    return '<div class="live-stat"><span class="ld"></span>尚未查询实时库存 · 点「实时查库存」单次查询</div>';
  }

  function prizeRowHtml(p, i, mon) {
    var cls = ['prow'];
    if (p.left === 0) cls.push('done');
    if (p.chance) cls.push('chance');
    if (p.prev != null && p.left != null && p.prev !== p.left) cls.push('chg');
    var prob = fmtProb(p.prob);
    var meta = '';
    if (prob) meta += '<span class="pprob">' + esc(prob) + '</span>';
    if (p.left != null && p.left > 0) {
      meta += '<span class="pleft">剩 <b>' + fmt(p.left) + '</b>' + (p.store != null ? '<em>/' + fmt(p.store) + ' 件</em>' : ' 件') + '</span>';
    } else if (p.left == null && p.store != null) {
      meta += '<span class="pleft"><em>投放 ' + fmt(p.store) + ' 件</em></span>';
    }
    if (p.left === 0) {
      meta += '<span class="pbadge sold">已抽完（共 ' + (p.store != null ? fmt(p.store) : '?') + '）</span>';
    } else if (p.left != null || p.store != null) {
      var on = mon.indexOf(p.name) >= 0;
      meta += '<button class="pbadge' + (on ? ' on' : '') + '" data-mon="' + esc(p.name) + '" data-mon-on="' + (on ? '0' : '1') + '">' + (on ? '监控中' : '未监控') + '</button>';
    }
    if (p.prev != null && p.left != null && p.prev !== p.left) {
      meta += '<span class="pdelta' + (p.left > p.prev ? ' up' : '') + '">' + fmt(p.prev) + '→' + fmt(p.left) + '</span>';
    }
    return '<div class="' + cls.join(' ') + '">'
      + '<div class="pnum">' + (i + 1) + '</div>'
      + '<div class="pname" title="' + esc(p.name) + '">' + esc(p.name) + '</div>'
      + '<div class="pmeta">' + meta + '</div>'
      + '</div>';
  }

  function renderSheet() {
    var a = findAct(S.cur);
    if (!a) return;
    var all = S.items;
    var idx = 0;
    try {
      var lst = visibleList();   // 与列表同一筛选 + 排序，编号保持一致
      for (var i = 0; i < lst.length; i++) if (lst[i].sid === a.sid) { idx = i + 1; break; }
      if (!idx) {
        // 被当前筛选/搜索隐藏的活动：退回全量排序编号
        var stTs = function (x) { var d = parseDate(x.start); return d ? d.getTime() : 0; };
        var full = S.items.slice().sort(function (x, y) {
          var ex = actStatus(x) === 'ended' ? 1 : 0, ey = actStatus(y) === 'ended' ? 1 : 0;
          if (ex !== ey) return ex - ey;
          var sx = stTs(x), sy = stTs(y);
          if (sx !== sy) return sy - sx;
          return (y.updatedAt || 0) - (x.updatedAt || 0);
        });
        for (var j = 0; j < full.length; j++) if (full[j].sid === a.sid) { idx = j + 1; break; }
      }
    } catch (e) { idx = all.indexOf(a) + 1; }
    var mon = monList(a.sid);
    var muted = S.cfg.muted.indexOf(a.sid) >= 0;
    var snap = getSnap(a.sid);
    var ps = mergePrizes(a).filter(function (p) { return !/谢谢参与/.test(p.name); });
    var drawn = snap && snap.ok ? snap.drawn : null;

    // 短名：去掉书名号里的副标题部分，取前 16 字
    var nm = (a.name || a.sid).replace(/^《/, '').split(/》[^《]*$/).join('');
    var short = (a.name || a.sid).length > 18 ? (a.name || a.sid).slice(0, 18) + '…' : (a.name || a.sid);

    var html = ''
      + '<div class="s-head">'
      +   '<span class="s-idx">#' + idx + '</span>'
      +   '<span class="s-short">' + esc(short) + '</span>'
      +   '<span class="pill mon">监控 ' + mon.length + ' 项</span>'
      +   '<button class="s-x" id="sheetX" aria-label="关闭">✕</button>'
      + '</div>'
      + '<h2 class="s-title">' + esc(a.name || a.sid) + '</h2>'
      + '<div class="s-meta">'
      +   (fmtRange(a) ? '<span>' + esc(fmtRange(a)) + '</span>' : '')
      +   (drawn != null ? '<span>已抽 <b>' + drawn + '</b> 次</span>' : '')
      +   '<span>ID ' + esc(a.externalId || '—') + '</span>'
      + '</div>'
      + '<div class="btns">'
      +   '<button class="btn dark" id="liveBtn">' + ICO.bolt + '<span>实时查库存</span></button>'
      +   '<button class="btn" id="openBtn">' + ICO.open + '<span>打开活动</span></button>'
      +   '<button class="btn" id="copyBtn">' + ICO.copy + '<span>复制跳转链接</span></button>'
      +   '<button class="btn danger" id="muteBtn">' + ICO.ban + '<span>' + (muted ? '取消屏蔽' : '屏蔽整场') + '</span></button>'
      + '</div>'
      + '<button class="btn green full" id="wakeBtn">' + ICO.phone + '<span>直接唤起 OPPO 游戏中心 App 进活动</span></button>'
      + '<div id="liveStatWrap">' + liveStatHtml(a) + '</div>'
      + '<div class="prizes">' + ps.map(function (p, i) { return prizeRowHtml(p, i, mon); }).join('') + '</div>';

    $('sheetBody').innerHTML = html;

    $('sheetX').onclick = closeSheet;
    $('liveBtn').onclick = doLive;
    $('openBtn').onclick = function () { window.open(a.url, '_blank'); };
    $('copyBtn').onclick = function () { copyText(a.url); };
    $('muteBtn').onclick = function () { doMute(a.sid, !muted); };
    $('wakeBtn').onclick = function () { doWake(a); };

    var badges = $('sheetBody').querySelectorAll('[data-mon]');
    for (var i = 0; i < badges.length; i++) {
      badges[i].onclick = function () {
        doMonitor(a.sid, this.getAttribute('data-mon'), this.getAttribute('data-mon-on') === '1');
      };
    }
  }

  function refreshLiveStat() {
    var a = findAct(S.cur);
    var w = $('liveStatWrap');
    if (a && w) w.innerHTML = liveStatHtml(a);
  }

  function openSheet(sid) {
    S.cur = sid;
    S.liveErr = null;
    $('sheetWrap').classList.remove('hidden');
    document.body.style.overflow = 'hidden';
    renderSheet();
    $('sheetBody').scrollTop = 0;
  }
  function closeSheet() {
    $('sheetWrap').classList.add('hidden');
    document.body.style.overflow = '';
    S.cur = null;
  }

  // ---------- 操作 ----------
  function post(path, body) {
    return fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) })
      .then(function (r) { return r.json(); });
  }

  function doLive() {
    if (S.busy || !S.cur) return;
    var sid = S.cur;
    S.busy = true; S.liveErr = null;
    renderSheet();
    var t0 = Date.now();
    post('/api/live', { sid: sid }).then(function (res) {
      S.busy = false;
      if (res && res.ok) {
        S.snaps[sid] = res;
        renderSheet();
        toast('已实时更新 (' + res.elapsed + 's)');
        load(true);
      } else {
        var msg = (res && res.msg) || '查询失败';
        S.liveErr = '查询失败：' + msg;
        renderSheet();
        toast(msg);
        if (res && res.code === 'need_token') openModal('tokenModal');
      }
    }).catch(function (e) {
      S.busy = false;
      S.liveErr = '查询失败：网络错误';
      renderSheet();
      toast('网络错误');
    });
  }

  function doMonitor(sid, name, on) {
    post('/api/monitor', { sid: sid, prize: name, on: on }).then(function (res) {
      if (!res.ok) return;
      S.cfg.monitored = S.cfg.monitored || {};
      S.cfg.monitored[sid] = res.monitored;
      if (!res.monitored.length) delete S.cfg.monitored[sid];
      renderSheet();
      renderList();
      toast(on ? '已开始监控：变化时会通知' : '已取消监控');
    });
  }

  function doMute(sid, on) {
    post('/api/mute', { sid: sid, on: on }).then(function (res) {
      if (!res.ok) return;
      S.cfg.muted = res.muted;
      closeSheet();
      renderList();
      toast(on ? '已屏蔽整场 · 可在「已屏蔽」恢复' : '已取消屏蔽');
    });
  }

  function doWake(a) {
    toast('正在唤起 OPPO 游戏中心…');
    post('/api/wake', { sid: a.sid }).then(function (res) {
      if (!res.ok && res.deep) {
        try { location.href = res.deep; } catch (e) {}
      }
    }).catch(function () {
      try { location.href = 'oaps://gc/web?u=' + a.url; } catch (e) {}
    });
  }

  function copyText(t) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(t).then(function () { toast('已复制跳转链接'); })
        .catch(function () { fallbackCopy(t); });
    } else fallbackCopy(t);
  }
  function fallbackCopy(t) {
    try {
      var ta = document.createElement('textarea');
      ta.value = t; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select(); document.execCommand('copy');
      document.body.removeChild(ta);
      toast('已复制跳转链接');
    } catch (e) { toast('复制失败'); }
  }

  var toastTimer = null;
  function toast(msg) {
    var el = $('toast');
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.classList.remove('show'); }, 2400);
  }

  function openModal(id) { $(id).classList.remove('hidden'); }
  function closeModal(id) { $(id).classList.add('hidden'); }

  // ---------- 加载 ----------
  function load(silent) {
    return fetch('/api/list').then(function (r) { return r.json(); }).then(function (res) {
      if (!res.ok) return;
      S.items = res.items || [];
      S.cfg = res.config || { muted: [], monitored: {} };
      S.hasToken = !!res.hasToken;
      S.hasDing = !!res.hasDing;
      S.cloud = res.cloud || null;
      S.snaps = {};
      S.items.forEach(function (a) { if (a.snap) S.snaps[a.sid] = a.snap; });
      renderList();
      if (S.cur) renderSheet();
      // 凭证按钮状态
      var b = $('btnToken');
      b.classList.toggle('on', S.hasToken);
      $('btnDing').classList.toggle('on', S.hasDing);
    }).catch(function () {
      if (!silent) $('list').innerHTML = '<div class="empty">连接服务失败，请确认 server.py 在运行</div>';
    });
  }

  // ---------- 事件绑定 ----------
  $('search').addEventListener('input', function () { S.q = this.value; renderList(); });

  $('chips').addEventListener('click', function (e) {
    var b = e.target.closest('.chip');
    if (!b) return;
    S.filter = b.getAttribute('data-f');
    Array.prototype.forEach.call(this.querySelectorAll('.chip'), function (c) { c.classList.toggle('on', c === b); });
    renderList();
  });

  $('list').addEventListener('click', function (e) {
    var c = e.target.closest('.card');
    if (c) openSheet(c.getAttribute('data-sid'));
  });

  $('sheetMask').onclick = closeSheet;

  $('btnToken').onclick = function () {
    $('tokenInput').value = '';
    openModal('tokenModal');
  };
  $('tokenOk').onclick = function () {
    var v = $('tokenInput').value.trim();
    if (!v) { toast('请输入凭证'); return; }
    post('/api/token', { token: v }).then(function (res) {
      S.hasToken = !!res.hasToken;
      $('btnToken').classList.toggle('on', S.hasToken);
      if (res.ok) {
        closeModal('tokenModal');
        renderList();
        toast('凭证已保存（验证通过），开始巡检…');
        doScan();
      } else {
        toast(res.msg || '凭证无效');
      }
    });
  };
  $('tokenClear').onclick = function () {
    post('/api/token', { token: '' }).then(function (res) {
      S.hasToken = false; closeModal('tokenModal'); $('btnToken').classList.remove('on'); renderList(); toast('已清除凭证');
    });
  };

  $('btnDing').onclick = function () {
    $('dingWebhook').value = ''; $('dingSecret').value = '';
    openModal('dingModal');
  };
  $('dingOk').onclick = function () {
    var wh = $('dingWebhook').value.trim(), se = $('dingSecret').value.trim();
    if (!wh) { toast('请填 webhook'); return; }
    post('/api/dingtalk', { webhook: wh, secret: se }).then(function (res) {
      if (res.ok) {
        S.hasDing = true; $('btnDing').classList.add('on');
        closeModal('dingModal'); toast('已保存，钉钉推送已开启');
      } else toast(res.msg || '保存失败');
    });
  };
  $('dingClear').onclick = function () {
    post('/api/dingtalk', { webhook: '', secret: '' }).then(function () {
      S.hasDing = false; $('btnDing').classList.remove('on');
      closeModal('dingModal'); toast('已清除钉钉配置');
    });
  };
  $('dingTest').onclick = function () {
    var wh = $('dingWebhook').value.trim(), se = $('dingSecret').value.trim();
    var save = wh ? post('/api/dingtalk', { webhook: wh, secret: se }) : Promise.resolve({ ok: true });
    save.then(function (r0) {
      if (!r0.ok) { toast(r0.msg || '保存失败'); return; }
      if (wh) { S.hasDing = true; $('btnDing').classList.add('on'); }
      toast('发送中…');
      post('/api/dingtalk/test', {}).then(function (r) {
        toast(r.ok ? '测试消息已发送，看钉钉群' : ('发送失败：' + (r.msg || '')));
      });
    });
  };

  $('btnAdd').onclick = function () {
    $('addInput').value = '';
    $('recBox').innerHTML = '';
    $('recFile').value = '';
    openModal('addModal');
  };

  // ---- 截图识别活动 ----
  $('recBtn').onclick = function () { $('recFile').click(); };
  $('recFile').onchange = function () {
    var f = this.files && this.files[0];
    if (!f) return;
    var box = $('recBox');
    box.innerHTML = '<div class="rec-tip">正在识别图片…</div>';
    var fr = new FileReader();
    fr.onload = function () {
      post('/api/recognize', { image: fr.result }).then(function (res) {
        if (!res.ok) { box.innerHTML = '<div class="rec-tip">' + esc(res.msg || '识别失败') + '</div>'; return; }
        var cs = res.candidates || [];
        var qr = res.qr || [];
        if (!cs.length) {
          var t2 = '没匹配到活动。';
          if (qr.length) t2 += '二维码内容：' + qr[0].slice(0, 100) + (res.qrNote ? '（' + res.qrNote + '）' : '');
          else t2 += '识别到的文字：' + (res.ocr || '').slice(0, 120);
          box.innerHTML = '<div class="rec-tip">' + esc(t2) + '</div>';
          return;
        }
        var h = '';
        if (qr.length) h += '<div class="rec-tip">🔳 二维码：' + esc(qr[0].slice(0, 90)) + '</div>';
        cs.forEach(function (c) {
          h += '<div class="rec-row" data-sid="' + esc(c.sid) + '" data-in="' + (c.inList ? '1' : '0') + '">'
            + '<div class="rn"><b>' + (c.qr ? '🔳 ' : '') + esc(c.name || c.sid) + '</b><span>ID ' + esc(c.externalId || '—')
            + ' · ' + (c.awards || 0) + ' 项奖品' + (c.inList ? ' · 已在看板' : '') + '</span></div>'
            + '<button class="ra' + (c.inList ? ' in' : '') + '">' + (c.inList ? '查看' : '添加') + '</button></div>';
        });
        if (!qr.length) h += '<div class="rec-tip">识别到的文字：' + esc((res.ocr || '').replace(/\s+/g, ' ').slice(0, 80)) + '…</div>';
        box.innerHTML = h;
        Array.prototype.forEach.call(box.querySelectorAll('.rec-row'), function (row) {
          row.onclick = function () {
            var sid = row.getAttribute('data-sid');
            if (row.getAttribute('data-in') === '1') {
              closeModal('addModal');
              openSheet(sid);
              return;
            }
            var b = row.querySelector('.ra');
            if (b) { b.disabled = true; b.textContent = '添加中…'; }
            post('/api/add', { q: sid }).then(function (r2) {
              if (r2.ok) {
                closeModal('addModal');
                toast('已添加：' + (r2.name || sid) + '（' + r2.n + ' 项）');
                load().then(function () { openSheet(sid); });
              } else {
                toast(r2.msg || '添加失败');
                if (b) { b.disabled = false; b.textContent = '添加'; }
              }
            }).catch(function () { if (b) { b.disabled = false; b.textContent = '添加'; } });
          };
        });
      }).catch(function () { box.innerHTML = '<div class="rec-tip">识别请求失败</div>'; });
    };
    fr.readAsDataURL(f);
  };
  $('addOk').onclick = function () {
    var q = $('addInput').value.trim();
    if (!q) { toast('请输入活动链接或 siteId'); return; }
    var btn = this; btn.disabled = true; btn.textContent = '解析中…';
    post('/api/add', { q: q }).then(function (res) {
      btn.disabled = false; btn.textContent = '添加';
      if (res.ok) { closeModal('addModal'); toast('已添加：' + (res.name || res.sid) + '（' + res.n + ' 项）'); load(); }
      else toast(res.msg || '添加失败');
    }).catch(function () { btn.disabled = false; btn.textContent = '添加'; toast('请求失败'); });
  };

  function doScan() {
    var btn = $('btnScan');
    if (btn.disabled) return;
    btn.disabled = true; btn.textContent = '巡检中…';
    toast('巡检中：自动发现新活动 + 查询全部库存…');
    post('/api/scan', {}).then(function (res) {
      btn.disabled = false; btn.textContent = '⚡ 巡检';
      if (res && res.ok) {
        var msg = '巡检完成：' + (res.new && res.new.length ? '新增 ' + res.new.length + ' 个活动，' : '无新活动，')
          + '库存 ' + res.live_ok + '/' + (res.checked != null ? res.checked : res.total) + ' 成功'
          + (res.skipped ? '，跳过 ' + res.skipped + ' 个已结束' : '') + '（' + res.elapsed + 's）';
        if (res.hint) msg += '。' + res.hint;
        toast(msg);
        load();
      } else {
        toast((res && res.msg) || '巡检失败');
      }
    }).catch(function () {
      btn.disabled = false; btn.textContent = '⚡ 巡检';
      toast('巡检请求失败');
    });
  }
  $('btnScan').onclick = doScan;

  // 弹窗关闭
  Array.prototype.forEach.call(document.querySelectorAll('[data-close]'), function (el) {
    el.onclick = function () { closeModal(el.getAttribute('data-close')); };
  });

  // 每 30 秒刷新「多久之前」与列表状态（仅本地渲染，不触发任何外部请求）
  setInterval(function () { if (!S.busy) { load(true); } }, 30000);

  load();
})();
