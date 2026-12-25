"""采集 TapTap 活动的中奖名单（别人抽到了什么）"""
import json, os, re, subprocess, sys, time

BASE = os.path.dirname(os.path.abspath(__file__))
LMAP = os.path.join(BASE, "lottery_map.json")      # 活动页 -> lottery_id 缓存
WOUT = os.path.join(BASE, "winners.json")          # 最近中奖流水
WSEEN = os.path.join(BASE, "wseen.json")           # 已推送过的中奖记录
LLAST = os.path.join(BASE, "lottery_last.json")     # lottery_id -> 下次该抓的时间
LFAIL = os.path.join(BASE, "lottery_fails.json")    # lottery_id -> 连续失败次数（指数退避用）
BIG = ["PS5", "PS4", "iPhone", "iPad", "华为Mate", "大疆", "显示器", "机械键盘",
       "AirPods", "现金", "红包", "显卡", "Switch", "MacBook", "笔记本", "手机",
       "平板", "相机", "耳机", "手表", "手环", "打印机", "投影",
       # 与 monitor.py 的 BIG 对齐：原来这边少 4 个词，
       # 流水里 Apple Watch / 金条 / 无人机 / 电视 / 手办 抽中时不标大奖、不高亮。
       "金条", "无人机", "电视", "Apple Watch", "HUAWEI WATCH", "手办"]

UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/122 Mobile Safari/537.36"
XUA = ("V=1&PN=WebActivity&LANG=zh_CN&VN_CODE=1&LOC=CN&PLT=Android"
       "&DS=Android&UID=673c58d7-723c-4003-a4fd-803d11a0d2a1&OS=Android&OSV=14")


def _key(it):
    """中奖记录的唯一键。全量档案与增量采集必须用同一个公式，
    否则同一条记录会在两处各算一次「新」。"""
    return "%s|%s|%s|%s" % (it.get("lid"), it.get("time"),
                            it.get("prize_title") or it.get("prize"),
                            it.get("user_nickname") or it.get("user"))


def load(p, d):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return d


def save(p, v):
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(v, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def curl(url, timeout=15):
    try:
        cmd = ["curl", "-sS", "-m", str(timeout), url,
               "-H", "User-Agent: " + UA,
               "-H", "X-UA: " + XUA,
               "-H", "Referer: https://www.taptap.cn/gifts"]
        try:
            import waf
            ck = waf.cookie_header()
            if ck:
                cmd += ["-b", ck]
        except Exception:
            pass
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5)
        return r.stdout
    except Exception:
        return ""


