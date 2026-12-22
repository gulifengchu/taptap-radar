#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 TapTap 分享链接/活动页加入 manual_activities.json（供 Actions 调用）"""
import json, os, re, subprocess, sys, time, urllib.parse

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE)
import prize


def fetch(url):
    r = subprocess.run(['curl', '-sS', '-L', '-m', '25', url,
                        '-H', 'User-Agent: ' + prize.UA,
                        '-H', 'X-UA: ' + prize.XU],
                       capture_output=True, text=True)
    return r.stdout or ''


def resolve(url):
    """短链跟跳到最终地址"""
    if '/poster/' in url:
        return url
    r = subprocess.run(['curl', '-sSL', '-m', '20', '-o', '/dev/null',
                        '-w', '%{url_effective}', url,
                        '-H', 'User-Agent: ' + prize.UA],
                       capture_output=True, text=True)
    return (r.stdout or '').strip() or url


def main():
    raw = (sys.argv[1] if len(sys.argv) > 1 else '').strip()
    if not raw:
        print('缺少链接'); return 1
    # 允许直接粘贴整段分享文案：从里面抠出第一个 http(s) 链接
    mu = re.search(r'https?://[^\s\u3000]+', raw)
    if mu:
        raw = mu.group(0).rstrip('，。,.、）)】]」》<>')
    print('提取链接:', raw)
    url = resolve(raw)
    m = re.search(r'/poster/([A-Za-z0-9]+)', url)
    if not m:
        print('没识别出 poster id：' + url); return 1
    poster_id = m.group(1)
    url = 'https://www.taptap.cn/poster/' + poster_id

    html = fetch(url)
    t = re.search(r'<title>(.*?)</title>', html, re.S)
    title = (t.group(1).strip() if t else '')
    ids = prize.extract_ids(html) if html else {}
    lid = ids.get('lottery_id')
    print('title=', title, '| lottery_id=', lid)
    if not title:
        print('没拿到标题'); return 1

    end = 0
    if lid:
        pair = prize.load_pair()
        lst, st = prize.fetch_prizes('lot', str(lid), pair)
        if lst:
            ex = [p.get('expired_time') or 0 for p in lst]
            end = max(ex) if ex else 0
            print('prizes', len(lst), 'status', st)
    if not end:
        end = int(time.time()) + 30 * 86400

    app = ''
    mt = re.search(r'下载《([^》]+)》', title)
    if mt:
        app = mt.group(1)
    BIG = ['iPhone', 'iPad', 'PS5', 'PS4', '京东卡', '黄金', '手机', '平板', '耳机',
           '相机', '手表', '显卡', '电视', '无人机', '金条', 'Switch', 'MacBook']
    entry = {
        't': '热门活动',
        'title': title,
        'app': app,
        'start': int(time.time()),
        'end': end,
        'url': url,
        'uri': 'taptap://taptap.com/to?fullscreen=1&url=' + urllib.parse.quote(url, safe=''),
        'big': any(w in title for w in BIG),
    }

    man_path = os.path.join(BASE, 'manual_activities.json')
    man = {'items': []}
    if os.path.exists(man_path):
        try:
            man = json.load(open(man_path, encoding='utf-8'))
        except Exception:
            man = {'items': []}
    items = man.get('items') or []
    for i, x in enumerate(items):
        if x.get('url') == url:
            items[i] = entry
            break
    else:
        items.append(entry)
    json.dump({'items': items}, open(man_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    if lid:
        lm_path = os.path.join(BASE, 'lottery_map.json')
        lm = {}
        if os.path.exists(lm_path):
            try:
                lm = json.load(open(lm_path, encoding='utf-8'))
            except Exception:
                lm = {}
        lm[url] = int(lid)
        json.dump(lm, open(lm_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    print('添加完成:', title, '| end', end, '| 清单共', len(items))
    return 0


if __name__ == '__main__':
    sys.exit(main())
