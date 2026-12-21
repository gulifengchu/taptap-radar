"""库存采集的独立进程入口。

monitor.py 每轮只发现活动；库存由这个进程单独跑，避免拖慢 60 秒轮询。

用法：
  python3 prize_worker.py           跑一轮
  python3 prize_worker.py --status  查有没有在跑
"""

import json
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
LOCK = os.path.join(BASE, "prize.lock")
PIDF = os.path.join(BASE, "prize.pid")
LOG = os.path.join(BASE, "prize.log")
LAST = os.path.join(BASE, "prize_last.json")
MAPF = os.path.join(BASE, "lottery_map.json")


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


def collect_lids():
    """收集要采的 lottery_id：lottery_map + current.json 里的抽奖活动"""
    ids = []
    try:
        d = json.load(open(MAPF, encoding="utf-8"))
        for k, v in d.items():
            if isinstance(v, int) and v > 0:
                ids.append(int(v))
            elif isinstance(v, dict) and v.get("lottery_id"):
                ids.append(int(v["lottery_id"]))
    except Exception:
        pass
    return sorted(set(ids))


def _read_last():
    try:
        return json.load(open(LAST, encoding="utf-8"))
    except Exception:
        return {}


def _write_last(d):
    try:
        tmp = LAST + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, LAST)
    except Exception:
        pass


def probe():
    """只打一个请求验 cookie 死活。

    只更新 cookie 相关字段 + last_probe_at，**不改 at** —— at 是 monitor 判断
    「该不该重新跑一轮完整采集」的基准，探活写它会把自己伪装成刚采过。
    """
    import prize
    pair = prize.load_pair()
    d = _read_last()
    if not pair:
        d.update({"cookie_dead": True, "cookie_weak": False,
                  "last_probe_at": int(time.time()), "last_probe": "no_pair"})
        _write_last(d)
        log("探活: 没有 cookie 对")
        return 1
    lst, st = prize.fetch_prizes("lot", "1384", pair)
    dead = (st != "ok")
    d.pop("reason", None)
    d.update({"cookie_dead": dead, "cookie_weak": False,
              "last_probe_at": int(time.time()), "last_probe": st})
    _write_last(d)
    log("探活: 1384 → %s，cookie %s" % (st, "已失效" if dead else "仍可用"))
    return 0 if not dead else 1


def main():
    if "--probe" in sys.argv:
        return probe()
    if "--status" in sys.argv:
        try:
            pid = int(open(PIDF).read().strip())
        except Exception:
            pid = 0
        print(f"prize_worker pid={pid} {'运行中' if pid and alive(pid) else '未运行'}")
        return

    import fcntl
    lf = open(LOCK, "a+")
    try:
        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("另一个 prize_worker 正在跑，跳过")
        return

    open(PIDF, "w").write(str(os.getpid()))

    import prize
    if not prize.load_pair():
        log("没有 cookie 对，跳过库存采集")
        return

    lids = collect_lids()
    if not lids:
        log("没有可采的 lottery_id")
        return

    t0 = time.time()
    try:
        ok, waf = prize.batch(lids=lids)
    except Exception as e:
        log(f"采集异常: {e}")
        return
    dt = time.time() - t0
    cookie_dead = (ok == 0 and waf > 0)
    # 部分失效：抽奖类成批被拦但没全灭时，原来 cookie_dead=False，
    # 库存会静默降级成旧值，谁也不知道。用「过半被 WAF 拦」当警戒线。
    cookie_weak = (not cookie_dead) and waf > 0 and (waf >= max(3, len(lids) // 2))

    log(f"完成 {dt:.1f}s，{len(lids)} 个抽奖活动，成功 {ok}，WAF {waf}")

    t = int(time.time())
    _write_last({"at": t, "last_full_at": t, "lid": len(lids),
                 "ok": ok, "waf": waf,
                 "cookie_dead": cookie_dead, "cookie_weak": cookie_weak})

    if cookie_dead or cookie_weak:
        log(f"⚠️ cookie {'失效' if cookie_dead else '过半被拦'}（WAF {waf} 个），需从浏览器刷新 waf_pair.json")
        try:
            import subprocess
            subprocess.run(["android-notification", "send",
                            "--title", "库存 cookie 已失效" if cookie_dead else "库存采集大面积被拦",
                            "--body", f"WAF 拦下 {waf}/{len(lids)}，抽奖奖池需要刷新 cookie"],
                           capture_output=True, timeout=15)
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main() or 0)
