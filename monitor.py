#!/usr/bin/env python3
# TapTap 活动抽奖监控
# 数据源: www.taptap.cn/webapiv2/benefits_center/v1/all_activity_cards
#   type=1 热门活动   type=2 签到   type=3 社区抽奖   type=4 图集
#   type=5 礼包码     type=6 游戏礼包
#
# 用法:
#   python3 monitor.py                 # 检查一次，有新活动则输出+通知
#   python3 monitor.py --loop          # 常驻轮询（默认 120 秒）
#   python3 monitor.py --status        # 查看常驻进程状态
#   python3 monitor.py --stop          # 停止常驻进程
#   python3 monitor.py --supervise     # 保活：进程挂了就重启（给定时任务用）
import argparse, fcntl, json, os, re, subprocess, sys, time, signal

BASE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(BASE, "seen.json")
CONF = os.path.join(BASE, "config.json")
LOCK = os.path.join(BASE, "monitor.lock")
PIDF = os.path.join(BASE, "loop.pid")
LOG = os.path.join(BASE, "loop.log")
LAST = os.path.join(BASE, "last_check.json")


class STAT:
    """最近一轮各类抓取结果，供 loop 写日志用。"""
    last = {}

UA = ("Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Mobile Safari/537.36")
XUA = ("V=1&PN=WebApp&LANG=zh_CN&VN_CODE=102&LOC=CN&PLT=Android"
       "&DS=Android&UID=673c58d7-723c-4003-a4fd-803d11a0d2a1&OS=Android&OSV=14")
TYPES = {1: "热门活动", 2: "签到", 3: "社区抽奖", 4: "图集", 5: "礼包码", 6: "游戏礼包"}
BIG = ["PS5", "PS4", "iPhone", "iPad", "华为Mate", "大疆", "显示器", "机械键盘",
       "AirPods", "现金", "红包", "显卡", "Switch", "MacBook", "笔记本", "手机",
       # 补漏：这几类一直是实打实的大奖，却漏在词表外，
       # 导致「下载《第五人格》赢华为平板」「抽5g金条」这类活动被漏标。
       "平板", "手表", "耳机", "金条", "相机", "无人机", "投影", "电视",
       "Apple Watch", "HUAWEI WATCH", "手办"]

def bigOf(t, text):
    """判断是否大奖。礼包码类没有奖品，标题里的「手机」「红包」往往是使用说明
    （如「务必记住一个手机只能使用一次」），不该算大奖。"""
    if TYPES.get(t) == "礼包码":
        return False
    return any(w in text for w in BIG)


DEFAULT_CONF = {
    "types": [1, 3, 5],
    "keywords": ["抽", "奖", "福利", "礼包", "京东卡", "PS5", "iPad", "周边",
                 "手机", "耳机", "显示器", "键盘", "现金", "红包", "锦鲤", "免费"],
    "exclude": ["签到"],
    "notify": True,
}

