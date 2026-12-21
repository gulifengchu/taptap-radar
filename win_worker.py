"""中奖名单采集的独立进程入口。

monitor.py 每轮只把活动数据写进 current.json 就收工；中奖名单由这个进程
单独跑，避免几十个请求把 60 秒的轮询周期撑破。

用法：
  python3 win_worker.py          跑一轮
  python3 win_worker.py --status 查有没有在跑
"""

import json
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
LOCK = os.path.join(BASE, "win.lock")
PIDF = os.path.join(BASE, "win.pid")
LOG = os.path.join(BASE, "win.log")


def log(msg):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def main():
    if "--status" in sys.argv:
        try:
            pid = int(open(PIDF).read().strip())
        except Exception:
            pid = 0
        print(f"win_worker pid={pid} {'运行中' if pid and alive(pid) else '未运行'}")
        return

    import fcntl
    lf = open(LOCK, "a+")
    try:
        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("另一个 win_worker 正在跑，跳过")
        return

    open(PIDF, "w").write(str(os.getpid()))

    cur = os.path.join(BASE, "current.json")
    if not os.path.exists(cur):
        log("current.json 还不存在，先跑 monitor.py")
        return
    rows = json.load(open(cur, encoding="utf-8")).get("rows") or []

    import winners
    t0 = time.time()
    try:
        stream, new_big, new_any, tried, got, dead_ids = winners.collect(rows)
    except Exception as e:
        log(f"采集失败: {e}")
        return
    miss = tried - got
    line = (f"完成 {time.time() - t0:.1f}s，流水 {len(stream)} 条，新增 {len(new_any)}"
            f"，覆盖 {got}/{tried}")
    if miss:
        # 抓失败的活动必须点名 —— 流水卡住时第一眼就能看出是哪个大活动掉了
        # （实测 18:15 那轮 1380《无期迷途》掉了，它是流水的主要来源，
        #  但日志只写「新增 41」，完全看不出 8 个活动没采到。）
        names = []
        try:
            tt = json.load(open(os.path.join(BASE, "lid_titles.json"), encoding="utf-8"))
            names = [tt.get(str(x), "#%s" % x)[:22] for x in dead_ids[:4]]
        except Exception:
            names = ["#%s" % x for x in dead_ids[:4]]
        line += "（%d 个抓失败%s）" % (miss, "：" + "、".join(names) if names else "")
    log(line)
    if new_big:
        log(f"🏆 大奖 {len(new_big)} 条")


if __name__ == "__main__":
    main()
