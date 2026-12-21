#!/usr/bin/env python3
"""WAF cookie 自刷新：不碰浏览器，纯沙箱内完成。

原理：TapTap 的 WAF 是阿里云号令（acw_sc__v2）。被拦时返回的挑战页里
带着一段自己的 JS，跑完会算出 acw_sc__v2 并通过 document.cookie 写回。
所以这里不需要逆向算法（页面脚本每次混淆都不同），而是直接把挑战页
丢进 node + vm，用假的 document 把 cookie 截获下来。

⚠ 关键约束：挑战页必须原样落盘、按字节喂给 node。这个 WAF 对请求体的
一致性很敏感 —— 用 python 读出来再写回去（字符串解码）就会拿到
另一个 arg1，算出来的 cookie 无效。见 fetch() 里的注释。

用法：
    python3 cookie_refresh.py            # 刷新并写盘
    python3 cookie_refresh.py --json     # 只打印结果（给 serve 的按钮用）
退出码：0 成功 / 1 失败
"""
import json
import os
import re
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
PAIR = os.path.join(BASE, "waf_pair.json")
COOKIE = os.path.join(BASE, "waf_cookie.json")
SOLVER = os.path.join(BASE, "wafsolve.js")
CH_HTML = "/tmp/tt_challenge.html"
HDRS = "/tmp/tt_challenge_hdr.txt"

UA = ("Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0.0.0 Mobile Safari/537.36")
XUA = ("V=1&PN=WebActivity&LANG=zh_CN&VN_CODE=1&LOC=CN&PLT=Android&DS=Android"
       "&UID=673c58d7-723c-4003-a4fd-803d11a0d2a1&OS=Android&OSV=14")
REFERER = "https://www.taptap.cn/gifts"
PROBE = ("https://www.taptap.cn/webapiv2/activity/lottery/v1/prize-list"
         "?lottery_id=1384&from=0&limit=20")

# 判定「直连可用」不能只打 1384 —— 有些活动命中 CDN 缓存，单点 200 不代表全站通。
# 必须多打几个不同活动，全部通过才算真的不需要 cookie。
DIRECT_CHECK = [1384, 1367, 1380, 1385, 1391]


def _curl(url, cookie=None, timeout=15):
    """原始字节返回。第三个值是响应头文本。"""
    cmd = ["curl", "-sS", "-m", str(timeout), "-D", HDRS, url,
           "-H", "User-Agent: " + UA, "-H", "X-UA: " + XUA,
           "-H", "Referer: " + REFERER]
    if cookie:
        cmd += ["-b", cookie]
    p = subprocess.run(cmd, capture_output=True)
    hdrs = ""
    try:
        hdrs = open(HDRS, encoding="utf-8", errors="ignore").read()
    except OSError:
        pass
    return p.stdout, p.returncode, hdrs


def _ok(body):
    return body[:64].lstrip().startswith(b'{"data"') or b'"data"' in body[:64]


def _acw_tc(hdrs):
    for line in hdrs.splitlines():
        low = line.lower()
        if low.startswith("set-cookie") and "acw_tc=" in low:
            return line.split("acw_tc=")[1].split(";")[0].strip()
    return ""


def _probe_url(lid):
    return ("https://www.taptap.cn/webapiv2/activity/lottery/v1/prize-list"
            "?lottery_id=%s&from=0&limit=20" % lid)

def _all_ok(pair=None, ids=None):
    """打一组活动，全部可取才算真的可用。"""
    ok = 0
    for lid in (ids or DIRECT_CHECK):
        b, _, _ = _curl(_probe_url(lid), pair)
        if _ok(b):
            ok += 1
    return ok, len(ids or DIRECT_CHECK)

def fetch(verbose=True):
    """跑一遍挑战，返回 (acw_tc, acw_sc__v2) 或 (None, None)。

    返回 ("__direct__", "") 表示连直连都通了 —— 但这个判断必须打多个活动，
    单个接口可能命中 CDN 缓存，会给出「不需要 cookie」的假结论。
    """
    body, rc, hdrs = _curl(PROBE)
    if _ok(body):
        ok, total = _all_ok()          # 多打几个确认，别被单个缓存骗
        if ok == total:
            return "__direct__", ""
        if verbose:
            print("单个接口看似直连可用，但 %d/%d 被拦 —— 仍需 cookie" % (total - ok, total))

    tc = _acw_tc(hdrs)
    if not tc:
        if verbose:
            print("挑战页没下发 acw_tc，放弃")
        return None, None

    # 必须原样二进制落盘：任何 python 字符串往返都会让 arg1 变掉。
    with open(CH_HTML, "wb") as f:
        f.write(body)

    try:
        r = subprocess.run(["node", SOLVER, CH_HTML],
                           capture_output=True, text=True, timeout=20)
        got = json.loads(r.stdout.strip().splitlines()[-1])
        v2 = got.get("acw_sc__v2", "")
    except Exception as e:
        if verbose:
            print("node 求解失败:", e)
        return None, None

    if not v2:
        if verbose:
            print("挑战页没算出 acw_sc__v2")
        return None, None

    # 立刻验一次：有效才返回。同样打多个 —— 新 cookie 若只对个别活动有效，
    # 存下来也是假的「凭证有效」。
    ok, total = _all_ok("acw_tc=%s; acw_sc__v2=%s" % (tc, v2))
    if ok < total:
        if verbose:
            print("自算 cookie 只有 %d/%d 通过，不算成功" % (ok, total))
        return None, None
    return tc, v2


def write(tc, v2):
    now = int(time.time())
    pair = json.load(open(PAIR, encoding="utf-8")) if os.path.exists(PAIR) else {}
    pair.update({"acw_tc": tc, "acw_sc__v2": v2, "at": now, "enabled": True})
    json.dump(pair, open(PAIR, "w", encoding="utf-8"), ensure_ascii=False)
    ck = json.load(open(COOKIE, encoding="utf-8")) if os.path.exists(COOKIE) else {}
    ck.update({"acw_tc": tc, "acw_sc__v2": v2, "enabled": True, "at": now})
    json.dump(ck, open(COOKIE, "w", encoding="utf-8"), ensure_ascii=False)
    return now


def main():
    as_json = "--json" in sys.argv
    quiet = "--quiet" in sys.argv
    t0 = time.time()
    tc, v2 = fetch(verbose=not quiet and not as_json)
    if tc is None:
        if as_json:
            print(json.dumps({"ok": False, "why": "challenge_failed"}))
        sys.exit(1)
    if tc == "__direct__":
        # 直连就能拿到数据，说明此刻没被拦，不需要 cookie
        if as_json:
            print(json.dumps({"ok": True, "direct": True, "sec": round(time.time() - t0, 1)}))
        elif not quiet:
            print("直连可用，无需 cookie")
        sys.exit(0)
    at = write(tc, v2)
    if as_json:
        print(json.dumps({"ok": True, "at": at, "sec": round(time.time() - t0, 1)}))
    elif not quiet:
        print("cookie 已刷新 at=%d（%.1f 秒）" % (at, time.time() - t0))
    sys.exit(0)


if __name__ == "__main__":
    main()
