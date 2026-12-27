/* 看板静态版 shim：把 /api/* 请求接到 oppo-live.json 上（GitHub Pages 只读版） */
(function () {
  var origFetch = window.fetch ? window.fetch.bind(window) : null;
  var state = { data: null, loading: null };
  var CFG_KEY = 'oppoStaticCfg';

  function loadCfg() {
    try {
      var c = JSON.parse(localStorage.getItem(CFG_KEY) || '{}');
      return { muted: c.muted || [], monitored: c.monitored || {} };
    } catch (e) { return { muted: [], monitored: {} }; }
  }
  function saveCfg(c) {
    try { localStorage.setItem(CFG_KEY, JSON.stringify(c)); } catch (e) {}
  }

  function jsonRes(o) {
    return new Response(JSON.stringify(o), {
      status: 200, headers: { 'Content-Type': 'application/json' }
    });
  }

  function fetchData() {
    if (state.loading) return state.loading;
    state.loading = origFetch('oppo-live.json?t=' + Date.now(), { cache: 'no-store' })
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (d) { state.data = d; state.loading = null; return d; })
      .catch(function (e) { state.loading = null; throw e; });
    return state.loading;
  }

  function buildList() {
    var d = state.data || {};
    var snaps = d.snapshots || {};
    var items = (d.items || []).map(function (a) {
      var s = snaps[a.sid] || {};
      var o = {};
      for (var k in a) o[k] = a[k];
      o.snap = { ok: s.ok, at: s.at, elapsed: s.elapsed, drawn: s.drawn, prizes: s.prizes || [] };
      return o;
    });
    return {
      ok: true,
      items: items,
      config: loadCfg(),
      hasToken: true,
      hasDing: false,
      cloud: null,
      now: Math.floor(Date.now() / 1000)
    };
  }

  function findAct(sid) {
    var items = (state.data && state.data.items) || [];
    for (var i = 0; i < items.length; i++) if (items[i].sid === sid) return items[i];
    return null;
  }

  window.fetch = function (url, opt) {
    url = String(url || '');
    var method = ((opt && opt.method) || 'GET').toUpperCase();

    if (url.indexOf('/api/list') === 0) {
      return fetchData().then(function () { return jsonRes(buildList()); });
    }
    if (url.indexOf('/api/') === 0) {
      var body = {};
      try { body = JSON.parse((opt && opt.body) || '{}'); } catch (e) {}

      if (url.indexOf('/api/monitor') === 0) {
        var cfg = loadCfg(), sid = body.sid || '', name = body.prize || '';
        var cur = (cfg.monitored[sid] || []).slice();
        var i = cur.indexOf(name);
        if (body.on) { if (i < 0) cur.push(name); }
        else if (i >= 0) cur.splice(i, 1);
        if (cur.length) cfg.monitored[sid] = cur; else delete cfg.monitored[sid];
        saveCfg(cfg);
        return Promise.resolve(jsonRes({ ok: true, monitored: cur }));
      }
      if (url.indexOf('/api/mute') === 0) {
        var c2 = loadCfg(), sid2 = body.sid || '';
        var i2 = c2.muted.indexOf(sid2);
        if (body.on) { if (i2 < 0) c2.muted.push(sid2); }
        else if (i2 >= 0) c2.muted.splice(i2, 1);
        saveCfg(c2);
        return Promise.resolve(jsonRes({ ok: true, muted: c2.muted }));
      }
      if (url.indexOf('/api/wake') === 0) {
        var a = findAct(body.sid);
        if (a && a.url) {
          return Promise.resolve(jsonRes({ ok: false, deep: 'oaps://gc/web?u=' + a.url }));
        }
        return Promise.resolve(jsonRes({ ok: false, msg: '活动不存在' }));
      }
      if (url.indexOf('/api/live') === 0) {
        return Promise.resolve(jsonRes({
          ok: false, code: 'static',
          msg: '只读网页版：实时查库存在手机 / 电脑看板里点'
        }));
      }
      return Promise.resolve(jsonRes({
        ok: false, code: 'static',
        msg: '只读网页版：这个操作要在手机 / 电脑看板里做'
      }));
    }
    return origFetch ? origFetch(url, opt) : Promise.reject(new Error('no fetch'));
  };
})();
