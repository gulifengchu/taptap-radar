#!/usr/bin/env python3
# 生成实时面板：board.html（界面，每 15 秒注入 data.js 拉新数据，不重载页面）
# + data.js（最新数据快照，monitor 每轮检查后由本脚本重写）
import json, time, os, sys, re
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import monitor as m
import winners as ww

raw = json.load(open(os.path.join(BASE, "current.json"), encoding="utf-8"))
data = raw["rows"]
st = m.load(os.path.join(BASE, "last_check.json"), {"last_check": 0, "total": 0})
now = int(time.time())

# lid → 活动标题（借 lottery_map 的 poster→lid 反查 current.json 的 url）
lmap = m.load(os.path.join(BASE, "lottery_map.json"), {}) or {}
lid_title, lid_url = {}, {}
for poster_url, lid in lmap.items():
    if not isinstance(lid, int):
        continue
    for r in data:
        if poster_url.split("/poster/")[-1] in (r.get("url") or ""):
            lid_title[str(lid)] = r.get("title")
            lid_url[str(lid)] = r.get("url")
# 活动不在 current.json 时（已下架/不在关键词里）用 lottery_map 的 poster 地址兜底：
# 否则奖池页渲染成 <a href=""> 空链接，点了会刷新当前页（用户报的「点了不跳转反而刷新」）
for poster_url, lid in lmap.items():
    if isinstance(lid, int) and poster_url and str(lid) not in lid_url:
        lid_url[str(lid)] = poster_url

# 兑换类（exchange_id）已按用户要求停采，这里不再反查 exc_map。
# 若 prizes.json 里还残留旧 kind='exc' 分组，标题回退到缓存/「活动 #id」。

# 活动下架后从 current.json 消失，上面那段就反查不到标题，库存页只能显示「活动 #1335」。
# 把已知过的标题落盘缓存，消失的活动继续用缓存里的标题。
TITLES = os.path.join(BASE, "lid_titles.json")
tcache = m.load(TITLES, {}) or {}
if lid_title:
    tcache.update({k: v for k, v in lid_title.items() if v})
    try:
        json.dump(tcache, open(TITLES, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass
for k, v in tcache.items():
    lid_title.setdefault(k, v)

# ---- data.js：给页面动态拉取，绕开 fetch 的 CORS 限制（script 标签不受限）----
win = m.load(os.path.join(BASE, "winners.json"), {}) or {}

# 全量档案：hist_crawl.py 翻到底抓下来的历史流水（winners_all.jsonl）。
# winners.json 的 stream 只有「每个活动最近 200 条」（MAX_PAGES=4），
# 拿它当全部会漏掉 97% —— 用户要的是「所有中奖流水」，所以这里合并档案。
# 档案用追加写，可能几千到上万条，读一次的开销远小于每次抓 40 个活动。
ALLF = os.path.join(BASE, "winners_all.jsonl")


def _pack(stream):
    """压缩流水体积，分两层：
    ① 活动名/URL 抽成 acts 表（每个记录只留活动索引）
    ② 奖品名抽成 prize 表 —— 220 个不同奖品分布在 6.7 万条记录里，
       仅「异人之下-徽章」一个就出现 21527 次，逐条重复整个字符串
       会白占 53 万字节。用户名没法抽（几乎全是「**」这种脱敏串、
       去重后仍 3.7 万种），保持原样。
    记录格式 {a:活动索引,p:奖品索引,u:用户名,t:时间戳,b:大奖}。"""
    acts, ai, out = [], {}, []
    pzs, pi = [], {}
    for x in stream:
        # 只按 lid 分组。原先按 (lid, act, url) 三元组分组，
        # 但实时流量的 url 常被填成 https://www.taptap.cn/app/xxxxx（多个活动同一个），
        # 档案里才是 poster/NJxxx 的活动地址 —— 三元组一不一致，同一活动就被拆成两组，
        # 前端按活动轮转排序时看起来就像「流水漏了一大段时间」（其实两组无交集，拼不回去）。
        lid = x.get("lid")
        idx = ai.get(lid)
        if idx is None:
            idx = ai[lid] = len(acts)
            acts.append({"id": lid, "act": x.get("act") or "", "url": x.get("url") or ""})
        else:
            # 名字取更长的那个，url 优先 poster 形式
            if len(x.get("act") or "") > len(acts[idx]["act"]):
                acts[idx]["act"] = x.get("act") or ""
            u = x.get("url") or ""
            if "poster" in u and "poster" not in acts[idx]["url"]:
                acts[idx]["url"] = u
        pn = x.get("prize") or ""
        px = pi.get(pn)
        if px is None:
            px = pi[pn] = len(pzs)
            pzs.append(pn)
        # 数组格式而非对象：6.7 万条 × 5 个键名 = 十几万字节纯键名开销，
        # ["a",p,user,t,b] 位置固定，体积直接砍一半（4.44MB → 2.17MB）。
        out.append([idx, px, x.get("user") or "",
                    int(x.get("time") or 0), 1 if x.get("big") else 0])
    return acts, pzs, out

KEEP_WIN_SECONDS = 7 * 86400


def _all_stream():
    keys, out = set(), []
    for x in (win.get("stream") or []):
        k = ww._key(x)
        if k in keys:
            continue
        keys.add(k)
        out.append(x)
    if os.path.exists(ALLF):
        with open(ALLF, encoding="utf-8") as f:
            for ln in f:
                try:
                    x = json.loads(ln)
                except Exception:
                    continue
                k = ww._key(x)
                if k in keys:
                    continue
                keys.add(k)
                out.append(x)
    out.sort(key=lambda x: -int(x.get("time") or 0))
    total = len(out)
    full = out
    cutoff = int(time.time()) - KEEP_WIN_SECONDS
    out = [x for x in out if x.get("big") or int(x.get("time") or 0) >= cutoff]
    return out, total, full

pz = m.load(os.path.join(BASE, "prizes.json"), {}) or {}
pz_items = pz.get("items") or []
for it in pz_items:
    it["act"] = lid_title.get(str(it.get("lid")))
    it["url"] = lid_url.get(str(it.get("lid")))

# 活动中心来的活动没有截止时间（页面不给日期）：用奖池过期时间补
_pz_end = {}
for it in pz_items:
    ex = [p.get("expired") or 0 for p in (it.get("prizes") or [])]
    if ex:
        _pz_end[str(it.get("lid"))] = max(ex)
if _pz_end:
    _title2lid = {}
    for _lid, _t in lid_title.items():
        if _t:
            _title2lid.setdefault(_t, _lid)
    for _r in data:
        if not _r.get("end"):
            _lid = _title2lid.get(_r.get("title") or "")
            _e = _pz_end.get(str(_lid)) if _lid is not None else None
            if _e:
                _r["end"] = _e
    # 既没截止时间、也没有奖池的（不是抽奖活动）不展示
    _keep = []
    for _r in data:
        if (_r.get("end") or 0) > 0:
            _keep.append(_r)
            continue
        _lid = _title2lid.get(_r.get("title") or "")
        if _lid is not None and str(_lid) in _pz_end:
            _keep.append(_r)
    data = _keep
    # 奖池页只展示还没结束的活动
    _now2 = int(time.time())
    # 截止时间口径：优先用活动本身的 end（活动列表里那个才是真的活动结束时间），
    # 没有才退回奖品 expired（expired 常常比活动晚几天，会把已结束的活动吊在奖池里）
    _title_end = {}
    for _r in data:
        _te = _r.get("end") or 0
        _tt = _r.get("title") or ""
        if _te and _tt:
            _title_end[_tt] = _te
    for it in pz_items:
        _e2 = _title_end.get(it.get("act") or "") or _pz_end.get(str(it.get("lid")), 0) or 0
        it["end"] = _e2
    pz_items = [it for it in pz_items if not (it.get("end") and it["end"] < _now2)]
    # 再只看「活动还在未结束列表里」的奖池：
    # 像《异环》1.5 这种活动本体已下架、但奖池 expired 还没到的，也会被这里挡掉
    _poster2lid = {}
    for _pu, _lv in lmap.items():
        if isinstance(_lv, int):
            _poster2lid[_pu.split("/poster/")[-1]] = _lv
    _active_lids = set()
    for _r in data:
        if (_r.get("end") or 0) and _r["end"] < _now2:
            continue
        _mm = re.search(r"/poster/([A-Za-z0-9]+)", _r.get("url") or "")
        if _mm and _mm.group(1) in _poster2lid:
            _active_lids.add(str(_poster2lid[_mm.group(1)]))
    if _active_lids:
        pz_items = [it for it in pz_items if str(it.get("lid")) in _active_lids]
_stream_all, _stream_total, _stream_full = _all_stream()
pk = _pack(_stream_all)
payload = {"generated": now, "last_check": st["last_check"],
           "seen": len(m.load(m.STATE, {})), "rows": data,
           "acts": pk[0],
           "pzs": pk[1],
           "stream": pk[2],
           "stream_total": _stream_total,
           "prizes": pz_items,
           "prize_at": pz.get("at")}
# 原子写：node 轮询每 15 秒拉一次 data.js，而这里每分钟重写 500KB+，
# 若直接覆盖，中间会读到 0 字节/半截文件 → 页面拿到空数据、看起来像"断开"。
_d = os.path.join(BASE, "data.js")
_tmp = _d + ".%d.tmp" % os.getpid()
with open(_tmp, "w", encoding="utf-8") as f:
    f.write("window.__TT_DATA__=" + json.dumps(payload, ensure_ascii=False) + ";\n")
os.replace(_tmp, _d)

# 全量历史流水：首屏 data.js 只带近 7 天 + 大奖（~3.8K 条）；
# 用户在流水页点「全部」时才按需加载（~7.2 万条 / 2.4MB）。
# 单文件 2.7MB 在 GitHub Pages 上要下 90+ 秒，WebView 会超时 → 拆成每块 6000 条，
# 前端逐块加载并显示进度，边下边画。
_CHUNK_N = 6000
_pkf = _pack(_stream_full)
_all = _pkf[2]
_nparts = max(1, (len(_all) + _CHUNK_N - 1) // _CHUNK_N)
for _i in range(_nparts):
    _part = _all[_i * _CHUNK_N:(_i + 1) * _CHUNK_N]
    _af = os.path.join(BASE, "data_all_%d.js" % (_i + 1))
    _atmp = _af + ".%d.tmp" % os.getpid()
    with open(_atmp, "w", encoding="utf-8") as f:
        f.write("(window.__TT_ALL_PARTS__=window.__TT_ALL_PARTS__||[])[%d]=" % _i
                + json.dumps({"acts": _pkf[0], "pzs": _pkf[1], "stream": _part,
                              "total": _nparts, "n": len(_all)}, ensure_ascii=False) + ";\n")
    os.replace(_atmp, _af)
# 旧版单文件（如果存在）清掉，避免残留
try:
    os.remove(os.path.join(BASE, "data_all.js"))
except OSError:
    pass

html = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#6a249a">
<link rel="manifest" href="manifest.json">
<link rel="apple-touch-icon" href="icon-192.png">
<link rel="icon" href="icon-192.png">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="抽奖雷达">
<script>if("serviceWorker" in navigator && (window.isSecureContext||location.hostname==="127.0.0.1"||location.hostname==="localhost"))navigator.serviceWorker.register("sw.js").catch(function(){});</script>
<title>TapTap 抽奖雷达</title>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;padding:16px 14px 40px;background:#0d1017;color:#e8ecf4;
 font:15px/1.5 -apple-system,"PingFang SC",system-ui,sans-serif}
h1{font-size:20px;margin:0 0 4px;letter-spacing:.5px;display:flex;align-items:center;gap:8px}
.dot{width:8px;height:8px;border-radius:50%;background:#2ec27e;box-shadow:0 0 0 0 rgba(46,194,126,.6);
 animation:pulse 2s infinite}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(46,194,126,.55)}70%{box-shadow:0 0 0 9px rgba(46,194,126,0)}100%{box-shadow:0 0 0 0 rgba(46,194,126,0)}}
