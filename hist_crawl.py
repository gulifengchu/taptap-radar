"""全量历史中奖流水爬虫：把每个活动的公告接口翻到底。

背景：winners.py 的 announcement() 有 MAX_PAGES=4（每页 50 条），
于是每个活动只留最近 200 条。实测 1380 有 6036 条、1322 有 10744 条，
按 200 条存等于漏掉 97% —— 用户要的是「所有中奖流水」，所以另起一套。

档案存 winners_all.jsonl，一行一条，字段与 winners.json 的 stream 一致：
    {lid, act, url, user, prize, time, big}
这样看板合并两处数据时不用做任何特判。

用法：
    python3 hist_crawl.py             # 全部候选活动
    python3 hist_crawl.py --lid=1380  # 单个活动
    python3 hist_crawl.py --reset     # 清空档案重来（改字段格式后必须做）
"""
import json
import os
import sys
import subprocess
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import winners as W

ARCH = os.path.join(BASE, "winners_all.jsonl")
HSTATE = os.path.join(BASE, "hist_state.json")
PAGE = 50
MAX_FROM = 60000          # 保护上限。曾设 20000，但 1392 真实深度 37050，
                          # 被截在 12-14 14:15，丢了 12-12~12-14 约 1.7 万条。
SLEEP = 0.45              # 翻页间隔。原 0.12s 太密，40 个活动连续跑必被限频
                          # （实测日志里连续出现"WAF 拦截，已尝试刷新凭证"却一直卡住）


def log(m):
    print("[%s] %s" % (time.strftime("%m-%d %H:%M:%S"), m), flush=True)


def norm(raw, lid, act, url):
    """把接口原始条目转成看板用的标准字段。

    接口给的是 user_nickname / prize_title / time，看板的 stream 用的是
    user / prize / time。少这一步，档案里的条目就缺 lid/act，看板既没法
    按活动分组，去重键也会和增量数据对不上（第一版就是栽在这里，
    37333 条里 37333 条缺 lid）。
    """
    t = raw.get("time")
    try:
        t = int(t)
    except (TypeError, ValueError):
        return None
    user = (raw.get("user_nickname") or raw.get("user") or "").strip()
    prize = (raw.get("prize_title") or raw.get("prize") or "").strip()
    if not user and not prize:
        return None
    big = any(w in prize for w in W.BIG)
    return {"lid": lid, "act": act, "url": url, "user": user,
            "prize": prize, "time": t, "big": big}


def load_arch():
    """读档案，同时返回键集合与逐活动条数。"""
    if not os.path.exists(ARCH):
        return set(), {}
    keys, per = set(), {}
    with open(ARCH, encoding="utf-8") as f:
        for ln in f:
            try:
                x = json.loads(ln)
            except Exception:
                continue
            keys.add(W._key(x))
            per[str(x.get("lid"))] = per.get(str(x.get("lid")), 0) + 1
    return keys, per


def append(rows):
    with open(ARCH, "a", encoding="utf-8") as f:
        for x in rows:
            f.write(json.dumps(x, ensure_ascii=False) + "\n")


def crawl_one(lid, act, url, have_keys, per_lid, want_all):
    """翻到底。want_all=False 时只补到已有条数之后（用于增量补档）。"""
    added = 0
    frm = 0
    got = 0
    waf_hits = 0
    while frm < MAX_FROM:
        page = W._ann_page(lid, frm)
        # _ann_page 返回 None = WAF 拦截或网络失败，返回 [] 才是真翻到底。
        # 原先写成 `if not page: break`，把 WAF 也当成到底，
        # 于是 1392 抓到 11950 条就"翻到底"（真实深度 37050），
        # 12-12 ~ 12-14 那 1.7 万条被静默丢掉。必须区分这两种空。
        if page is None:
            waf_hits += 1
            # 全量翻页要几十分钟，而 acw cookie 的 TTL 只有 ~15 分钟，
            # 指望定时任务刷新必然中途失效（实测 13:41 那次 from=0 就连续被拦）。
            # 所以这里主动刷一次凭证再重试，别把 WAF 当成"翻到底"。
            if waf_hits == 1 or waf_hits == 3:
                try:
                    r = subprocess.run([sys.executable, os.path.join(BASE, "cookie_refresh.py")],
                                       capture_output=True, text=True, timeout=90)
                    log("  ~ WAF 拦截，已尝试刷新凭证 (rc=%d)" % r.returncode)
                except Exception as e:
                    log("  ~ 刷新凭证失败: %s" % e)
            if waf_hits >= 6:
                log("  !! lid %s from=%s 连续 %d 次被 WAF 拦，放弃剩余部分"
                    % (lid, frm, waf_hits))
                break
            time.sleep(5 + waf_hits * 5)  # 退避拉长，别把限频当成 cookie 失效
            continue
        waf_hits = 0
        if not page:
            break
        got += len(page)
        fresh = []
        for raw in page:
            x = norm(raw, lid, act, url)
            if not x:
                continue
            k = W._key(x)
            if k in have_keys:
                continue
            have_keys.add(k)
            fresh.append(x)
        if fresh:
            append(fresh)
            added += len(fresh)
        frm += PAGE
        if len(page) < PAGE:
            break
        time.sleep(SLEEP)
    return added, got


def main():
    only, max_lid, reset = None, 999, False
    for a in sys.argv[1:]:
        if a.startswith("--lid="):
            only = int(a.split("=", 1)[1])
        elif a.startswith("--max-lid="):
            max_lid = int(a.split("=", 1)[1])
        elif a == "--reset":
            reset = True
    if reset and os.path.exists(ARCH):
        os.rename(ARCH, ARCH + ".bak")
        log("档案已备份为 winners_all.jsonl.bak")

    rows = json.load(open(os.path.join(BASE, "current.json"), encoding="utf-8"))["rows"]
    lmap = W.load(W.LMAP, {})
    titles = W.load(os.path.join(BASE, "lid_titles.json"), {})
    cand, meta = [], {}
    for r in rows:
        u = (r.get("url") or "").split("?")[0]
        if "/poster/" not in u:
            continue
        lid = lmap.get(u)
        if lid and lid not in meta:
            meta[lid] = (titles.get(str(lid)) or r.get("title") or "", u)
            cand.append(lid)
    if only:
        cand = [only]
        if only not in meta:
            meta[only] = (titles.get(str(only)) or "", "")
    cand = cand[:max_lid]

    have_keys, per_lid = load_arch()
    log("候选 %d 个活动，档案已有 %d 条（%d 个活动）"
        % (len(cand), len(have_keys), len(per_lid)))
    st = W.load(HSTATE, {})
    t0 = time.time()
    for n, lid in enumerate(cand, 1):
        t1 = time.time()
        act, url = meta.get(lid, ("", ""))
        added, got = crawl_one(lid, act, url, have_keys, per_lid, True)
        dt = time.time() - t1
        log("[%d/%d] lid %-5s 可达 %-6d 新增 %-6d 翻到底 %.1fs"
            % (n, len(cand), lid, got, added, dt))
        st[str(lid)] = {"at": int(time.time()), "got": got, "added": added}
        W.save(HSTATE, st)
        time.sleep(1.5)   # 活动之间留间隔，避免连续 40 个活动触发限频
    rest = sum(1 for _ in open(ARCH, encoding="utf-8"))
    log("完成：耗时 %.0fs，档案共 %d 条" % (time.time() - t0, rest))


if __name__ == "__main__":
    main()
