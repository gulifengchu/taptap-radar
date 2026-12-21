"""阿里云 WAF 的 acw_sc__v2 自算。

流程：
  1. 请求任一被拦的 API，拿到挑战页和新的 acw_tc
  2. 从挑战页正则出 arg1（40~46 位 hex）
  3. unsbox(arg1) 按固定置换表重排 -> 再与固定 mask 逐位 XOR -> acw_sc__v2
  4. 带着 acw_tc + acw_sc__v2 重试，WAF 放行

这样就不再依赖 browser_use 手动取 cookie，cookie 失效能自愈。
"""

import json
import os
import re
import subprocess
import time

BASE = os.path.dirname(os.path.abspath(__file__))
COOK = os.path.join(BASE, "waf_cookie.json")

UA = ("Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122 Mobile Safari/537.36")

# WAF 混淆脚本里的固定置换表（46 项，值 = 目标下标 + 1，按 hex 记）
BOX = ["15", "35", "29", "24", "33", "16", "1", "38", "10", "9", "19", "17",
       "8", "21", "44", "39", "31", "37", "3", "2", "4", "5", "6", "7",
       "26", "23", "13", "14", "40", "30", "11", "28", "22", "41", "20",
       "27", "18", "12", "25", "32", "42", "34", "36", "43", "45", "46"]

MASK = "3000176000856006061501533003690027800375"


def unsbox(arg1):
    """按 BOX 重排字符串；BOX[i] 给出第 i 个输入字符应落到的输出位置。"""
    out = [None] * len(arg1)
    for i, ch in enumerate(arg1):
        if i >= len(BOX):
            break
        pos = int(BOX[i], 16) - 1
        if 0 <= pos < len(out):
            out[pos] = ch
    return "".join(c for c in out if c is not None)


def hex_xor(a, b):
    """逐位 hex XOR，长度取短的那个。"""
    n = min(len(a), len(b))
    return "".join(
        "%x" % (int(a[i], 16) ^ int(b[i], 16)) for i in range(n)
    )


def make_v2(arg1):
    """arg1 -> acw_sc__v2 的值（不含前缀）。"""
    return hex_xor(unsbox(arg1), MASK)


def _curl(url, extra=None, timeout=12, ua=True):
    cmd = ["curl", "-sS", "-m", str(timeout), "-D", "-", url]
    if ua:
        cmd += ["-A", UA]
    if extra:
        cmd += extra
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout + 4)
        return r.stdout
    except Exception:
        return ""


def fetch_challenge(target_url, extra_headers=None):
    """请求目标 URL，从响应里挖出 acw_tc 与 arg1，算出 v2。返回 (tc, v2)。"""
    raw = _curl(target_url, extra_headers, timeout=12)
    if not raw:
        return "", ""
    head, _, body = raw.partition("\r\n\r\n")
    tc = ""
    for line in head.splitlines():
        low = line.lower()
        if low.startswith("set-cookie: acw_tc="):
            tc = line.split("acw_tc=", 1)[1].split(";", 1)[0].strip()
            break
    arg1 = ""
    m = re.search(r"arg1='([0-9a-fA-F]+)'", body)
    if m:
        arg1 = m.group(1)
    elif body.startswith("{"):
        # 没被拦，不用 cookie
        return "", ""
    v2 = make_v2(arg1) if arg1 else ""
    return tc, v2


def save(tc, v2):
    json.dump({"acw_tc": tc, "acw_sc__v2": v2, "at": int(time.time())},
              open(COOK, "w", encoding="utf-8"), indent=1)


def load():
    try:
        return json.load(open(COOK, encoding="utf-8"))
    except Exception:
        return {}


def ensure_cookie(sample_url, extra_headers=None, force=False, max_age=1500):
    """确保手上有新鲜的 acw_tc + acw_sc__v2。返回 cookie 串，失败返回 ''。"""
    c = load()
    if not force and c.get("acw_sc__v2") and \
            time.time() - c.get("at", 0) < max_age:
        return f"acw_tc={c['acw_tc']}; acw_sc__v2={c['acw_sc__v2']}"
    tc, v2 = fetch_challenge(sample_url, extra_headers)
    if tc and v2:
        save(tc, v2)
        return f"acw_tc={tc}; acw_sc__v2={v2}"
    if c.get("acw_sc__v2"):
        return f"acw_tc={c.get('acw_tc', '')}; acw_sc__v2={c['acw_sc__v2']}"
    return ""


if __name__ == "__main__":
    u = ("https://www.taptap.cn/webapiv2/activity/lottery/v1/announcement"
         "?lottery_id=1391&from=0&limit=50&for_carousel=1")
    tc, v2 = fetch_challenge(u)
    print("acw_tc:", tc)
    print("acw_sc__v2:", v2, "(len %d)" % len(v2))
    if tc and v2:
        save(tc, v2)
        print("saved ->", COOK)