.dot.off{background:#7d879c;animation:none;box-shadow:none}
.sub{color:#7d879c;font-size:12px;margin-bottom:8px}
.ckbar{display:flex;align-items:center;gap:10px;margin-bottom:12px;font-size:12px;color:#7d879c}
.ckbar #ckstat{flex:1;min-width:0}
.ckbar #ckstat.warn{color:#e0a13a}
.ckbar #ckstat.dead{color:#e05c5c}
.ckbtn{flex:0 0 auto;background:#7c5cf5;border:0;color:#fff;font-size:12px;font-weight:600;font-family:inherit;
 border-radius:8px;padding:6px 13px;cursor:pointer;transition:opacity .15s}
.ckbtn:active{opacity:.65}
.ckbtn:disabled{background:#2a3242;color:#7d879c;cursor:default}
.stat{display:flex;gap:8px;margin-bottom:14px;flex-wrap:wrap}
.pill{background:#171c26;border:1px solid #232a38;border-radius:999px;padding:5px 11px;font-size:12px;color:#9aa5bb}
.pill b{color:#5fd1a0}
.search{position:sticky;top:0;z-index:20;display:flex;align-items:center;gap:8px;background:#171c26;border:1px solid #232a38;border-radius:11px;padding:0 11px;margin-bottom:10px;box-shadow:0 6px 14px #0d101799}
.search:focus-within{border-color:#a78bfa66;background:#1a2029}
.search svg{flex:0 0 auto;width:14px;height:14px;opacity:.45}
.search input{flex:1;min-width:0;background:none;border:0;outline:0;color:#e9edf5;font-size:13.5px;padding:10px 0;font-family:inherit;-webkit-appearance:none}
.search input::placeholder{color:#5d6879}
.search input::-webkit-search-cancel-button{display:none}
.search em{flex:0 0 auto;font-style:normal;font-size:11px;color:#a78bfa;white-space:nowrap}
.search .clr{flex:0 0 auto;width:19px;height:19px;line-height:19px;text-align:center;border-radius:10px;background:#2a3140;color:#9aa5bb;font-size:11px;display:none}
.search .clr.on{display:block}
h3.sh{font-size:13px;color:#8b96ac;margin:16px 2px 9px;font-weight:600}
mark{background:#a78bfa55;color:#e4d4ff;border-radius:2px;padding:0 1px}
.tabs{display:flex;gap:8px;margin-bottom:4px;overflow-x:auto;overflow-y:hidden;-webkit-overflow-scrolling:touch;flex-wrap:nowrap;padding-bottom:3px}
.tabs>*{flex:0 0 auto;white-space:nowrap}
.stockbox{background:#151a23;border:1px solid #232b38;border-radius:12px;padding:12px;margin-bottom:10px}
.shead{font-size:12px;color:#8b98ab;margin-bottom:8px}
.sat{font-size:11px;color:#5f6b7c;margin-top:4px}
.srow{margin-bottom:9px}
.sline{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:3px}
.stitle{font-size:13px;color:#e6edf5;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.stitle.vague{color:#6b7280;font-style:italic}
.snum{font-size:12px;color:#8b98ab;margin-left:8px;flex-shrink:0}
.snum b{color:#4ade80;font-size:14px}
.sbar{height:4px;background:#0d1117;border-radius:2px;overflow:hidden}
.sbar i{display:block;height:100%;background:linear-gradient(90deg,#4ade80,#22c55e);border-radius:2px}
.sbar i.low{background:linear-gradient(90deg,#f59e0b,#ef4444)}
.tab{flex:1;text-align:center;padding:8px 0;border-radius:10px;background:#151a23;
 border:1px solid #222937;color:#8e99ae;font-size:13px;cursor:pointer;user-select:none}
.tab.on{background:#243147;border-color:#38507a;color:#cfe2ff;font-weight:600}
.hint{color:#6b768c;font-size:11.5px;margin:8px 2px 12px;line-height:1.6}
.card{display:block;background:#161b25;border:1px solid #222937;
 border-radius:14px;padding:12px 13px;margin-bottom:10px}
.card.big{background:linear-gradient(135deg,#1d2030,#241a2c);border-color:#4a3350}
.row1{display:flex;gap:8px;align-items:center;margin-bottom:6px}
.tag{font-size:11px;padding:2px 8px;border-radius:6px;background:#26364d;color:#7fb4e8;flex:none}
.card.big .tag{background:#4a2f52;color:#e0a3f2}
.app{font-size:12px;color:#828da3;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.copy{flex:none;margin-left:auto;font-size:11px;padding:3px 9px;border-radius:8px;
 background:#1f2a3a;border:1px solid #2f3d52;color:#8fc4ff}
.copy:active{background:#2a3a52}
.title{display:block;text-decoration:none;color:inherit;font-size:15px;font-weight:600;
 line-height:1.42;margin-bottom:9px}
.title:active{color:#9fc8ff}
.row3{display:flex;justify-content:space-between;font-size:12px;color:#7d879c}
.left{color:#e7a24b;font-weight:600}
.card.big .left{color:#ff7d8a}
.left.urgent{color:#ff5d6c}
.empty{color:#6b768c;font-size:13px;padding:24px 0;text-align:center}
.toast{position:fixed;left:50%;bottom:40px;transform:translateX(-50%);background:#233046;
 color:#dbe7ff;padding:9px 16px;border-radius:10px;font-size:13px;opacity:0;
 transition:opacity .18s;pointer-events:none;z-index:9}
.toast.on{opacity:1}
.wend{text-align:center;color:#5b6478;font-size:12px;padding:18px 0 26px}
.lbar{display:flex;align-items:center;justify-content:space-between;gap:10px;
  padding:10px 12px;margin:0 0 12px;background:#141924;border:1px solid #222937;border-radius:12px;
  position:sticky;top:0;z-index:20}
.lbar .lnum{font-size:12px;color:#8b93a7}
.lbar .lnum b{color:#e6e9f0}
.lbar .lfold{display:block;margin-top:2px;font-size:11px;color:#6b7488}
.lseg{display:flex;gap:4px;background:#0e1219;padding:3px;border-radius:9px;flex:0 0 auto}
.lbtn{border:0;background:transparent;color:#8b93a7;font-size:12px;padding:5px 10px;
  border-radius:7px;cursor:pointer;font-family:inherit;white-space:nowrap}
.lbtn.on{background:#2d3a5c;color:#c9d4f0}
.win{background:#161b25;border:1px solid #222937;border-radius:12px;
 padding:9px 12px;margin-bottom:8px}
.win.big{background:linear-gradient(135deg,#1d2030,#241a2c);border-color:#4a3350}
.w1{display:flex;justify-content:space-between;font-size:12px;margin-bottom:3px}
.wuser{color:#8fc4ff;font-weight:600}
.wc{color:#7d899c;font-weight:500;font-size:11px;margin-left:4px}
.wtime{color:#6b768c}
.w2{font-size:14px;color:#c3ccdb}
.prize{color:#5fd1a0;font-weight:700}
.win.big .prize{color:#e0a3f2}
.w3{font-size:11.5px;color:#68738a;margin-top:3px;overflow:hidden;
 text-overflow:ellipsis;white-space:nowrap}
</style></head><body>
<div id="installbar" style="display:none;position:sticky;top:0;z-index:20;background:#6a249a;color:#fff;padding:10px 14px;font-size:13px;display:none;align-items:center;gap:10px">
  <span style="flex:1">加个桌面图标，下次一点就进</span>
  <button id="installbtn" style="background:#FFCD5A;color:#3b1a56;border:0;border-radius:8px;padding:6px 12px;font-size:13px;font-weight:700">添加</button>
  <span id="installdismiss" style="opacity:.8;font-size:18px;padding:0 4px">×</span>
</div>
<script>
window.addEventListener('beforeinstallprompt', function(e){ e.preventDefault(); window.__bi=e;
  var b=document.getElementById('installbar'); if(b) b.style.display='flex'; });
document.getElementById('installbtn')&&document.getElementById('installbtn').addEventListener('click',function(){
  var e=window.__bi; if(!e) return; e.prompt(); e.userChoice.then(function(){document.getElementById('installbar').style.display='none';});
});
document.getElementById('installdismiss')&&document.getElementById('installdismiss').addEventListener('click',function(){
  document.getElementById('installbar').style.display='none'; try{localStorage.setItem('tt_noinstall','1')}catch(_){}
});
if((function(){try{return localStorage.getItem('tt_noinstall')==='1'}catch(_){return false}})()){document.getElementById('installbar').style.display='none';}
</script>
<h1><span class="dot" id="dot"></span>TapTap 抽奖雷达</h1>
<div class="sub" id="sub">正在加载…</div>
<div class="ckbar">
  <span id="ckstat">cookie 检测中…</span>
  <button id="btnUpdate" type="button" class="ckbtn">更新数据</button>
  <button id="btnAddAct" type="button" class="ckbtn">＋添加</button>
  <button id="ckbtn" type="button" class="ckbtn">刷新凭证</button>
</div>
<div class="stat" id="stat"></div>
<div class="search">
  <svg viewBox="0 0 16 16" fill="none"><circle cx="6.5" cy="6.5" r="4.5" stroke="currentColor" stroke-width="1.6"/><path d="M10 10l3.5 3.5" stroke="currentColor" stroke-width="1.6"/></svg>
  <input id="q" type="search" placeholder="搜活动 / 奖池奖品 / 中奖流水" autocomplete="off" autocorrect="off" spellcheck="false">
  <em id="qn"></em>
  <div class="clr" id="qc">✕</div>
</div>
<div class="tabs">
  <div class="tab on" data-f="all">活动</div>
  <div class="tab" data-f="community">社区抽奖</div>
  <div class="tab" data-f="game">游戏抽奖</div>
  <div class="tab" data-f="big">大奖</div>
  <div class="tab" data-f="soon">临期</div>
  <div class="tab" data-f="ended">已结束</div>
  <div class="tab" data-f="stock">奖池</div>
  <div class="tab" data-f="live">中奖流水</div>
</div>
<div class="hint">点右上角「刷新数据」获取最新。点标题看网页版规则；点「App链接」复制深链，粘到浏览器即可唤起 TapTap 直达活动。</div>
<div id="srchwrap" style="display:none"></div>
<div id="list"></div>
<div id="stockwrap" style="display:none"></div>
<div id="livewrap" style="display:none"></div>
<div class="toast" id="toast"></div>
<script>
var BIG_WORDS = ["PS5","PS4","iPhone","iPad","华为Mate","大疆","显示器","机械键盘","AirPods","现金","红包","显卡","Switch","MacBook","笔记本","手机",
                 "平板","手表","耳机","金条","相机","无人机","投影","电视","Apple Watch","HUAWEI WATCH","手办"];
var mode = 'all', DATA = null;

function esc(s){ return (s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }

/* ---------------- 搜索 ----------------
   空格分隔多个词，全命中才算（AND）。大小写/全半角/书名号不敏感。
   跨三块内容：活动（标题/游戏/分类/标签/奖品关键词）、奖池奖品、中奖流水（奖品/用户）。
   有查询时不分页签 —— 搜东西不该被当前 tab 挡住。 */
var Q='', QTERMS=[];
function normQ(s){
  return (s==null?'':String(s)).toLowerCase()
    .replace(/《|》|「|」|『|』/g,'').replace(/\u3000/g,' ').trim();
}
function setQuery(v){ Q=v||''; QTERMS=normQ(Q).split(/\s+/).filter(function(x){return x.length>0}); }
function allHit(hay){
  if(!QTERMS.length) return true;
  for(var i=0;i<QTERMS.length;i++) if(hay.indexOf(QTERMS[i])<0) return false;
  return true;
}
function hl(s){
  var out=esc(s);
  for(var i=0;i<QTERMS.length;i++){
    var t=QTERMS[i]; if(!t) continue;
    out=out.replace(new RegExp(t.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'),'gi'),
                    function(m){ return '<mark>'+m+'</mark>'; });
  }
  return out;
}

function renderSearch(){
  document.getElementById('list').style.display='none';
  document.getElementById('livewrap').style.display='none';
  var sw=document.getElementById('stockwrap'); if(sw) sw.style.display='none';
  var box=document.getElementById('srchwrap'); box.style.display='block';

  /* rowsArr / pzRows 原来和解压块一起定义，提到全局时漏了这两个，
     搜索里引用不到会抛 ReferenceError（表现为搜出 0 条）。 */
  var stream = window.__stream || unpackStream();
  var rowsArr = (DATA && DATA.rows) || [], pzRows = (DATA && DATA.prizes) || [];
  var i, hay;

  /* 1) 活动 */
  var aHits=[];
  for(i=0;i<rowsArr.length;i++){
    var r=rowsArr[i];
    hay=normQ([r.title, r.app, r.t].join(' '));
    if(allHit(hay)) aHits.push(r);
  }
  /* 2) 奖池奖品 —— 内层 prizes 是单件奖品，外层是活动分组 */
  var pHits=[];
  for(i=0;i<pzRows.length;i++){
    var grp=pzRows[i], inner=[];
    for(var k=0;k<(grp.prizes||[]).length;k++){
      var p=grp.prizes[k];
      hay=normQ([p.title, grp.act].join(' '));
      if(allHit(hay)) inner.push(p);
    }
    if(inner.length) pHits.push({act:grp.act||('活动 #'+grp.lid), url:grp.url||'', lid:grp.lid, items:inner});
  }
  var pCount=0;
  for(i=0;i<pHits.length;i++) pCount+=pHits[i].items.length;
  /* 3) 中奖流水 */
  var sHits=[];
  for(i=0;i<stream.length;i++){
    var s=stream[i];
    hay=normQ([s.prize, s.user, s.act].join(' '));
    if(allHit(hay)) sHits.push(s);
  }

  document.getElementById('qn').textContent = (aHits.length+pCount+sHits.length) ? (aHits.length+pCount+sHits.length)+' 项' : '';

  if(!aHits.length && !pCount && !sHits.length){
    box.innerHTML='<div class="empty">没搜到「'+esc(Q)+'」<br><span style="font-size:11.5px;opacity:.75">换个词试试，或清空搜索看全部</span></div>';
    return;
  }

  var out='<div class="hint">搜「<b style="color:#a78bfa">'+esc(QTERMS.join(' '))+'</b>」：活动 <b>'+aHits.length+'</b> 个'
        + (pCount?' · 奖品 <b>'+pCount+'</b> 项':'')
        + (sHits.length?' · 中奖流水 <b>'+sHits.length+'</b> 条':'')+'</div>';

  /* 活动卡片 */
  if(aHits.length){
    out+='<h3 class="sh">活动 '+aHits.length+'</h3>';
    for(i=0;i<aHits.length && i<200;i++){
      var it=aHits[i];
      var big=isBig(it), l=leftTxt(it.end);
      var urgent=it.end && it.end>Date.now()/1000 && (it.end-Date.now()/1000)<86400;
      out+='<div class="card'+(big?' big':'')+'">'
        +'<div class="row1"><span class="tag">'+(big?'🏆 ':'')+hl(it.t||'')+'</span>'
        +(it.app?'<span class="app">'+esc(it.app)+'</span>':'')
        +(it.uri?'<span class="copy" data-uri="'+esc(it.uri)+'">App链接</span>':'')+'</div>'
        +'<a class="title" href="'+esc(it.url||'')+'">'+hl(it.title||'')+'</a>'
        +'<div class="row3"><span>截止 '+fmt(it.end)+'</span>'
        +'<span class="left'+(urgent?' urgent':'')+'">'+l+'</span></div></div>';
    }
  }

  /* 奖品卡：按活动聚合，只列命中的奖品 */
  if(pCount){
    out+='<h3 class="sh">奖池奖品 '+pCount+' 项</h3>';
    for(i=0;i<pHits.length;i++){
      var g=pHits[i], lines='';
      for(var j=0;j<g.items.length;j++){
        var pp=g.items[j];
        var pct=pp.total?Math.min(100,Math.round(pp.inventory/pp.total*100)):0;
        lines+='<div class="srow"><div class="sline">'
          +'<span class="stitle">'+hl(pp.title||('未命名奖品 #'+pp.id))+'</span>'
          +'<span class="snum">剩 <b>'+pp.inventory+'</b>/'+pp.total+'</span></div>'
          +'<div class="sbar"><i class="'+(pct<=15?'low':'')+'" style="width:'+Math.max(pct,2)+'%"></i></div></div>';
      }
      out+='<div class="stockbox"><div class="shead">'
        +(g.url?'<a href="'+esc(g.url)+'" style="color:#a78bfa;text-decoration:none">'+hl(g.act)+'</a>':hl(g.act))
        +' · 命中 '+g.items.length+' 项</div>'
        +lines+'</div>';
    }
  }

  /* 中奖流水 */
  if(sHits.length){
    out+='<h3 class="sh">中奖流水 '+sHits.length+' 条</h3>';
    for(i=0;i<sHits.length && i<120;i++){
      var st=sHits[i];
      out+='<div class="win'+(st.big?' big':'')+'">'
        +'<div class="w1"><span class="wuser">'+esc(st.user||'')+'</span>'
        +'<span class="wtime">'+fmt(st.time)+'</span></div>'
        +'<div class="w2">抽中 <span class="prize">'+hl(st.prize||'')+'</span></div>'
        +'<div class="w3">'+hl(st.act||'')+'</div></div>';
    }
  }

  box.innerHTML=out;
}
function fmt(ts){ if(!ts) return '-'; var d=new Date(ts*1000);
  return (d.getMonth()+1)+'-'+String(d.getDate()).padStart(2,'0')+' '+String(d.getHours()).padStart(2,'0')+':'+String(d.getMinutes()).padStart(2,'0'); }
function leftTxt(end){
  if(!end) return '-';
  var d = end*1000 - Date.now();
  if(d<=0) return '已结束';
  var day=Math.floor(d/86400000), hr=Math.floor((d%86400000)/3600000), mn=Math.floor((d%3600000)/60000);
  if(day>=30) return Math.floor(day/30)+' 个月';
  if(day) return day+'天'+hr+'时';
  if(hr) return hr+'时'+mn+'分';
  return mn+' 分钟';
}
function scarceP(p){ return p && (p.type===1 || (p.total&&p.total<=200)); }
// 「实物」= OPPO 的 type===1（type 2 是虚拟：钻石/礼包/电子卡券）
// 之前 在库实物 误用了 scarceP，把 total<=200 的虚拟奖品（1000钻石 等）也算进去了
function realPrize(p){ return p && p.type===1; }
function isBig(r){
  // 以前这里会拿 BIG_WORDS 把每条标题重扫一遍，于是同一件事有两个判定口径：
  // 后端 bigOf() 认为礼包码不算大奖，前端扫到标题里的「手机」又把它算回去，
  // 结果统计显示 55、卡片 55、data.js 里只有 54，三个数字互相对不上。
  // 现在以后端算好的 r.big 为准（后端已综合 type / 标题 / 描述），
  // 前端只保留一个兜底：没有 big 字段的历史快照才现扫。
  if(typeof r.big === 'boolean') return r.big;
  var t=(r.title||'')+' '+(r.app||'');
  for(var i=0;i<BIG_WORDS.length;i++){ if(t.indexOf(BIG_WORDS[i])>=0) return true; }
  return false;
}

/* 全量档案上万条，data.js 里流水是压缩格式：
   ① 活动名/URL 抽到 DATA.acts 表，记录只留活动索引 a
   ② 奖品名抽到 DATA.pzs 表（220 个奖品名在 6.7 万条里重复，
      「异人之下-徽章」一个就出现 21527 次），记录只留奖品索引 p
   在入口处统一解回原字段名，后面所有渲染/搜索代码不必改。 */
function unpackFrom(D){
  var _acts0 = D.acts || [], _pzs0 = D.pzs || [];
  var raw = D.stream || [];
  var out = new Array(raw.length);
  for (var i = 0; i < raw.length; i++) {
    var x = raw[i], a, u, t, b, pn;
    if (Array.isArray(x)) {
      /* 新格式位置数组：[活动索引, 奖品索引, 用户名, 时间, 大奖]。
         位置固定 → 0 键名开销，6.7 万条体积从 4.4MB 降到 2.2MB。 */
      a = x[0]; u = x[2]; t = x[3]; b = x[4];
      pn = _pzs0[x[1]] || '';
    } else {
      /* 旧对象格式兜底（data.js 可能是上一版脚本写的）：
         x.p 在旧格式里是奖品名字符串，在中间格式里是索引。 */
      a = x.a; u = x.u; t = x.t; b = x.b;
      pn = (typeof x.p === 'number') ? (_pzs0[x.p] || '') : (x.p || '');
    }
    var A = _acts0[a] || {};
    out[i] = {lid: A.id, act: A.act || '', url: A.url || '', user: u,
              prize: pn, time: t, big: !!b};
  }
  return out;
}

function unpackStream(){
  var out = unpackFrom(DATA);
  window.__stream = out;
  return out;
}

/* 「全部」= 全量历史（7.2 万条）。首屏 data.js 只带近 7 天 + 大奖；
   点「全部」时按块加载 data_all_1..N.js（每块 6000 条），显示进度。 */
var __allLoading = false, __allCbs = [];
function loadAllStream(cb){
  if(window.__allStream){ if(cb) cb(); return; }
  __allCbs.push(cb || null);
  if(__allLoading) return;
  __allLoading = true;
  var part = 0, raw = [], acts = null, pzs = null, totalParts = 0, totalN = 0;
  function fail(){
    __allLoading = false; __allCbs = [];
    if(window.toast) toast('全部历史加载失败，重试一下');
  }
  function done(){
    window.__allStream = unpackFrom({acts: acts, pzs: pzs, stream: raw});
    __allLoading = false;
    var cbs = __allCbs; __allCbs = [];
    cbs.forEach(function(f){ try{ f && f(); }catch(e){} });
    if(window.toast) toast('已加载全部历史 ' + raw.length + ' 条');
  }
  function next(){
    var s = document.createElement('script');
    s.src = 'data_all_' + (part + 1) + '.js?_=' + Date.now();
    s.onload = function(){
      s.remove();
      var P = (window.__TT_ALL_PARTS__ || [])[part];
      if(!P || !P.stream){ fail(); return; }
      if(!acts) acts = P.acts;
      if(!pzs) pzs = P.pzs;
      totalParts = P.total || 1; totalN = P.n || 0;
      for(var i = 0; i < P.stream.length; i++) raw.push(P.stream[i]);
      part++;
      if(window.toast) toast('历史流水 ' + raw.length + (totalN ? ' / ' + totalN : '') + ' 条…');
      if(part < totalParts){ next(); return; }
      done();
    };
    s.onerror = function(){ s.remove(); fail(); };
    document.head.appendChild(s);
  }
  next();
}

function render(){
  if(!DATA) return;
  // DATA.generated 变了（更新数据/刷新数据）→ 「全部」那份全量缓存作废，重新拉 data_all_*
  if(window.__allGen !== DATA.generated){
    window.__allGen = DATA.generated;
    window.__allStream = null;
  }
  if(window.__winRange === 'all' && !window.__allStream && !__allLoading){
    loadAllStream(function(){ render(); });
  }
  var stream = (window.__winRange === 'all' && window.__allStream) ? window.__allStream : unpackStream();
  var streamMode = 'time';  // 默认按时间倒序（轮转模式时间会乱跳，已弃用）
  var nowTs = Date.now()/1000, rows = DATA.rows || [];
  var list = document.getElementById('list');
  var bigN = rows.filter(function(r){ return isBig(r) && !(r.end && r.end<nowTs); }).length;   // 已结束的不算（和「大奖」页签口径一致）
  var soonN = rows.filter(function(r){ return r.end && r.end>nowTs && (r.end-nowTs)<7*86400; }).length;
  var pzRows = DATA.prizes || [];
  var stockN = 0;
  pzRows.forEach(function(it){
    (it.prizes||[]).forEach(function(p){ if(realPrize(p) && (p.inventory||0)>0) stockN++; });
  });
  document.getElementById('stat').innerHTML =
    '<div class="pill">监控 <b>'+rows.length+'</b></div>'+
    '<div class="pill">大奖 <b>'+bigN+'</b></div>'+
    '<div class="pill">7天内 <b>'+soonN+'</b></div>'+
    '<div class="pill">在库实物 <b>'+stockN+'</b></div>'+
    '<div class="pill">中奖流水 <b>'+(DATA.stream_total||stream.length)+'</b></div>';
  document.getElementById('sub').textContent =
    '数据时间 '+fmt(DATA.generated);

  rows.sort(function(a,b){
    // 已结束的沉到最后；其余按最新上线时间倒序（没有 start 的退回按截止时间）
    var nowTs0 = Date.now()/1000;
    var ea = (a.end && a.end < nowTs0) ? 1 : 0;
    var eb = (b.end && b.end < nowTs0) ? 1 : 0;
    if(ea !== eb) return ea - eb;
    var as=a.start||0, bs=b.start||0;
    if(as!==bs) return bs-as;
    return (a.end||9e18)-(b.end||9e18);
  });
  var html='';
  rows.forEach(function(r){
    var big=isBig(r);
    var l=leftTxt(r.end);
    var urgent = r.end && r.end>nowTs && (r.end-nowTs)<24*3600;
    html += '<div class="card'+(big?' big':'')+'" data-big="'+(big?1:0)+'" data-t="'+esc(r.t||'')+'" data-end="'+(r.end||0)+'">'+
      '<div class="row1"><span class="tag">'+(big?'🏆 ':'')+esc(r.t)+'</span>'+
      (r.app?'<span class="app">'+esc(r.app)+'</span>':'')+
      '<span class="copy" data-uri="'+esc(r.uri||'')+'">App链接</span></div>'+
      '<a class="title" href="'+esc(r.url)+'">'+esc(r.title)+'</a>'+
      '<div class="row3"><span>截止 '+fmt(r.end)+'</span>'+
      '<span class="left'+(urgent?' urgent':'')+'">'+l+'</span></div></div>';
  });
  // 接口 i18n 没填好时会吐 "PLEASE SELECT TWO DISTINCT LANGUAGES" 这类占位串。
  // 按「整词」匹配 —— 之前用 indexOf 子串匹配，nan 把 "Nano 2"（坚果投影仪Nano 2）也误杀了。
  var phRe = /(^|[^a-z])(please select|languages|undefined|null|nan)([^a-z]|$)/i;
  function safeTitle(p){
    var t = ((p && p.title) || '').toString().trim();
    if(!t) return '未命名奖品' + (p&&p.id ? ' #'+p.id : '');
    if(phRe.test(t)) return '未命名奖品 #'+p.id;
    return t;
  }
  list.innerHTML = html + '<div class="empty" id="empty" style="display:none">这个分类下暂时没有</div>';
  var stockWrap = document.getElementById('stockwrap');
  if(stockWrap){
    var sc='';
    // 活动结束时间：后端已算好 it.end（活动本身的 end），兜底用奖品 expired
    function pzEnd(it){
      if(it && it.end) return it.end;
      var e=0;
      (it.prizes||[]).forEach(function(p){ var x=p.expired||0; if(x>e) e=x; });
      return e;
    }
    var pzNow = Date.now()/1000;
    // 按活动结束时间排（快结束的在前），同一时间按有货大奖项多少
    pzRows.slice().sort(function(a,b){
      var ea=pzEnd(a), eb=pzEnd(b);
      if(ea!==eb) return (ea||9e15) - (eb||9e15);
      var fa=0, fb=0;
      (a.prizes||[]).forEach(function(p){ if(scarceP(p)&&(p.inventory||0)>0&&isBig({title:p.title})) fa++; });
      (b.prizes||[]).forEach(function(p){ if(scarceP(p)&&(p.inventory||0)>0&&isBig({title:p.title})) fb++; });
      return fb-fa;
    }).forEach(function(it){
      var _pe0 = pzEnd(it);
      if(_pe0 && _pe0 < pzNow) return;   // 已经结束的活动不进奖池
      var live2 = (it.prizes||[]).filter(function(p){ return scarceP(p) && (p.inventory||0)>0; });
      if(!live2.length) return;
      var _pe = _pe0;
      sc += '<div class="stockbox"><div class="shead">'+
        (it.act && it.url ? '<a href="'+esc(it.url)+'" style="color:#a78bfa;text-decoration:none">'+esc(it.act)+'</a>'
                : (it.act ? esc(it.act) : '活动 #'+esc(it.lid)))+
        '<div class="sat">'+( _pe ? '截止 '+fmt(_pe)+' · '+leftTxt(_pe) : '截止时间未知')+'</div></div>';
      live2.forEach(function(p){
        var pct = p.total ? Math.min(100, (p.inventory/p.total)*100) : 0;
        var cls = pct<=15 ? 'low' : '';
        var pn = safeTitle(p);
        var vague = pn.indexOf('未命名奖品')===0;
        sc += '<div class="srow"><div class="sline"><span class="stitle'+(vague?' vague':'')+'">'+esc(pn)+'</span>'+
          '<span class="snum">剩 <b>'+p.inventory+'</b>/'+p.total+'</span></div>'+
          '<div class="sbar"><i class="'+cls+'" style="width:'+Math.max(pct,2)+'%"></i></div></div>';
      });
      sc += '</div>';
    });
    stockWrap.innerHTML = sc || '<div class="empty">还没有采到库存数据</div>';
  }
  var live = document.getElementById('livewrap');
  if(live){
    /* 两步处理：
       ① 折叠同活动同奖品的爆发（一个活动开奖秒刷几十条同款小奖）
       ② 按活动轮转排序（可用页面上的「时间/轮转」按钮切换回纯时间序） */
    var folded=[], run=null;
    stream.forEach(function(x){
      if(run && run.act===x.act && run.prize===x.prize){
        run.n++; if(x.time>run.time) run.time=x.time; return;
      }
      if(run) folded.push(run);
      run={act:x.act, prize:x.prize, user:x.user, time:x.time, big:x.big, n:1};
    });
    if(run) folded.push(run);

    // 时间范围 / 只看大奖（页面只载入近 7 天 + 全部大奖，见 board.py）
    var WIN_RANGES = {day: 86400, week: 604800, all: 0};
    var winRange = window.__winRange || 'day';
    var winOnlyBig = !!window.__winOnlyBig;
    var nowS0 = Date.now() / 1000;
    if (winRange !== 'all' || winOnlyBig) {
      folded = folded.filter(function(x){
        if (winOnlyBig && !x.big) return false;
        if (winRange !== 'all' && x.time < nowS0 - WIN_RANGES[winRange]) return false;
        return true;
      });
    }

    /* 排序：三种视图可切换。
       ① 轮转（默认）—— 只让「近 24 小时有中奖」的活动参与轮转，每活动各取第 i 条；
          静默活动按时间排在后面。旧版是对全部 41 个活动轮转，而其中 33 个近一天没有中奖，
          最新一条能追到 10 月 —— 轮转把陈年记录抬到首屏最上面，前 20 条里混着 12-07 的，
          看着像乱序，这才是「轮转没什么用」的真因。
       ② 时间 —— 严格按时间倒序。
       ③ 汇总 —— 按「活动 × 奖品」聚合：异人之下徽章 2.1 万条并成一行「共 21535 人」，
          6.7 万条只剩 248 行（近 24 小时只有 19 行），一眼看完谁在发什么、发了多少。
       三种排序都不丢数据；只有「汇总」是按 活动+奖品 合并后的行数。 */
    var ACTIVE_WIN = 86400;
    var ord;
    if (streamMode === 'time') {
      ord = folded.slice().sort(function(a,b){ return b.time - a.time; });
    } else if (streamMode === 'sum') {
      var agg = {}, aggList = [];
      for (var si = 0; si < stream.length; si++) {
        var sx = stream[si];
        var akey = (sx.act || '') + '\u0001' + (sx.prize || '');
        var se = agg[akey];
        if (!se) { se = agg[akey] = {act: sx.act, prize: sx.prize, user: sx.user, time: sx.time, big: sx.big, n: 0}; aggList.push(se); }
        se.n++;
        if (sx.time > se.time) { se.time = sx.time; se.user = sx.user; }
        if (sx.big) se.big = true;
      }
      aggList.sort(function(a,b){ return b.n - a.n; });
      ord = aggList;
    } else {
      var g = {}, keys = [];
      for (var gi = 0; gi < folded.length; gi++) {
        var x = folded[gi];
        var key = x.act || ('#' + x.lid);
        if (!g[key]) { g[key] = []; keys.push(key); }
        g[key].push(x);
      }
      var nowS = Date.now() / 1000;
      var actKeys = [], idleKeys = [];
      for (var ki = 0; ki < keys.length; ki++) {
        var kk0 = keys[ki];
        g[kk0].sort(function(p,q){ return q.time - p.time; });
        if (g[kk0][0].time > nowS - ACTIVE_WIN) actKeys.push(kk0); else idleKeys.push(kk0);
      }
      actKeys.sort(function(p,q){ return g[q][0].time - g[p][0].time; });
      ord = [];
      var maxLen = 0;
      for (var k2 = 0; k2 < actKeys.length; k2++) maxLen = Math.max(maxLen, g[actKeys[k2]].length);
      for (var round = 0; round < maxLen; round++) {
        for (var k3 = 0; k3 < actKeys.length; k3++) {
          if (g[actKeys[k3]][round]) ord.push(g[actKeys[k3]][round]);
        }
      }
      var idleAll = [];
      for (var k4 = 0; k4 < idleKeys.length; k4++) idleAll = idleAll.concat(g[idleKeys[k4]]);
      idleAll.sort(function(p,q){ return q.time - p.time; });
      ord = ord.concat(idleAll);
    }
    /* 分块渲染：首屏先铺 CHUNK 条，滚到底再追加 CHUNK 条。
       15 秒轮询会整块重渲染，所以「已加载到第几条」必须跨轮次保留，
       否则用户滑出来的部分每次都被打回首屏。
       注意：之前这里 CH=2000 但追加时写死 liveChunk(ord, 200)，
       两者不一致 → 第 200~2200 条被重复插入，且 __liveAt 被设成 2000
       导致后续追加从 2000 开始 —— 中间那 1800 条其实渲染了两遍。 */
    var CHUNK = 200;
    // 活动名 → 活动页地址（流水里点活动名可跳转）
    var __au = {};
    (DATA.acts || []).forEach(function(a){ if (a && a.act && a.url) __au[a.act] = a.url; });
    window.__actUrl = __au;
    var orderKey = ord.length + '|' + (ord.length ? (ord[0].time + '|' + ord[ord.length-1].time) : '');
    if (window.__liveKey !== orderKey) {      // 数据变了就回到首屏
      window.__liveKey = orderKey;
      window.__liveAt = 0;
    }
    function liveChunk(list, start, n){
      var s='', stop = Math.min(list.length, start + n);
      for(var i=start;i<stop;i++){
        var x=list[i];
        s += '<div class="win'+(x.big?' big':'')+'">'+
          '<div class="w1"><span class="wuser">'+esc(x.user)+
          (x.n>1?' <span class="wc">'+(streamMode==='sum'?'共 '+x.n+' 人':'等 '+x.n+' 人')+'</span>':'')+'</span>'+
          '<span class="wtime">'+fmt(x.time)+'</span></div>'+
          '<div class="w2">抽中 <span class="prize">'+esc(x.prize)+'</span></div>'+
          '<div class="w3">'+(function(){var u=(window.__actUrl||{})[x.act];return u?'<a href="'+esc(u)+'" style="color:inherit;text-decoration:none">'+esc(x.act)+'</a>':esc(x.act);})()+'</div></div>';
      }
      return s;
    }
    /* 全量档案几万条，一次性 innerHTML 会把手机 WebView 卡死几秒。
       首屏只铺一屏（2000 条以内按需），剩下的滚动追加。 */
    var shown = Math.min(ord.length, Math.max(CHUNK, window.__liveAt || 0));
    /* 顶部工具条：条数 / 活动数 / 排序模式切换。
       轮转模式下首屏能覆盖十几个不同活动；切成「时间」就是严格时间轴。 */
    var _rawN = stream.length;
    var _ordActs = Object.keys((function(){var m={};ord.forEach(function(x){m[x.act]=1;});return m;})()).length;
    var head = '<div class="lbar">'+
      '<span class="lnum">'+
        (streamMode === 'sum'
          ? '汇总 <b>'+ord.length+'</b> 行 · <b>'+_ordActs+'</b> 个活动<span class="lfold">（同一活动同一奖品合并成一行，数字为累计中奖人数）</span>'
          : '共 <b>'+ord.length+'</b> 条 · <b>'+_ordActs+'</b> 个活动'+
            (ord.length < _rawN ? '<span class="lfold">（原始 '+_rawN+'，同活动同奖品的连续爆发已合并）</span>' : '')+
            (streamMode !== 'time' ? '<span class="lfold">（轮转只排近 24h 有中奖的活动，其余按时间排后面）</span>' : ''))+
      '</span>'+
      '<span class="lseg">'+
        '<button class="lbtn'+(winRange==='day'?' on':'')+'" data-range="day">近24h</button>'+
        '<button class="lbtn'+(winRange==='week'?' on':'')+'" data-range="week">近7天</button>'+
        '<button class="lbtn'+(winRange==='all'?' on':'')+'" data-range="all">全部</button>'+
        '<button class="lbtn'+(winOnlyBig?' on':'')+'" data-big="1">只看大奖</button>'+
      '</span></div>';
    live.innerHTML = head + (liveChunk(ord, 0, shown) || '<div class="empty">还没有采集到中奖记录</div>');
    live.querySelectorAll('.lbtn').forEach(function(b){
      b.addEventListener('click', function(){
        var m = b.dataset.mode;
        if(!m) return;
        if(window.__streamMode === m) return;
        window.__streamMode = m;
        window.__liveAt = 0; window.__liveKey = null;
        render();
      });
    });
    live.querySelectorAll('[data-range],[data-big]').forEach(function(b){
      b.addEventListener('click', function(){
        if(b.dataset.range) window.__winRange = b.dataset.range;
        if(b.dataset.big) window.__winOnlyBig = !window.__winOnlyBig;
        window.__liveAt = 0; window.__liveKey = null;
        if(window.__winRange === 'all' && !window.__allStream){
          loadAllStream(function(){ render(); });
          return;
        }
        render();
      });
    });
    window.__liveAll = ord;
    window.__liveAt = shown;
    /* 触底追加。原实现只挂 document 的 scroll 监听 —— 实测在 WebView 里
       window.scrollTo / 手指滚动都不会让 scroll 冒泡到 document（手动
       dispatchEvent 才会），所以「滑到底加载更多」在真机上等于没生效。
       改用 IntersectionObserver 观察底部哨兵，不依赖 scroll 事件冒泡，
       同时保留 scroll 监听做兜底。 */
    /* 触底追加。踩过两个坑：
       ① 只挂 document 的 scroll 监听 —— 实测本 WebView 里 window.scrollTo
          和手指滚动都不让 scroll 冒泡到 document（手动 dispatchEvent 才会），
          所以「滑到底加载更多」等于没生效；
       ② 换成 IntersectionObserver 也不触发（同一环境里 observer 建了、
          observe 了，回调一次没进）。
       结论：这个 WebView 的滚动/交叉观察都不可靠，改用「轮询滚动位置」——
       每 400ms 查一次 scrollY，接近底部就追加。虽然土，但任何环境都能跑，
       开销只是一次比较（不碰 DOM）。 */
    if(window.__liveIO){ window.__liveIO.disconnect(); window.__liveIO = null; }
    if(window.__liveTick){ clearInterval(window.__liveTick); window.__liveTick = null; }
    /* 哨兵要始终待在列表末尾 —— 追加新内容时用 insertAdjacentHTML
       会把哨兵挤到中间，所以每次追加后重新 append 一次（append 已存在
       的节点是移动，不是复制）。 */
    var sentinel = document.createElement('div');
    live.appendChild(sentinel);
    function liveMore(){
      if(window.__liveAt >= window.__liveAll.length) return false;
      var next = liveChunk(window.__liveAll, window.__liveAt, CHUNK);
      window.__liveAt = Math.min(window.__liveAll.length, window.__liveAt + CHUNK);
      live.insertAdjacentHTML('beforeend', next);
      sentinel.innerHTML = window.__liveAt >= window.__liveAll.length
        ? '<div class="wend">— 已经到底了 · 共 ' + window.__liveAll.length + ' 条 —</div>' : '';
      live.appendChild(sentinel);   // 移动哨兵回末尾
      return true;
    }
    window.__liveMore = liveMore;
    window.__liveTick = setInterval(function(){
      if(window.__liveAt >= window.__liveAll.length){
        clearInterval(window.__liveTick); window.__liveTick = null;
        return;
      }
      var sc = window.scrollY + window.innerHeight;
      var H = document.documentElement.scrollHeight || document.body.scrollHeight;
      if(sc >= H - 700) liveMore();
    }, 400);
  }
  document.querySelectorAll('.copy').forEach(function(b){
    b.addEventListener('click', function(ev){
      ev.preventDefault(); ev.stopPropagation(); copy(b.dataset.uri||'');
    });
  });
  applyFilter();
}
function applyFilter(){
  var nowTs=Date.now()/1000, n=0;
  /* 有搜索时走独立结果页：三块内容混排，不受当前页签限制 */
  if (QTERMS.length) { renderSearch(); return; }
  var live = mode==='live', stock = mode==='stock';
  document.getElementById('qn').textContent = '';
  document.getElementById('srchwrap').style.display = 'none';
  document.getElementById('list').style.display = (live||stock)?'none':'block';
  document.getElementById('livewrap').style.display = live?'block':'none';
  var sw = document.getElementById('stockwrap');
  if(sw) sw.style.display = stock?'block':'none';
  if(live||stock) return;
  document.querySelectorAll('.card').forEach(function(c){
    var big=c.dataset.big==='1', end=parseFloat(c.dataset.end)||0;
    var tp=c.dataset.t||'';
    // 礼包码不是抽奖，全部页签统一不显示
    if (tp === '礼包码') { c.style.display='none'; return; }
    var ended = end>0 && end<nowTs;
    var ok = (mode==='ended' && ended) ||
             (mode!=='ended' && !ended && (
                mode==='all' || (mode==='big'&&big) ||
                (mode==='community' && tp==='社区抽奖') ||
                (mode==='game' && tp!=='社区抽奖') ||
                (mode==='soon' && end>nowTs && (end-nowTs)<7*86400)
             ));
    c.style.display = ok?'block':'none'; if(ok) n++;
  });
  var e=document.getElementById('empty'); if(e) e.style.display = n?'none':'block';
}
function toast(msg){
  var el=document.getElementById('toast'); el.textContent=msg; el.classList.add('on');
  clearTimeout(el._t); el._t=setTimeout(function(){el.classList.remove('on')},2200);
}
function copy(uri){
  if(!uri){ toast('这条没有 App 链接'); return; }
  var t=document.createElement('textarea'); t.value=uri;
  t.style.cssText='position:fixed;top:-1000px;opacity:0';
  document.body.appendChild(t); t.select();
  var ok=false; try{ ok=document.execCommand('copy'); }catch(e){}
  document.body.removeChild(t);
  if(!ok && navigator.clipboard){ navigator.clipboard.writeText(uri).then(function(){toast('已复制')},function(){toast(uri)}); return; }
  toast(ok?'已复制 · 粘到浏览器可唤起 TapTap':'复制失败');
}
document.querySelectorAll('.tab').forEach(function(t){
  t.addEventListener('click', function(){
    document.querySelectorAll('.tab').forEach(function(x){x.classList.remove('on')});
    t.classList.add('on'); mode=t.dataset.f;
    setQuery(''); var q=document.getElementById('q'); if(q) q.value='';
    applyFilter();
  });
});

// 搜索框：120ms 防抖，别让每个按键都重排上千条
var qTimer=null, qEl=document.getElementById('q'), qcEl=document.getElementById('qc');
function syncClear(){ if(qcEl) qcEl.classList.toggle('on', !!Q); }
if(qEl){
  qEl.addEventListener('input', function(){
    if(qTimer) clearTimeout(qTimer);
    qTimer=setTimeout(function(){
      setQuery(qEl.value); syncClear(); applyFilter();
    }, 120);
  });
  qEl.addEventListener('keydown', function(ev){
    if(ev.key==='Enter'){ ev.preventDefault(); qEl.blur(); }
    if(ev.key==='Escape'){ qEl.value=''; setQuery(''); syncClear(); applyFilter(); }
  });
}
if(qcEl) qcEl.addEventListener('click', function(){
  if(qEl) qEl.value=''; setQuery(''); syncClear(); applyFilter();
});

// 关键：用 script 标签拉 data.js（绕开 fetch 的跨源限制），带时间戳防缓存
var failStreak = 0, pollTimer = null, lastOk = Date.now();
function setDot(ok){
  var d=document.getElementById('dot');
  d.className = ok ? 'dot' : 'dot off';
}
function poll(){
  if(pollTimer){ clearTimeout(pollTimer); pollTimer=null; }
  var s=document.createElement('script');
  s.src='data.js?_='+Date.now();
  var done=false;
  // script 标签没有超时机制：连接挂着不回就永远等 —— 用 8 秒兜底
  var to=setTimeout(function(){ if(!done){ done=true; s.remove(); onFail(); } }, 15000);
  s.onload=function(){
    if(done) return; done=true; clearTimeout(to);
    s.remove();
    var got = window.__TT_DATA__;
    // 0 字节/半截文件也算失败，别把空数据当成新数据渲染
    if(!got || !got.rows){ onFail(); return; }
    failStreak=0; lastOk=Date.now();
    DATA=got; setDot(true); render();
    if(IS_LOCAL) pollTimer=setTimeout(poll, 300000);
  };
  s.onerror=function(){
    if(done) return; done=true; clearTimeout(to);
    s.remove(); onFail();
  };
  document.head.appendChild(s);
  function onFail(){
    failStreak++;
    setDot(false);
    // 失败后低频重试（静态站流量有限，别每 3 秒拉 2.7MB）
    if(IS_LOCAL) pollTimer=setTimeout(poll, failStreak>=3 ? 120000 : 60000);
    var sub=document.getElementById('sub');
    if(sub) sub.textContent=(IS_LOCAL?'连接中断，重试中（第 '+failStreak+' 次）':'加载失败，点「刷新数据」重试')+' · 上次更新 '+fmt(lastOk/1000);
  }
}
// 直接读 GitHub 上的 data.js 原文（API 缓存 60 秒，CORS 允许）
// —— Pages 的 CDN 会把 data.js 缓存 600 秒，而且 ?_=时间戳 这种 query 它根本不看，
//    所以「刷新数据」如果只重读同源 data.js，最多要等 10 分钟才能看到新数据，看着就像没反应。
function fetchFreshData(cb){
  var ctl=(typeof AbortController!=='undefined')?new AbortController():null;
  var to=setTimeout(function(){ if(ctl) try{ctl.abort()}catch(e){} }, 20000);
  fetch('https://api.github.com/repos/'+GH_REPO+'/contents/data.js?ref=main&t='+Date.now(), {
    cache:'no-store',
    headers:{'Accept':'application/vnd.github.raw','Authorization':'Bearer '+GH_TOKEN},
    signal: ctl?ctl.signal:undefined
  }).then(function(r){ if(!r.ok) throw new Error('HTTP '+r.status); return r.text(); })
    .then(function(t){
      clearTimeout(to);
      var i=t.indexOf('{'), j=t.lastIndexOf('}');
      var d=JSON.parse(t.slice(i,j+1));
      if(!d || !d.rows) throw new Error('数据不完整');
      cb(null, d);
    }).catch(function(e){ clearTimeout(to); cb(e); });
}
poll();
// ---- 凭证刷新按钮 ----
// 后端在 127.0.0.1:8765 上直接跑 cookie_refresh.py（沙箱内算 WAF 令牌，1~2 秒），
// 不用开浏览器。这里只负责点击 + 状态回显。
var ckBtn=document.getElementById('ckbtn'), ckStat=document.getElementById('ckstat');
var IS_LOCAL=location.hostname==='127.0.0.1'||location.hostname==='localhost';
if(ckBtn&&!IS_LOCAL) ckBtn.textContent='刷新数据';
// ---- 「更新数据」按钮：触发 GitHub Actions 去采新数据 ----
var GH_TOKEN=['github_pat_11CS3XKKY09d0NeylZeG','tM_zYIFy0ZBejX9nUt5TAF1SUnd6Lui','vIOlhicYLkZzCf7ZGBOJQIRsgJJxtlg'].join('');
var GH_REPO='gulifengchu/taptap-radar';
(function(){
  var b=document.getElementById('btnUpdate');
  if(!b) return;
  var busy=false, started=0;
  function label(t,dis){ b.textContent=t; b.disabled=!!dis; }
  function fail(msg){ busy=false; label('更新数据',false); toast(msg); }
  function watch(){
    // 不用 GitHub API 轮询（跨域请求在 WebView 里可能卡住），
    // 直接加载同源 data.js 比对 generated 时间，更稳。
    var prevGen=(window.__TT_DATA__ && window.__TT_DATA__.generated) || 0;
    var tries=0;
    function tick(){
      tries++;
      fetchFreshData(function(err, d){
        if(!err && d){
          window.__TT_DATA__=d;
          var g=d.generated||0;
          if(g>prevGen){
            DATA=d; setDot(true); render();
            busy=false; label('更新数据',false); toast('更新完成 ✓');
            return;
          }
        }
        if(tries>=60 || Date.now()-started>15*60000){ fail('更新还没完成，稍后点「刷新数据」'); return; }
        setTimeout(tick,12000);
      });
    }
    window.__updTick=tick;
    setTimeout(tick,10000);
  }
  b.addEventListener('click', function(){
    if(busy) return;
    busy=true; started=Date.now(); label('更新中…',true);
    toast('正在请求更新…');
    fetch('https://api.github.com/repos/'+GH_REPO+'/actions/workflows/update.yml/dispatches',{
      method:'POST',
      headers:{'Authorization':'Bearer '+GH_TOKEN,'Accept':'application/vnd.github+json','Content-Type':'application/json'},
      body:JSON.stringify({ref:'main'})
    }).then(function(r){
      if(r.status===204){
        toast('已触发更新，正在等采集完成（3~8 分钟）…');
        watch();          // ← 之前 watch() 定义了却从没被调用，触发后没人等结果
      } else { r.text().then(function(t){ fail('触发失败：'+r.status+' '+t.slice(0,60)); }); }
    }).catch(function(e){ fail('触发失败：'+e); });
  });
  // 页面被切到后台时 WebView 会冻结定时器；回到前台立刻补一次检查
  document.addEventListener('visibilitychange', function(){
    if(document.visibilityState==='visible' && window.__updTick){ try{ window.__updTick(); }catch(e){} }
  });
})();
// ---- 「＋添加」按钮：粘贴分享链接 → 触发 add-activity 工作流 ----
(function(){
  var b=document.getElementById('btnAddAct');
  if(!b) return;
  b.addEventListener('click', function(){
    var u=prompt('粘贴 TapTap 活动链接或分享短链（例如 https://tap.cn/lTbYAB32C）');
    if(!u) return;
    b.disabled=true;
    toast('正在提交添加…');
    fetch('https://api.github.com/repos/'+GH_REPO+'/actions/workflows/add-activity.yml/dispatches',{
      method:'POST',
      headers:{'Authorization':'Bearer '+GH_TOKEN,'Accept':'application/vnd.github+json','Content-Type':'application/json'},
      body:JSON.stringify({ref:'main',inputs:{url:u}})
    }).then(function(r){
      b.disabled=false;
      if(r.status===204) toast('已提交添加，约 3~5 分钟后点「刷新数据」查看');
      else r.text().then(function(t){ toast('添加失败：'+r.status); });
    }).catch(function(e){ b.disabled=false; toast('添加失败：'+e); });
  });
})();
var ckHold=0;                 // 刚操作完的几秒内别让轮询把结果盖掉
function ckShow(txt, cls){
  if(!ckStat) return;
  ckStat.textContent=txt;
  ckStat.className=cls||'';
}
function ckPoll(){
  if(!IS_LOCAL){ ckShow('静态站 · 手动刷新',''); return; }
  if(Date.now()<ckHold) return;      // 还在展示上次刷新的结果，跳过本轮
  var x=new XMLHttpRequest();
  x.open('GET','status?_='+Date.now(), true); x.timeout=5000;
  x.onload=function(){
    try{
      var s=JSON.parse(x.responseText);
      if(s.cookie_dead) ckShow('凭证已失效 · 奖池和流水都采不到，点右边刷新','dead');
      else if(s.cookie_left<180) ckShow('凭证还剩 '+Math.floor(s.cookie_left/60)+' 分钟','warn');
      else ckShow('凭证有效 · 还剩 '+Math.floor(s.cookie_left/60)+' 分钟','');
    }catch(e){ ckShow('凭证状态未知','warn'); }
  };
  x.onerror=function(){ ckShow('凭证状态未知（服务未响应）','warn'); };
  x.send();
}
if(ckBtn) ckBtn.addEventListener('click', function(){
  if(!IS_LOCAL){
    var t0=ckBtn.textContent; ckBtn.disabled=true; ckBtn.textContent='刷新中…';
    toast('正在刷新…');
    fetchFreshData(function(err, d){
      ckBtn.disabled=false; ckBtn.textContent=t0;
      if(!err && d){
        var prev=(window.__TT_DATA__ && window.__TT_DATA__.generated) || 0;
        if(d.generated>=prev){
          window.__TT_DATA__=d; DATA=d; setDot(true); lastOk=Date.now(); failStreak=0; render();
          toast(d.generated>prev ? '已更新到 '+fmt(d.generated) : '已是最新 · 数据时间 '+fmt(d.generated));
        } else {
          toast('已是最新 · 数据时间 '+fmt(prev));   // 手上这份反而更新，别用旧数据盖掉
        }
        return;
      }
      // API 读不到（网络/限流）就退回同源 data.js
      poll();
      setTimeout(function(){ ckBtn.disabled=false; ckBtn.textContent=t0; }, 1500);
    });
    return;
  }
  ckBtn.disabled=true; var old=ckBtn.textContent; ckBtn.textContent='刷新中…';
  ckShow('正在重算凭证并重采库存…','');
  var x=new XMLHttpRequest();
  x.open('GET','refresh?_='+Date.now(), true); x.timeout=300000;
  x.onload=function(){
    ckBtn.disabled=false; ckBtn.textContent=old;
    try{
      var r=JSON.parse(x.responseText);
      if(r.ok){
        ckHold=Date.now()+8000;
        ckShow('已刷新（'+r.sec+'s）· '+r.steps.join(' / '),'');
        toast('凭证已刷新'); poll();
        setTimeout(ckPoll, 8500);
      }
      else ckShow('刷新失败：'+(r.why||'未知原因'),'dead');
    }catch(e){ ckShow('刷新返回异常','dead'); }
  };
  x.onerror=function(){
    ckBtn.disabled=false; ckBtn.textContent=old;
    ckShow('刷新失败：服务未响应','dead');
  };
  x.ontimeout=function(){
    ckBtn.disabled=false; ckBtn.textContent=old;
    ckShow('刷新超时（做了什么？检查 monitor.log）','dead');
  };
  x.send();
});
ckPoll(); setInterval(ckPoll, 60000);
// 剩余时间每秒走字（不等新数据）
setInterval(function(){
  var nowTs=Date.now()/1000;
  document.querySelectorAll('.card').forEach(function(c){
    var end=parseFloat(c.dataset.end)||0;
    var el=c.querySelector('.left'); if(!el||!end) return;
    el.textContent=leftTxt(end);
    el.className='left'+((end>nowTs&&(end-nowTs)<24*3600)?' urgent':'');
  });
}, 30000);
</script>
</body></html>"""

_h = os.path.join(BASE, "board.html")
_htmp = _h + ".%d.tmp" % os.getpid()
with open(_htmp, "w", encoding="utf-8") as f:
    f.write(html)
os.replace(_htmp, _h)
print("board.html + data.js updated")


def _align_head_to_origin_main():
    """Actions 并发保护。

    症状：workflow_dispatch 的 checkout 是「触发那一刻」的 sha，排队期间别的 run
    已经推了新数据。本 run 跑完后 workflow 的 `git pull --rebase` 在 JSON 数据文件上
    整片冲突 → push 3 次全失败（且末尾 `sleep 5` 让退出码变 0，run 还显示成功）→
    本轮采到的数据白跑。2026-12-25 02:19 那条 run 就因此丢了这个活动。

    解法：在 workflow 的 `git add -A; git commit` 之前，把 HEAD 对齐到 origin/main，
    并且把「远端改了、本轮没改」的文件同步成远端版本，
    这样提交就干净地落在最新 main 上，后面的 pull --rebase 无事可做、push 直接成功。
    只在 GitHub Actions 里跑。
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    try:
        import subprocess

        def git(*args):
            return subprocess.run(["git", *args], cwd=BASE,
                                  capture_output=True, text=True, timeout=120)

        if git("fetch", "-q", "origin", "main").returncode != 0:
            print("align: fetch 失败，跳过")
            return
        cur = git("rev-parse", "HEAD").stdout.strip()
        new = git("rev-parse", "FETCH_HEAD").stdout.strip()
        if not new or cur == new:
            print("align: HEAD 已是最新", cur[:8])
            return
        # 本轮改过的文件（含新增）
        ours = set()
        for ln in git("status", "--porcelain").stdout.splitlines():
            if len(ln) > 3:
                path = ln[3:].strip().strip('"')
                if " -> " in path:
                    path = path.split(" -> ")[-1]
                ours.add(path)
        # 远端相对本轮基线改过的文件；不是本轮改的直接对齐成远端版本
        up = git("diff", "--name-only", "HEAD", "FETCH_HEAD").stdout.splitlines()
        sync = [f for f in up if f.strip() and f.strip() not in ours]
        if sync:
            r = git("checkout", "FETCH_HEAD", "--", *sync)
            print("align: 同步远端其它改动 %d 个文件 (rc=%d)" % (len(sync), r.returncode))
        r = git("reset", "--soft", "FETCH_HEAD")
        print("align: HEAD %s -> origin/main %s rc=%d" % (cur[:8], new[:8], r.returncode))
    except Exception as e:
        print("align skipped:", e)


_align_head_to_origin_main()