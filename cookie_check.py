#!/usr/bin/env python3
"""库存 cookie 检查 + 自愈。

背景：定时任务原来是读 prize_last.json 的 cookie_dead 字段做判断，
但那个文件是「上一次成功/失败那一刻」的快照 —— 隔了一小时之后它照样
写着 cookie_dead=false，属于状态自欺（实测过两次：记录 63 分钟前的
cookie_dead=false，重采时 42 个活动里 29 个被 WAF 拦）。

所以这里改成「先探活再决定」：
  1. 直接打一个请求验 cookie 还活不活（prize_worker.probe 的同一路径）
  2. 失效 → 自己刷 cookie（cookie_refresh.py），刷完再审
  3. 恢复 → 跑一轮 prize_worker.py + board.py
输出一行结论；失败时退出码非 0。
"""
import json
import os
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
LAST = os.path.join(BASE, "prize_last.json")
PY = sys.executable


def _run(name, timeout=240):
    try:
        r = subprocess.run([PY, os.path.join(BASE, name)],
                           capture_output=True, text=True, timeout=timeout, cwd=BASE)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return 1, str(e)


def _probe():
    """打一个 prize-list 请求，返回 (ok, 描述)。"""
    sys.path.insert(0, BASE)
    try:
        import prize
        pair = prize.load_pair()
        if not pair:
            return False, "no_pair"
        lst, st = prize.fetch_prizes("lot", "1384", pair)
        return st == "ok", st
    except Exception as e:
        return False, "err:%s" % e


def _recrawl():
    """跑一轮完整采集 + 重建看板，返回 (rc, 两行日志摘要)。"""
    rc, out = _run("prize_worker.py", timeout=300)
    tail = " | ".join((out.strip().splitlines() or [""])[-2:])
    _run("board.py", timeout=300)
    return rc, tail


def _last_state():
    try:
        d = json.load(open(LAST, encoding="utf-8"))
        return d.get("ok"), d.get("waf"), d.get("cookie_dead")
    except Exception:
        return None, None, None


def _refresh_cookie():
    """刷一次凭证，返回 True 表示刷新命令成功且随后探活通过。"""
    rc, out = _run("cookie_refresh.py", timeout=180)
    if rc != 0:
        return False
    ok2, _ = _probe()
    return ok2


def main():
    age = 0
    try:
        d = json.load(open(LAST, encoding="utf-8"))
        last = d.get("last_full_at") or d.get("at") or 0
        age = (time.time() - last) / 60
    except Exception:
        pass

    ok, st = _probe()
    if ok and age <= 20:
        print("库存采集正常（记录 %.0f 分钟前，探活 %s）" % (age, st))
        return 0

    refreshed_early = False
    if ok:
        print("指标新鲜度不足（%.0f 分钟前），但探活 %s → 直接重采" % (age, st))
    else:
        print("探活失败（%s）→ 刷新凭证" % st)
        if not _refresh_cookie():
            print("凭证刷新失败或刷新后探活仍失败")
            print("需要 browser_use 从浏览器取 acw_tc / acw_sc__v2 写入 waf_pair.json")
            return 2
        refreshed_early = True

    rc, tail = _recrawl()
    n_ok, waf, dead = _last_state()

    # 探活只打一个请求，能过不代表整轮 42 个活动都能过 ——
    # cookie 的 TTL 只有 ~10 分钟，探活+开跑之间就可能过期。
    # 2026-12-15 20:00 实测：探活 ok → 重采 42 个全被 WAF 拦（ok=0 waf=32）。
    # 所以整轮失败（cookie_dead）或过半被拦时，再自愈一次并重采。
    if dead or (waf or 0) > 0 or not n_ok:
        if not refreshed_early:
            print("整轮被 WAF 拦（ok=%s waf=%s）→ 二次刷新凭证并重采" % (n_ok, waf))
            if _refresh_cookie():
                rc, tail = _recrawl()
                n_ok, waf, dead = _last_state()
        else:
            print("刚刷新过仍被拦（ok=%s waf=%s）→ 放弃，需人工处理" % (n_ok, waf))
            return 2

    if n_ok and (waf or 0) == 0:
        print("已重采：ok=%s waf=%s cookie_dead=%s → 看板已重建" % (n_ok, waf, dead))
        return 0
    print("重采未成功：ok=%s waf=%s cookie_dead=%s | %s" % (n_ok, waf, dead, tail))
    return 1


if __name__ == "__main__":
    sys.exit(main())
