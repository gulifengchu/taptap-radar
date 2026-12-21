#!/usr/bin/env python3
"""扫描 current.json 里新出现的 poster 活动 → 解析 lottery_id → 写入 lottery_map.json"""
import json, os, subprocess, sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import prize

MAPF = os.path.join(BASE, 'lottery_map.json')
CUR = os.path.join(BASE, 'current.json')


def fetch_html(url):
    r = subprocess.run(['curl', '-sS', '-m', '20', url,
                        '-H', 'User-Agent: ' + prize.UA,
                        '-H', 'X-UA: ' + prize.XU],
                       capture_output=True, text=True)
    return r.stdout or ''


def main():
    m = json.load(open(MAPF, encoding='utf-8'))
    cur = json.load(open(CUR, encoding='utf-8'))
    pids = []
    for r in cur.get('rows', []):
        u = r.get('url') or ''
        if '/poster/' in u:
            p = u.split('/poster/')[1].split('?')[0].split('&')[0]
            if p and p not in pids:
                pids.append(p)
    todo = []
    for p in pids:
        k = 'https://www.taptap.cn/poster/' + p
        if k not in m or not m[k]:
            todo.append(p)
    print('poster total', len(pids), 'todo', len(todo))
    added = 0
    for p in todo:
        url = 'https://www.taptap.cn/poster/' + p
        html = fetch_html(url)
        ids = prize.extract_ids(html) if html else {}
        print(' ', p, 'html', len(html), ids)
        if ids.get('lottery_id'):
            m[url] = ids['lottery_id']
            added += 1
    if added:
        json.dump(m, open(MAPF, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('added', added, 'map total', len(m))


if __name__ == '__main__':
    main()
