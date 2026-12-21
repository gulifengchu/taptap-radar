"""TapTap WAF cookie 的兜底处理。

实测结论（2026-12-11）：`activity/lottery/v1/announcement` 这个接口
在不带任何 cookie 的情况下连续 15 发全部 200，平均 0.48s/个。
所以 cookie 不是必需的，**不要主动刷新 acw_tc**——一旦带上一对不匹配的
acw_tc / acw_sc__v2，WAF 每发都返回挑战页，反而把每个请求拖进重试，
这是之前每轮 86 秒的真凶。

策略：默认不带 cookie 直连；只有真被拦（返回挑战页）时才启用缓存的一对，
并且必须同源（同一次下发）。两者都失效就放弃，不再无谓重试。
"""
import json, os, subprocess, time

BASE = os.path.dirname(os.path.abspath(__file__))
COOK = os.path.join(BASE, "waf_cookie.json")
UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/122 Mobile Safari/537.36"


def load():
    try:
        return json.load(open(COOK, encoding="utf-8"))
    except Exception:
        return {}


def save(c):
    c["at"] = int(time.time())
    json.dump(c, open(COOK, "w", encoding="utf-8"), indent=1)


def cookie_header():
    """只在缓存的一对明确可用时返回 cookie 串，否则返回空（空 = 直连）。"""
    c = load()
    if not c.get("enabled"):
        return ""
    v2, tc = c.get("acw_sc__v2", ""), c.get("acw_tc", "")
    if not v2:
        return ""
    if time.time() - c.get("at", 0) > 1500:   # 超过 25 分钟不再赌
        return ""
    parts = [f"acw_sc__v2={v2}"]
    if tc:
        parts.insert(0, f"acw_tc={tc}")
    return "; ".join(parts)


def probe(url, extra_headers=None, timeout=8):
    """直连打一发：返回 True 表示没被 WAF 拦。"""
    cmd = ["curl", "-sS", "-m", str(timeout), url, "-A", UA]
    if extra_headers:
        cmd += extra_headers
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout + 4)
        body = r.stdout or ""
    except Exception:
        return False
    if not body.strip() or "<textarea" in body or "aliyun_waf" in body:
        return False
    try:
        return json.loads(body).get("success") is True
    except Exception:
        return False
