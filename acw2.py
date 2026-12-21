#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""acw2.py — 阿里云 WAF acw_sc__v2 本地生成

挑战页给出 arg1（`var arg1='...'`，取 slice(10,60) 共 50 字符），
求解流程：unsbox(arg1) → hexXor(key) → acw_sc__v2。
"""
import re
import sys

# unsbox 的置换表（40 个位置）
BOX = [0xf, 0x23, 0x1d, 0x18, 0x21, 0x10, 0x1, 0x26, 0xa, 0x9,
       0x13, 0x1f, 0x28, 0x1b, 0x16, 0x17, 0x19, 0xd, 0x6, 0xb,
       0x27, 0x12, 0x14, 0x8, 0xe, 0x15, 0x20, 0x1a, 0x2, 0x1e,
       0x7, 0x4, 0x11, 0x5, 0x3, 0x1c, 0x22, 0x25, 0xc, 0x24]

# 常见的一批 key（按顺序试）
KEYS = ['3000176000856006061501533003690027800375',
        '3000176000856006061501533003690027800375a',
        '1000951100145004143365140001151010222355']


def unsbox(s):
    out = [''] * len(BOX)
    for i, ch in enumerate(s):
        for j, b in enumerate(BOX):
            if b == i + 1:
                out[j] = ch
                break
    return ''.join(out)


def hex_xor(a, key):
    n = min(len(a), len(key))
    return ''.join('%02x' % (int(a[i:i + 2], 16) ^ int(key[i:i + 2], 16))
                   for i in range(0, n - n % 2, 2))


def solve(arg1, key):
    return hex_xor(unsbox(arg1), key)


def extract_arg1(html):
    m = re.search(r"var arg1='([0-9a-fA-F]+)'", html)
    if not m:
        return None
    return m.group(1)[:50]


if __name__ == '__main__':
    a1 = sys.argv[1] if len(sys.argv) > 1 else None
    if a1:
        print('arg1  ', a1, len(a1))
        print('unsbox', unsbox(a1))
        for k in KEYS:
            print('key', k[:12], '->', solve(a1, k))