def resolve_lid(url):
    """从海报页的 Nuxt payload 里解出真实的 lottery_id"""
    html = curl(url.split("?")[0], 20)
    if not html:
        return None
    m = re.search(r'id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None
    try:
        arr = json.loads(m.group(1))
    except Exception:
        return None
    for e in arr:
        if isinstance(e, dict) and "lottery_id" in e:
            raw = e["lottery_id"]
            if isinstance(raw, int) and 0 <= raw < len(arr) and isinstance(arr[raw], int) and arr[raw] > 0:
                return arr[raw]
    return None


def _ann_page(lid, frm, tries=2):
    u = (f"https://www.taptap.cn/webapiv2/activity/lottery/v1/announcement"
         f"?lottery_id={lid}&from={frm}&limit=50&for_carousel=1")
    for i in range(tries):
        body = curl(u, 12)
        if "<textarea" in body or "aliyun_waf" in body:
            time.sleep(0.5 + i * 0.5)  # cookie 失效时快速失败，别原地空耗
            continue
        try:
            d = json.loads(body)
        except Exception:
            return None
        if not d.get("success"):
            return []
        return d.get("data", {}).get("list", [])
    return None

MAX_PAGES = 30
KEEP_DAYS = 7

def announcement(lid, tries=2):
    """翻页抓公告：每页 50 条，翻到空页或 MAX_PAGES 为止。

    原来只取第一页（from=0），而热门活动的公告有 600+ 条，
    等于每个活动只看得到不到 10% 的中奖记录，流水严重失真。
    """
    out, seen = [], set()
    cutoff = time.time() - KEEP_DAYS * 86400
    for frm in range(0, MAX_PAGES * 50, 50):
        page = _ann_page(lid, frm, tries)
        if page is None:
            return None if frm == 0 else out
        if not page:
            break
        fresh = 0
        for x in page:
            k = (x.get("time"), x.get("user_nickname"), x.get("prize_title"))
            if k in seen:
                continue
            seen.add(k)
            out.append(x)
            fresh += 1
        # 这页已经翻到 7 天以前 → 不再往后翻（省请求）
        ts = [x.get("time") or 0 for x in page]
        if ts and min(ts) < cutoff:
            break
        if fresh == 0:   # 服务端忽略 from，一直返同一页
            break
    return out


def collect(rows, budget=45, max_new_resolve=3):
    """rows: current.json 的 rows。返回 (stream, new_big, new_any, tried, got, dead)

    budget: 本轮最多对多少个 lottery_id 发起公告请求。
            实测每个活动(最多 4 页)约 1.5 秒，39 个活动扫一遍约 60 秒，
            所以 budget 直接放到能覆盖全部活动 —— 一小时内轮不到的
            活动等于没在监控（历史上 budget=10 时有活动 36 小时没被碰过）。
    max_new_resolve: 本轮最多解析几个新活动的 lottery_id（每个要抓一次海报页）。
    """
    lmap = load(LMAP, {})
    wseen = load(WSEEN, {})
    llast = load(LLAST, {})
    fails = load(LFAIL, {})
    now = int(time.time())
    stream, new_big, new_any = [], [], []
    got = 0
    dead = []          # 本轮抓不动的 lottery_id

    # 默认直连（不带 cookie 反而最快）。waf.cookie_header() 只在缓存里
    # 有一对同源且新鲜的 cookie 时才返回非空，其余情况一律空 = 直连。

    cand = []
    for r in rows:

        url = (r.get("url") or "").split("?")[0]
        if "/poster/" not in url:
            continue
        lid = lmap.get(url)
        if lid is None and url not in lmap:
            if max_new_resolve <= 0:
                continue            # 留给后面的轮次解析，避免一轮拖太久
            max_new_resolve -= 1
            # 只对新活动解析一次，避免每轮都抓 HTML
            lid = resolve_lid(url)
            lmap[url] = lid
            if lid:
                time.sleep(0.2)
        if not lid:
            continue
        cand.append((llast.get(str(lid), 0), lid, r))

    # 最久没抓的优先，保证所有活动都能轮到
    cand.sort(key=lambda x: x[0])
    tried = 0
    for _, lid, r in cand[:budget]:
        tried += 1
        items = announcement(lid)
        if items is None:
            # 拿到 None = 被拦/请求失败，不是「这个活动没中奖」。
            # 老逻辑这里直接 continue 且不推进 llast —— 这些抓不动的活动
            # 永远排在最前面，每轮把预算吃光，后面的活动永远轮不到
            # （实测 lid 1335 连续 36 小时没被成功采集过）。
            # 退避多少不能在这里定，要等整轮跑完：得先知道是「这一个活动死了」
            # 还是「cookie 全站失效」。全站失效还给 39 个活动各推后 2 小时
            # 就是灾难 —— 刷新完 cookie 还要干等两小时才恢复。
            dead.append(lid)
            continue
        fails.pop(str(lid), None)
        llast[str(lid)] = now
        got += 1
        time.sleep(0.15)
        for it in items:
            key = f"{lid}|{it.get('time')}|{it.get('prize_title')}|{it.get('user_nickname')}"
            txt = (it.get("prize_title") or "")
            big = any(w in txt for w in BIG)
            stream.append({"lid": lid, "act": r["title"], "url": url,
                           "user": it.get("user_nickname") or "",
                           "prize": txt, "time": it.get("time") or 0, "big": big})
            if key in wseen:
                continue
            wseen[key] = now
            new_any.append(stream[-1])
            if big:
                new_big.append(stream[-1])

    # 抓不动的活动：全站都抓不动 = cookie 失效，下一轮继续全量重试（不推后）；
    # 只有零星抓不动才给指数退避，免得它们长期占着队首把预算吃光。
    if dead:
        if got == 0 or len(dead) > len(cand) * 0.5:
            for lid in dead:
                fails[str(lid)] = fails.get(str(lid), 0) + 1
                llast[str(lid)] = 0          # 下一轮照样优先重试
        else:
            for lid in dead:
                fails[str(lid)] = fails.get(str(lid), 0) + 1
                back = min(3600, 300 * (2 ** min(fails[str(lid)], 4)))
                llast[str(lid)] = now + back

    save(LMAP, lmap)
    save(LLAST, llast)
    save(LFAIL, fails)
    # 清理过期键（3 天）
    wseen = {k: v for k, v in wseen.items() if now - v < 3 * 86400}
    save(WSEEN, wseen)

    # 关键：本轮一条都没抓到（WAF 连拒 / 网络挂 / 被 OOM 杀在半路），
    # 绝不能拿空数组覆盖历史，照原样保留上一份。
    prev = load(WOUT, {}) or {}
    if got == 0:
        prev["last_fail"] = now
        prev["tried"] = tried
        save(WOUT, prev)
        # 返回形状必须和正常路径一致（6 元组）——之前这里回了 3 个值，
        # 调用方 `stream, new_big, new_any, tried, got, dead = collect(rows)`
        # 直接 ValueError 被 except 吞成「采集失败」，got==0 的兜底也就白写了。
        return (prev.get("stream") or []), new_big, new_any, tried, 0, dead

    # 正常的轮次也不整盘重写：把历史条目并进来，只按 key 去重。
    # 否则活动过期从 current.json 掉出后，它那些中奖记录会凭空消失。
    keys = set()
    merged = []
    for x in stream + (prev.get("stream") or []):
        k = f"{x.get('lid')}|{x.get('time')}|{x.get('prize')}|{x.get('user')}"
        if k in keys:
            continue
        keys.add(k)
        merged.append(x)
    merged.sort(key=lambda x: -(x.get("time") or 0))
    # 两层上限都会被热门活动吃光：
    #   原先 `merged[:300]` 让《无期迷途》一晚上的 225 条把其余活动全挤掉；
    #   改成每活动 40 条后又换成 `TOTAL=1500` 把总量占满，冷门活动一样饿死
    #   （噜咪公告 51 条只进得来 40 条）。
    # 现在按「活动轮转」装桶：一轮每个活动放 1 条（各自最新的），循环到装满为止，
    # 这样每轮配额都按活动数均分，任何一个活动都不会被热门活动饿死。
    # ⚠ 配额必须覆盖接口实际给量：announcement 单活动最多返 200 条，
    #   41 个活动合计常到 6000+。原先 PER_LID=150/TOTAL=1500 时实测
    #   「接口 909 条 / 入库 408 条 / 丢 501 条」—— 热门活动被砍到 50 条，
    #   用户看到的就是「流水漏了」。现在按真实量留，不再人为截断。
    PER_LID, TOTAL = 1500, 30000
    buckets = {}
    for x in merged:                      # merged 已按时间倒序，桶内自然也是倒序
        buckets.setdefault(x.get("lid"), []).append(x)
    merged = []
    for i in range(PER_LID):              # 第 i 轮，每个活动各取第 i 条
        for lid in buckets:
            if i < len(buckets[lid]):
                merged.append(buckets[lid][i])
                if len(merged) >= TOTAL:
                    break
        if len(merged) >= TOTAL:
            break
    merged.sort(key=lambda x: -(x.get("time") or 0))

    save(WOUT, {"generated": now, "stream": merged,
                "counts": {str(i): sum(1 for s in merged if s["lid"] == i)
                           for i in set(s["lid"] for s in merged)},
                "last_ok": now, "tried": tried, "got": got})
    return merged, new_big, new_any, tried, got, dead


if __name__ == "__main__":
    rows = load(os.path.join(BASE, "current.json"), {}).get("rows", [])
    s, big, allnew, tried, got, _dead = collect(rows)
    print(f"名单 {len(s)} 条，本轮新增 {len(allnew)}，其中大奖 {len(big)}")
    for x in s[:12]:
        print(f"  {time.strftime('%H:%M', time.localtime(x['time']))} {x['user']} → {x['prize']}  [{x['act'][:18]}]")