def load(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return dict(default)

def save(p, v):
    try:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(v, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        pass

def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    # 日志超过 300KB 轮转
    try:
        if os.path.getsize(LOG) > 300 * 1024:
            os.replace(LOG, LOG + ".1")
    except Exception:
        pass
    return line

def acquire(blocking=False):
    f = open(LOCK, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        return f
    except OSError:
        f.close()
        return None

LOOKBACK_DAYS = 30   # 只抓近 30 天上线的活动
OVERSCAN = 6         # 再多看几页，兜住"上线很久但还没结束"的活动


def _page_ok(url):
    """抓一页并返回 list；失败返回 None。"""
    out = subprocess.run(
        ["curl", "-sS", "-m", "20", url,
         "-H", f"User-Agent: {UA}", "-H", f"X-UA: {XUA}",
         "-H", "Referer: https://www.taptap.cn/gifts"],
        capture_output=True, text=True, timeout=30).stdout
    try:
        d = json.loads(out)
    except Exception:
        return None
    if not d.get("success"):
        return None
    return (d.get("data") or {}).get("list") or []


def _fetch_page(url):
    return _page_ok(url)


def fetch(t, conf_ok=True):
    """limit 上限是 10，单页只给 10 条，必须翻页。

    实测（2026-12-11，type=1/3/5）：
      * 每类翻到 from=510 才是空页，type3 有 510 条、type5 有 370 条；
      * 列表按 start_time 递减，每翻 100 条约倒退 2~4 天；
      * 串行翻 56 页要 25 秒以上，压不进 60 秒周期 → 改并发；
      * 全量重抓一轮 68 秒，超过 60 秒周期 → 按时间窗裁剪：
        只抓近 LOOKBACK_DAYS 天的活动，再多看 OVERSCAN 页兜底
        （给"上线很久但还没结束"的活动留入口）。
    """
    base = ("https://www.taptap.cn/webapiv2/benefits_center/v1/"
            f"all_activity_cards?type={t}&limit=10&from=")
    first = _page_ok(base + "0")
    if not first:
        return {"list": []}

    now = int(time.time())
    cutoff = now - LOOKBACK_DAYS * 86400
    max_pages = 56                       # 硬上限 from=0..550
    results = {0: first}

    # 拿首页判断数据密度：一页 10 条 = 正常，type5 有时一页只有 5~9 条
    per_page = max(1, len(first))
    pages_needed = int(LOOKBACK_DAYS * 1.6 * 100 / 10 / per_page * 10 / 10)
    pages_needed = min(max_pages, max(8, pages_needed + OVERSCAN))

    todo = [(p, base + str(p * 10)) for p in range(1, pages_needed)]

    def worker(chunk):
        got = {}
        for p, u in chunk:
            page = _page_ok(u)
            if page is None:            # 请求失败，不当成空页
                continue
            got[p] = page
        return got

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=6) as ex:
        for got in ex.map(worker, [todo[i:i + 6] for i in range(0, len(todo), 6)]):
            results.update(got)
            if any(v == [] for v in got.values()):
                break                   # 真拿到空页才收手

    rows, seen_ids = [], set()
    for p in sorted(results):
        page = results[p] or []
        if not page:
            break
        for x in page:
            k = x.get("id")
            if k in seen_ids:
                continue
            seen_ids.add(k)
            rows.append(x)
    return {"list": rows}

def fmt_ts(ts):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"

WIN_DUE = 420          # 两轮中奖采集的最小间隔（秒）。一次全扫 37 个活动要 50 秒
                       # 上百个请求，每秒都拉等于自己把自己送进 WAF 名单。

def win_worker_alive():
    """中奖采集进程是否还在跑，或距离上轮太近（避免每轮叠加）。"""
    try:
        pid = int(open(os.path.join(BASE, "win.pid")).read().strip())
        if pid > 0 and alive(pid, "win_worker.py"):
            return True
    except Exception:
        pass
    try:
        gen = int(load(os.path.join(BASE, "winners.json"), {}).get("generated") or 0)
        if time.time() - gen < WIN_DUE:
            return True
        # 刚起就被冻结/杀掉的话 generated 不更新，靠日志里的完成时间兜底
        return False
    except Exception:
        return False


def prize_worker_alive():
    """库存采集进程是否还在跑。"""
    try:
        pid = int(open(os.path.join(BASE, "prize.pid")).read().strip())
        return pid > 0 and alive(pid, "prize_worker.py")
    except Exception:
        return False


def prize_cookie_ok(max_age=900):
    """沙箱侧 cookie 对是否还在有效期（实测可用约 12~15 分钟）。"""
    try:
        d = json.load(open(os.path.join(BASE, "waf_pair.json"), encoding="utf-8"))
        return d.get("acw_sc__v2") and (int(time.time()) - d.get("at", 0)) < max_age
    except Exception:
        return False


EVENTS_URL = "https://www.taptap.cn/events"


def poster_id(u):
    m = re.search(r"/poster/([A-Za-z0-9]+)", u or "")
    return m.group(1) if m else ""


def fetch_events(max_pages=20):
    """活动中心 /events 列表：海报活动（含福利中心接口不收录的那类）

    返回 [{'url': 'https://www.taptap.cn/poster/xxx', 'title': '...'}, ...]
    """
    out, seen = [], set()
    for p in range(1, max_pages + 1):
        url = EVENTS_URL if p == 1 else EVENTS_URL + "?page=%d" % p
        try:
            r = subprocess.run(["curl", "-sS", "-m", "20", url,
                                "-H", "User-Agent: " + UA,
                                "-H", "X-UA: " + XUA],
                               capture_output=True, text=True, timeout=25)
        except Exception:
            break
        html = r.stdout or ""
        if not html:
            break
        found = re.findall(
            r'events__event-card"\s+href="(https://www\.taptap\.cn/poster/[A-Za-z0-9]+)[^"]*"\s+title="([^"]*)"',
            html)
        if not found:
            break
        for u, t in found:
            if u in seen:
                continue
            seen.add(u)
            out.append({"url": u, "title": t})
        if len(found) < 3:
            break
        time.sleep(0.3)
    return out


def check(verbose=True, notify=True):
    """检查一轮，返回新增列表。"""
    conf = {**DEFAULT_CONF, **load(CONF, DEFAULT_CONF)}
    seen = load(STATE, {})
    now = int(time.time())
    new_items, expired, current = [], [], []

    # 上一轮结果，用于「本轮某类抓残了/抓挂了就沿用上一轮」。
    # 教训：整盘覆盖会把好数据冲成 287 条（恰好只剩礼包码一类），
    # 和 winners.py 的空数组覆盖是同一个坑。
    prev, type_stat, stale_types = {}, {}, []
    try:
        pj = load(os.path.join(BASE, "current.json"), {}) or {}
        for r in (pj.get("rows") or []):
            if r.get("src") == "events":   # events 行每轮都会重新抓，别靠上一轮兜底
                continue
            prev.setdefault(r.get("t"), []).append(r)
    except Exception:
        pass

    for t in conf["types"]:
        label = TYPES.get(t, str(t))
        prev_n = len(prev.get(label) or [])
        try:
            data = fetch(t)
            got = data.get("list") or []
        except Exception as e:
            if verbose:
                print(f"[warn] type {t} 拉取失败: {e}", file=sys.stderr)
            got = None
        # 抓挂，或条数腰斩（并发翻页被限流时只回来前几页）→ 沿用上一轮该类
        if got is None or (prev_n >= 20 and len(got) < prev_n * 0.5):
            keep = [r for r in (prev.get(label) or [])
                    if not (r.get("end") and r["end"] < now)]
            type_stat[label] = "%d→沿用%d" % (0 if got is None else len(got), len(keep))
            if keep:
                stale_types.append(label)
                current.extend(keep)
                continue
            if got is None:
                continue
            # 上一轮也没这类数据，就用手上的残页继续往下走
        type_stat[label] = len(got)
        for it in got:
            raw = it.get("id")
            if not raw:
                continue
            aid = f"{t}-{raw}"
            title = (it.get("title") or "").strip()
            end = it.get("end_time") or 0
            if end and end < now:
                expired.append(aid)
                continue
            if not title:
                continue
            text = title + " " + ((it.get("app") or {}).get("title") or "")
            if any(w in text for w in conf["exclude"]):
                continue
            if not any(w in text for w in conf["keywords"]):
                continue
            current.append({
                "t": TYPES.get(t, str(t)), "title": title,
                "app": (it.get("app") or {}).get("title") or "",
                "end": end, "start": it.get("start_time") or 0,
                "url": it.get("web_url") or "",
                "uri": it.get("uri") or "",
                "big": bigOf(t, text),
            })
            if aid in seen:
                continue
            new_items.append({
                "key": aid, "type": TYPES.get(t, str(t)), "title": title,
                "app": (it.get("app") or {}).get("title") or "",
                "end": end, "url": it.get("web_url") or "",
                "big": bigOf(t, text),
            })
            seen[aid] = {"title": title, "first_seen": now, "end": end}

    for k in expired:
        seen.pop(k, None)
    seen = {k: v for k, v in seen.items() if now - v.get("first_seen", now) < 60 * 86400}
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(seen, f, ensure_ascii=False, indent=1)
    with open(LAST, "w", encoding="utf-8") as f:
        json.dump({"last_check": now, "total": len(seen)}, f)
    # 手工活动清单：分享链接里拿到、但还没进 all_activity_cards 的活动。
    # 不并进来的话，每轮重建 current.json 都会把它冲掉。
    try:
        man = load(os.path.join(BASE, "manual_activities.json"), {}) or {}
    except Exception:
        man = {}
    have_url = {(r.get("url") or "") for r in current}
    have_pid = {poster_id(r.get("url") or "") for r in current}
    for m in (man.get("items") or []):
        u = m.get("url") or ""
        if not u or u in have_url or (poster_id(u) and poster_id(u) in have_pid):
            continue
        if m.get("end") and m["end"] < now:
            continue
        current.append(m)
        have_url.add(u)
        if poster_id(u): have_pid.add(poster_id(u))

    # 活动中心 /events：福利中心接口不收录的海报活动（分享链接那类）
    # 注意：/events 里混着「年度游戏大赏」「游点好玩」这类非抽奖活动，
    # 必须和主列表一样过关键词 + 排除词，否则看板会被无关活动刷屏。
    try:
        evs = fetch_events()
        kws = list(conf.get("keywords") or [])
        for w in ("赢", "iPhone", "PS4", "Switch", "抽奖", "开奖"):
            if w not in kws:
                kws.append(w)
        exs = conf.get("exclude") or []
        kept = 0
        for e in evs:
            title = e.get("title") or ""
            if any(w in title for w in exs):
                continue
            if not any(w in title for w in kws):
                continue
            u = e.get("url") or ""
            if not u or u in have_url or (poster_id(u) and poster_id(u) in have_pid):
                continue
            mt = re.search(r"《([^》]+)》", title)
            current.append({
                "t": "热门活动",
                "title": title,
                "app": mt.group(1) if mt else "",
                "start": now,
                "end": 0,
                "url": u,
                "uri": "",
                "big": bigOf(1, title),
                "src": "events",
            })
            have_url.add(u)
            if poster_id(u): have_pid.add(poster_id(u))
            kept += 1
        if verbose:
            print("[events] 活动中心候选 %d 个，关键词命中新增 %d 个" % (len(evs), kept), file=sys.stderr)
    except Exception as e:
        if verbose:
            print("[warn] events 发现失败: %s" % e, file=sys.stderr)

    with open(os.path.join(BASE, "current.json"), "w", encoding="utf-8") as f:
        json.dump({"rows": current, "generated": now, "seen": len(seen)},
                  f, ensure_ascii=False, indent=1)
    if verbose and type_stat:
        print("[stat] " + " ".join(f"{k}={v}" for k, v in type_stat.items()),
              file=sys.stderr)
        if stale_types:
            print(f"[stat] 本轮沿用上一轮: {', '.join(stale_types)}", file=sys.stderr)
    STAT.last = {"by_type": type_stat, "stale": stale_types, "rows": len(current)}
    # 中奖名单交给独立进程跑：它要发几十个好请求，塞在主循环里会
    # 把 60 秒的轮询周期撑破。主循环只负责活动发现，写完 current.json 就收工。
    win_new_big = []
    try:
        if win_worker_alive():
            pass                          # 上一轮还没跑完，不叠加
        elif os.environ.get("GITHUB_ACTIONS") == "true":
            pass                          # GitHub Actions 里由 workflow 显式同步跑，不在后台拉起
        else:
            subprocess.Popen(
                [sys.executable, os.path.join(BASE, "win_worker.py")],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, cwd=BASE)
    except Exception as e:
        if verbose:
            print(f"[warn] 中奖采集进程启动失败: {e}", file=sys.stderr)

    # 库存采集：cookie 有效就跑完整一轮（每 5 分钟一次，库存变化很慢）；
    # cookie 看起来过期时不再「什么都不做」，而是降级成单点探活 ——
    # 否则 prize_last.json 会冻在最后一次成功那轮，长期谎报 cookie_dead=False。
    try:
        pst = os.path.join(BASE, "prize_last.json")
        lastd = load(pst, {})
        last_prize = lastd.get("last_full_at") or lastd.get("at", 0)
        last_probe = lastd.get("last_probe_at", 0)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pass                          # CI 里由 workflow 单独跑 prize_worker
        elif not prize_worker_alive():
            if (now - last_prize > 300) and prize_cookie_ok():
                subprocess.Popen(
                    [sys.executable, os.path.join(BASE, "prize_worker.py")],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True, cwd=BASE)
            elif (now - last_probe > 600) or not prize_cookie_ok():
                subprocess.Popen(
                    [sys.executable, os.path.join(BASE, "prize_worker.py"), "--probe"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True, cwd=BASE)
    except Exception as e:
        if verbose:
            print(f"[warn] 库存采集进程启动失败: {e}", file=sys.stderr)

    # cookie 过期时库存是「静默停摆」：prize_worker 根本没被拉起，
    # 页面上继续显示上一次的数字，没人会察觉。每隔很久提醒一次即可。
    try:
        lastd = load(os.path.join(BASE, "prize_last.json"), {})
        stale_h = (now - (lastd.get("last_full_at") or lastd.get("at", 0))) / 3600
        # 只在「探活确认 cookie 已死」时告警，别把「刚过期还没验」也报出来
        if stale_h > 1.0 and lastd.get("cookie_dead") and notify and conf.get("notify"):
            marker = os.path.join(BASE, "cookie_alert_at")
            last_alert = load(marker, {}).get("at", 0)
            if now - last_alert > 6 * 3600:
                save(marker, {"at": now})
                subprocess.run(["android-notification", "send",
                                "--title", "⚠️ TapTap 库存已停采",
                                "--body", f"WAF cookie 过期，库存已 {stale_h:.0f} 小时没更新，抽奖奖池数字是旧的"],
                               capture_output=True, timeout=20)
    except Exception:
        pass
    try:
        subprocess.run([sys.executable, os.path.join(BASE, "board.py")],
                       capture_output=True, timeout=20)
    except Exception:
        pass

    if new_items and notify and conf.get("notify"):
        big = [i for i in new_items if i["big"]]
        title_txt = ("🏆 TapTap 大奖活动 " + str(len(big)) if big
                     else f"TapTap 新活动 {len(new_items)} 个")
        body = " / ".join((i["title"] or "")[:22] for i in (big or new_items)[:2])
        try:
            subprocess.run(["android-notification", "send",
                            "--title", title_txt, "--body", body],
                           capture_output=True, timeout=20)
        except Exception:
            pass

    # 大奖补货/快抽完 → 推一次（4399 有、TapTap 以前没有的能力）
    # 只在「库存从 >3 掉到 <=3」时推，避免每轮都吵；已经推过的记在 low_stock.json
    if notify and conf.get("notify"):
        try:
            LOWF = os.path.join(BASE, "low_stock.json")
            first_run = not os.path.exists(LOWF)
            low = load(LOWF, {})
            pr = load(os.path.join(BASE, "prizes.json"), {})
            titles = load(os.path.join(BASE, "lid_titles.json"), {})
            for grp in (pr.get("items") or []):
                ttl = (grp.get("title") or "").strip() \
                    or (titles.get(str(grp.get("lid"))) or "").strip()
                if not ttl:
                    continue
                for it in (grp.get("prizes") or []):
                    inv = it.get("inventory")
                    if inv is None or inv < 1 or inv > 3:
                        continue        # 0 是已抽完，推「只剩 0 件」只会误导
                    if not any(w in (it.get("title") or "") for w in BIG):
                        continue
                    pid = it.get("id")
                    key = "%s|%s" % (grp.get("lid"), pid)
                    if key in low:
                        continue
                    low[key] = now
                    if first_run:
                        continue        # 第一次运行只建基线，不刷屏
                    try:
                        subprocess.run(["android-notification", "send",
                                        "--title", "🔥 %s 只剩 %d 件" % ((it.get("title") or "")[:14], inv),
                                        "--body", "「%s」快去抽" % ttl[:24]],
                                       capture_output=True, timeout=20)
                    except Exception:
                        pass
            if low:
                save(LOWF, low)
        except Exception:
            pass

    # 有人抽中大奖 → 单独提醒（带具体奖品和活动）
    if win_new_big and notify and conf.get("notify"):
        w = win_new_big[0]
        try:
            subprocess.run(["android-notification", "send",
                            "--title", "🏆 有人抽中 " + w["prize"][:14],
                            "--body", f"{w['user']} 在「{w['act'][:16]}」抽到了 {w['prize']}"],
                           capture_output=True, timeout=20)
        except Exception:
            pass

    if verbose and new_items:
        print(f"🎁 发现 {len(new_items)} 个新抽奖/福利活动")
        for it in sorted(new_items, key=lambda x: -(x["end"] or 0)):
            tag = f"({it['app']})" if it["app"] else ""
            print(f"· [{it['type']}] {it['title']}{tag}")
            print(f"  截止 {fmt_ts(it['end'])}  {it['url']}")
    return new_items

def alive(pid, marker="monitor.py"):
    """进程活着，且 cmdline 里确实有 marker。

    原来 marker 写死成 monitor.py，导致 win_worker / prize_worker
    永远被判成"已挂"→ 每轮重复拉起（日志里「另一个正在跑，跳过」）。
    """
    try:
        os.kill(pid, 0)
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return marker.encode() in f.read()
    except Exception:
        return False

def read_pid():
    try:
        return int(open(PIDF).read().strip())
    except Exception:
        return None

def start_loop(interval):
    os.chdir(BASE)
    subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "--loop",
         "--interval", str(interval)],
        stdout=open(LOG, "a"), stderr=subprocess.STDOUT,
        start_new_session=True, close_fds=True)
    time.sleep(2)
    return read_pid()

def status_line():
    pid = read_pid()
    st = load(LAST, {"last_check": 0, "total": 0})
    last = time.strftime("%H:%M:%S", time.localtime(st["last_check"])) if st["last_check"] else "无"
    return (f"loop {'运行中' if pid and alive(pid) else '未运行'} pid={pid} "
            f"最近检查={last} 已监控={st['total']} 条")

def _serve_up(port=8765, timeout=1.2):
    """看板 HTTP 服务是否真的能响应（不能只信 pid 文件）。"""
    try:
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/board.html", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def _serve_pids():
    """扫 /proc 找出本项目 serve.py 的所有进程。

    不能只信 serve.pid：pid 文件可能过期（重启后没更新），僵尸进程也需要能
    被找到并清掉。原来 ensure_serve 调 alive(spid) 用的是默认 marker
    'monitor.py'，对 serve.py 永远返回 False -> 僵尸清不掉 -> 新进程
    bind 报 Errno 98 直接退出 -> 日志还写「已拉起」，看板其实一直空着。
    这就是「老是断开」的一个稳定来源。
    """
    target = os.path.join(BASE, "serve.py")
    out = []
    try:
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                with open("/proc/%s/cmdline" % d, "rb") as f:
                    cl = f.read().decode("utf-8", "ignore")
            except Exception:
                continue
            if "serve.py" in cl and target in cl:
                out.append(int(d))
    except Exception:
        pass
    return out


def ensure_serve():
    """确认看板 HTTP 服务活着；挂了就地拉起，不等 10 分钟一次的 supervise。
    返回 True 表示本轮做了修复动作。"""
    if _serve_up():
        return False
    # 僵尸：进程还在但端口不应答 → 先清掉，否则新进程 bind 不上
    killed = []
    for spid in _serve_pids():
        try:
            os.kill(spid, signal.SIGTERM)
            killed.append(spid)
        except Exception:
            pass
    if killed:
        log(f"看板服务僵死 pid={killed}，已终止后重起")
        try:
            # 回收子进程，避免僵尸占着 /proc 让下一轮又误判
            os.waitpid(-1, os.WNOHANG)
        except Exception:
            pass
        time.sleep(1.2)
        if _serve_up():
            # 搬自 4399 ensure_httpd：杀掉旧的以后端口可能已经空出来，
            # 这种情况不需要再拉新进程
            log("看板服务杀掉旧进程后已恢复")
            return True
    try:
        subprocess.Popen([sys.executable, os.path.join(BASE, "serve.py")],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except Exception as e:
        log(f"拉起看板服务失败: {e}")
        return False
    # 必须验证真的起来了，否则「已拉起」是谎报
    for _ in range(10):
        time.sleep(0.5)
        if _serve_up():
            log("看板服务不在，已拉起并验证通过")
            return True
    log("看板服务拉起后 8765 仍无响应")
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--interval", type=int, default=60)
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--stop", action="store_true")
    ap.add_argument("--supervise", action="store_true")
    a = ap.parse_args()

    if a.status:
        print(status_line())
        return 0

    if a.stop:
        pid = read_pid()
        if pid and alive(pid):
            os.kill(pid, signal.SIGTERM)
            print(f"已停止 pid={pid}")
        else:
            print("没有在运行")
        try:
            os.remove(PIDF)
        except Exception:
            pass
        return 0

    if a.supervise:
        # 顺带保证看板 HTTP 服务也在跑（一键打开靠它）
        try:
            sp = os.path.join(BASE, "serve.pid")
            spid = int(open(sp).read().strip())
            if not _serve_up():
                subprocess.Popen([sys.executable, os.path.join(BASE, "serve.py")],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                print("[supervise] 看板服务不在，已拉起")
        except Exception:
            subprocess.Popen([sys.executable, os.path.join(BASE, "serve.py")],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        pid = read_pid()
        if not (pid and alive(pid)):
            pid = start_loop(60)
            log(f"supervise: 进程不在，已重启 pid={pid}")
            print(f"[supervise] 常驻进程掉线，已重启 pid={pid}")
        else:
            print(f"[supervise] {status_line()}")
        items = check(verbose=False, notify=True)
        if items:
            print(f"🆕 期间新增 {len(items)} 个")
            for it in sorted(items, key=lambda x: -(x["end"] or 0)):
                print(f"· [{it['type']}] {it['title']}（截止 {fmt_ts(it['end'])}）")
                print(f"  {it['url']}")
        return 0

    if a.loop:
        lock = acquire(blocking=False)
        if lock is None:
            print("已有常驻进程在运行")
            return 1
        pid = os.getpid()
        with open(PIDF, "w") as f:
            f.write(str(pid))
        log(f"loop 启动 pid={pid} interval={a.interval}s")
        last_beat = 0
        while True:
            try:
                ensure_serve()
            except Exception as e:
                log(f"serve 守护异常: {e}")
            try:
                items = check(verbose=False, notify=True)
                st = STAT.last or {}
                if st.get("stale"):
                    log(f"[降级] 沿用上一轮 {', '.join(st['stale'])} | "
                        + " ".join(f"{k}={v}" for k, v in (st.get("by_type") or {}).items())
                        + f" | 合计 {st.get('rows')}")
                if items:
                    log(f"新增 {len(items)}: " + " / ".join(i["title"] for i in items[:3]))
            except Exception as e:
                log(f"检查异常: {e}")
            if time.time() - last_beat > 1800:
                log("心跳 " + status_line())
                last_beat = time.time()
            time.sleep(max(30, a.interval))

    # 单次模式
    lock = acquire(blocking=False)
    if lock is None:
        print("另一轮检查正在进行，跳过")
        return 0
    items = check(verbose=True)
    if not items:
        st = load(LAST, {"total": 0})
        print(f"[{time.strftime('%m-%d %H:%M')}] 无新抽奖活动（已监控 {st['total']} 条）")
    return 0

if __name__ == "__main__":
    sys.exit(main())
