#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""prize.py — TapTap 活动奖品库存采集

两条接口：
  抽奖类  /webapiv2/activity/lottery/v1/prize-list?lottery_id=N
两者都受阿里云 WAF 保护，需要一对同源的 acw_tc + acw_sc__v2。

cookie 来源：`waf_pair.json`（由浏览器通道刷新写入），格式：
  {"acw_tc": "...", "acw_sc__v2": "1234cf0d46-...", "at": <unix ts>}
有它就能在沙箱里批量直连，平均 0.36s/个，一对可复用数十分钟。

用法：
  python3 prize.py --status               # 检查 cookie 与数据状态
  python3 prize.py --refresh-hint         # 打印需要让浏览器跑的 JS（取 cookie）
  python3 prize.py --save-pair TC V2      # 手动写入 cookie 对
  python3 prize.py --batch [--limit N]    # 抓库存
  python3 prize.py --show                 # 展示有货的实物奖
"""
import json, os, re, sys, time, subprocess

BASE = os.path.dirname(os.path.abspath(__file__))
PAIR = os.path.join(BASE, 'waf_pair.json')
OUT = os.path.join(BASE, 'prizes.json')
MAPF = os.path.join(BASE, 'lottery_map.json')
CUR = os.path.join(BASE, 'current.json')

UA = 'Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/122 Mobile Safari/537.36'
XU = ('V=1&PN=WebActivity&LANG=zh_CN&VN_CODE=1&LOC=CN&PLT=Android&DS=Android'
      '&UID=0a1b2c3d4e5f&OS=Android&OSV=14')

COOKIE_TTL = 900           # 一对 cookie 的保守寿命（秒）
# 实测：20:59 写入 → 21:06 全成功 → 21:14 已 11 成 28 拦 → 21:47 全灭。
# 真实可用期大约 12~15 分钟，1500 秒过于乐观，会让采集在上半段白白被拦。
LOT_URL = 'https://www.taptap.cn/webapiv2/activity/lottery/v1/prize-list?lottery_id='


# ---------- cookie 对 ----------
def load_pair():
    if not os.path.exists(PAIR):
        return None
    try:
        d = json.load(open(PAIR, encoding='utf-8'))
    except Exception:
        return None
    if not d.get('acw_sc__v2'):
        return None
    return d


def save_pair(tc, v2):
    d = {'acw_tc': (tc or '').strip(), 'acw_sc__v2': (v2 or '').strip(),
         'at': int(time.time())}
    with open(PAIR, 'w', encoding='utf-8') as f:
        json.dump(d, f, indent=1)
    print('[cookie] 已保存，v2 前缀=%s' % d['acw_sc__v2'][:12])


def cookie_header(pair):
    if not pair:
        return None
    h = []
    if pair.get('acw_tc'):
        h.append('acw_tc=' + pair['acw_tc'])
    if pair.get('acw_sc__v2'):
        h.append('acw_sc__v2=' + pair['acw_sc__v2'])
    return '; '.join(h) or None


REFRESH_JS = """(async () => {
  try { await fetch('https://www.taptap.cn/webapiv2/activity/lottery/v1/prize-list?lottery_id=1384'); } catch(e) {}
  const c = document.cookie.split('; ').reduce((a,x)=>{const i=x.indexOf('=');a[x.slice(0,i)]=x.slice(i+1);return a;},{});
  return JSON.stringify({acw_tc: c['acw_tc']||'', acw_sc__v2: c['acw_sc__v2']||''});
})()"""


def refresh_hint():
    print('当前 cookie 对：')
    p = load_pair()
    if p:
        age = int(time.time()) - p.get('at', 0)
        print('  at=%s 已过 %d 秒（建议 <%d）' % (time.strftime('%H:%M:%S', time.localtime(p['at'])), age, COOKIE_TTL))
    else:
        print('  （无）')
    print('\n在浏览器标签执行这段 JS，把返回值写进 waf_pair.json：\n')
    print(REFRESH_JS)


# ---------- 请求 ----------
def _req_rc(url, pair, timeout=15, retry=2):
    """返回 (body, 是否网络/HTTP 层成功)。

    原来 _req 只返回 body，curl 失败（超时/DNS/连接被拒）时 body 是空串，
    调用方 __json_of 得到 None 就直接判定成 'WAF' —— 一次网络抖动就被误报成
    cookie 失效，进而触发「全量 WAF 告警」。4399 那边 fetch() 有 3 次重试，
    TapTap 这边完全没有，这是两边最实质的差距。
    """
    cmd_base = ['curl', '-sS', '-m', str(timeout), url,
                '-H', 'User-Agent: ' + UA, '-H', 'X-UA: ' + XU]
    ck = cookie_header(pair)
    if ck:
        cmd_base += ['-H', 'Cookie: ' + ck]
    last = None
    for i in range(retry):
        try:
            r = subprocess.run(cmd_base, capture_output=True, text=True)
        except Exception as e:
            last = e
            time.sleep(1 + i)
            continue
        out = r.stdout or ''
        # curl 退出码非 0 -> 网络层没打通（超时、DNS、拒连）
        if r.returncode != 0 or not out.strip():
            last = r.stderr or ('rc=%d' % r.returncode)
            time.sleep(1 + i)
            continue
        return out, True
    print('[req] 网络失败（非 WAF）：%s' % (str(last)[:120]))
    return '', False


def _req(url, pair, timeout=15, retry=2):
    """兼容旧签名：只关心 body 的调用方仍可用。"""
    return _req_rc(url, pair, timeout, retry)[0]


def _json_of(text):
    if not text or not text.lstrip().startswith('{'):
        return None
    try:
        return json.loads(text)
    except Exception:
        return None


def fetch_prizes(kind, ident, pair):
    """kind: 'lot'（兑换类 'exc' 已停采）。返回 (list, status)
    抽奖类需要 acw_tc + acw_sc__v2 这一对。"""
    if kind != 'lot':
        return [], 'skip'
    txt, net_ok = _req_rc(LOT_URL + str(ident), pair)
    if not net_ok:
        # 网络没打通，不能怪 cookie。返回单独状态，避免污染 WAF 计数。
        return None, 'net'
    j = _json_of(txt)
    if j is None:
        return None, 'WAF'
    d = j.get('data') or {}
    lst = d.get('list') or d.get('prizes') or []
    if not lst:
        return [], 'empty'
    return lst, 'ok'


PH = ('please select two distinct languages', 'please select', 'undefined', 'null', 'nan')

def clean_title(raw, pid):
    """接口偶尔返回空标题或 i18n 占位串（如 PLEASE SELECT TWO DISTINCT LANGUAGES），
    这里统一兜底，并保留 id 以便追溯。"""
    t = (raw or '').strip()
    low = t.lower()
    # 整词匹配，别用 startswith（"Nano 2" 这种正常奖品名会撞上 nan）
    if not t or any(low == x or re.search(r'(^|[^a-z])' + re.escape(x) + r'([^a-z]|$)', low) for x in PH):
        return f'未命名奖品 #{pid}' if pid is not None else '未命名奖品'
    return t


def trim(lst):
    out = []
    for p in lst:
        out.append({
            'id': p.get('id'),
            'title': clean_title(p.get('title'), p.get('id')),
            'raw_title': p.get('title'),
            'type': p.get('type'),
            'total': p.get('total'), 'inventory': p.get('inventory'),
            'probability': p.get('probability'),
            'expired': p.get('expired_time'),
        })
    return out


# ---------- 活动 ID ----------
def _nuxt_arr(html):
    """解析海报页 __NUXT_DATA__ 的索引数组；失败返回 None"""
    m = re.search(r'id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def _deref(arr, raw):
    """NUXT 里 `"lottery_id":1453` 是索引，真值是 arr[1453]"""
    if isinstance(raw, int) and 0 <= raw < len(arr) and isinstance(arr[raw], int) and arr[raw] > 0:
        return arr[raw]
    return None


def extract_ids(html):
    """从海报页提取 exchange_id / lottery_id（都要过一遍 NUXT 索引解引用）

    BUG 记录：原来直接返回 `"exchange_id":1446` 这个索引，导致
    prize-list?exchange_id=1446 永远返回空数组（真 ID 是 arr[1446]=560），
    兑换类奖品一条都没采到。lottery_id 也需要同样的解引用。
    """
    arr = _nuxt_arr(html)
    out = {'lottery_id': None, 'exchange_id': None}
    if not arr:
        return out
    for e in arr:
        if not isinstance(e, dict):
            continue
        for key, dst in (("lottery_id", "lottery_id"), ("exchange_id", "exchange_id")):
            raw = e.get(key)
            if not isinstance(raw, int):
                continue
            v = _deref(arr, raw)
            if v and not out[dst]:
                out[dst] = v
    return out


def candidates_from_current():
    """从 current.json 收集所有海报页 poster id"""
    if not os.path.exists(CUR):
        return []
    try:
        rows = json.load(open(CUR, encoding='utf-8')).get('rows', [])
    except Exception:
        return []
    pids = []
    for r in rows:
        u = r.get('url') or ''
        if '/poster/' in u:
            p = u.split('/poster/')[1].split('?')[0].split('&')[0]
            if p and p not in pids:
                pids.append(p)
    return pids


def known_lids():
    """已知活动里抽奖型的 lottery_id（来自 lottery_map.json）"""
    if not os.path.exists(MAPF):
        return []
    try:
        d = json.load(open(MAPF, encoding='utf-8'))
    except Exception:
        return []
    ids = []
    for k, v in d.items():
        if isinstance(v, int) and v > 0:
            ids.append(v)
        elif isinstance(v, dict) and v.get('lottery_id'):
            ids.append(int(v['lottery_id']))
    return ids


# ---------- 采集 ----------
def batch(lids=None, limit=0, force=False):
    pair = load_pair()
    age = int(time.time()) - pair.get('at', 0) if pair else 99999
    if not pair or age > COOKIE_TTL:
        print('[batch] 抽奖类 cookie %s，试探采集'
              % ('缺失' if not pair else ('已 %d 秒，过期' % age)))
    else:
        print('[batch] cookie 有效（%d 秒前）' % age)

    if lids is None:
        lids = known_lids()
    if limit:
        lids = lids[:limit]
    if not lids:
        print('[batch] 没有可采的 lottery_id')
        return 0, 0

    old = {}
    if os.path.exists(OUT):
        try:
            for e in json.load(open(OUT, encoding='utf-8')).get('items', []):
                old[e['lid']] = e
        except Exception:
            pass

    items, ok, waf, net = [], 0, 0, 0

    # 抽奖类：有 cookie 就试，被 WAF 拦才算失效
    if pair and pair.get('acw_sc__v2'):
        for lid in lids:
            lst, st = fetch_prizes('lot', lid, pair)
            if st in ('WAF', 'empty', 'net'):
                if st == 'WAF':
                    waf += 1
                elif st == 'net':
                    net += 1
                if str(lid) in old:
                    items.append(old[str(lid)])
                continue
            real = [p for p in trim(lst) if p.get('type') in (1, 2)]
            if not real:
                continue
            items.append({'lid': str(lid), 'kind': 'lot',
                          'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'prizes': real})
            ok += 1
    elif pair:
        pass  # cookie 过期，保留旧抽奖数据
        for lid in lids:
            if str(lid) in old:
                items.append(old[str(lid)])

    if not pair:
        print('[batch] 无 cookie，保留旧库存（不覆盖）')
        return 0, 0
    # 覆盖率门限（搬自 4399 的 stock.py：new < old*0.5 就不覆盖）
    # 只判「全 0」不够：39 个里 20 个被拦、19 个成功时，上面会把 20 份旧数据
    # 补回 items 并照常写新 at，等于把旧数据盖上「刚采过」的章。
    if lids and ok and (ok + waf + net) and ok < (ok + waf + net) * 0.5:
        print('[batch] 只成功 %d / %d（过半失败：WAF %d，网络 %d），不覆盖旧数据'
              % (ok, ok + waf + net, waf, net))
        return 0, waf

    if ok == 0 and net and not waf:
        # 全是网络失败：既没采到，也没证据说明 cookie 坏了。结论必须是「不知道」，
        # 不能返回 (0, net) 让上层把 cookie 判成死亡。
        print('[batch] %d 个请求全部网络失败，cookie 状态未知，未覆盖旧数据' % net)
        return 0, 0
    if ok == 0 and waf:
        print('[batch] 全部被 WAF 拦（%d 个），cookie 已失效，未覆盖旧数据' % waf)
        return 0, waf

    items.sort(key=lambda x: int(x['lid']))
    tmp = OUT + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'ok': ok,
                   'waf': waf, 'items': items}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    print('[batch] 成功 %d，WAF %d%s，共 %d 个活动（%d 条奖品）'
          % (ok, waf, ('' if not net else '，网络失败 %d' % net),
             len(items), sum(len(x['prizes']) for x in items)))
    return ok, waf


def show(only_live=True):
    if not os.path.exists(OUT):
        print('[show] 还没数据，先跑 --batch')
        return
    d = json.load(open(OUT, encoding='utf-8'))
    print('采集于 %s | 活动 %d' % (d.get('at'), len(d.get('items', []))))
    total = 0
    for it in d.get('items', []):
        for p in it['prizes']:
            inv = p.get('inventory') or 0
            if only_live and p.get('type') == 1 and inv <= 0:
                continue
            if p.get('type') not in (1, 2):
                continue
            total += 1
            print('  [%s] %-24s 剩 %s/%s  中奖率 %s'
                  % (it['lid'], (p['title'] or '')[:24], p.get('inventory'),
                     p.get('total'), p.get('probability')))
    print('条目 %d' % total)


def status():
    pair = load_pair()
    if pair:
        age = int(time.time()) - pair.get('at', 0)
        print('cookie 对：%s 前写入，已过 %d 秒（阈值 %d）%s'
              % (time.strftime('%H:%M:%S', time.localtime(pair['at']), ),
                 age, COOKIE_TTL, '→ 需要刷新' if age > COOKIE_TTL else '→ 可用'))
    else:
        print('cookie 对：无 → 需要刷新')
    if os.path.exists(OUT):
        d = json.load(open(OUT, encoding='utf-8'))
        print('库存数据：%s 采集，%d 个活动' % (d.get('at'), len(d.get('items', []))))
    else:
        print('库存数据：无')


def main():
    a = sys.argv[1:]
    if not a:
        print(__doc__)
    elif '--status' in a:
        status()
    elif '--refresh-hint' in a:
        refresh_hint()
    elif '--save-pair' in a:
        i = a.index('--save-pair')
        tc = a[i + 1] if len(a) > i + 1 else ''
        v2 = a[i + 2] if len(a) > i + 2 else ''
        save_pair(tc, v2)
    elif '--batch' in a:
        lim = 0
        if '--limit' in a:
            i = a.index('--limit')
            lim = int(a[i + 1]) if len(a) > i + 1 else 0
        batch(limit=lim)
    elif '--all' in a:
        batch()
    elif '--show' in a:
        show(only_live='--all' not in a)
    else:
        print(__doc__)


if __name__ == '__main__':
    main()
