#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
open_orders_audit.py  --  存量挂单安检(只读)

列出账户当前真实未成交挂单,并对每张标注:
  - 距开赛还有多久 / 已开赛多久
  - 实时盘口 spread(宽盘标红)
  - 锁定金额

只读:不下单、不撤单、不写库。撤单永远由用户人工拍板(铁律 5)。

用法: sudo /root/polymarket_bot/.venv-clob/bin/python /root/polymarket_bot/open_orders_audit.py
"""
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, '/root/polymarket_bot')
import httpx
from py_clob_client_v2.client import ClobClient
from py_clob_client_v2 import ApiCreds

CREDS_PATH = '/root/polymarket_bot/.clob_creds'
DB_PATH = '/root/polymarket_data/shadow_book.db'
HOST = 'https://clob.polymarket.com'
WIDE_SPREAD = 0.20          # 与 auto_trade.MAX_SPREAD_REAL 对齐

# clob 认证端点会间歇性卡 ~30s 后才返回 200(2026-08-19 实测 8 次中 2 次)。
# 与其干等,不如短超时快速重试 —— 实测重试基本第二次就秒回。
REQ_TIMEOUT = 8.0
REQ_RETRIES = 4


def with_retry(label, fn):
    """短超时 + 重试,扛 CLOB 认证端点的间歇性 30 秒卡顿。"""
    last = None
    for attempt in range(1, REQ_RETRIES + 1):
        t0 = time.time()
        try:
            return fn()
        except Exception as e:
            last = e
            sys.stderr.write('  [retry] %s 第%d次失败(%.1fs): %s\n'
                             % (label, attempt, time.time() - t0, type(e).__name__))
            time.sleep(0.5 * attempt)
    raise RuntimeError('%s 重试 %d 次仍失败: %s' % (label, REQ_RETRIES, last))


def load_client():
    cr = json.load(open(CREDS_PATH))
    return ClobClient(
        host=HOST, chain_id=137, key=cr['private_key'],
        creds=ApiCreds(api_key=cr['api_key'], api_secret=cr['api_secret'],
                       api_passphrase=cr['api_passphrase']),
        signature_type=cr['signature_type'], funder=cr['funder'])


def fetch_open_orders(client):
    def _do():
        h = client._l2_headers('GET', '/data/orders')
        r = httpx.get(HOST + '/data/orders', headers=h, timeout=REQ_TIMEOUT)
        r.raise_for_status()
        return r.json()
    payload = with_retry('拉取挂单', _do)
    if isinstance(payload, dict):
        return payload.get('data') or []
    return payload or []


def parse_start(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace('Z', '+00:00'))
    except Exception:
        return None


def humanize(delta_sec):
    """把秒数转成 '还有 3h20m' / '已开赛 1h05m'。"""
    tag = '距开赛' if delta_sec > 0 else '已开赛'
    v = abs(int(delta_sec))
    return '%s %dh%02dm' % (tag, v // 3600, (v % 3600) // 60)


def lookup_meta(cur, token_id):
    row = cur.execute(
        'SELECT event_title, asset, start_time, tier, price FROM candidates '
        'WHERE token_id=? ORDER BY id DESC LIMIT 1', (token_id,)).fetchone()
    if not row:
        return {}
    return {'event': row[0], 'asset': row[1], 'start_time': row[2],
            'tier': row[3], 'db_price': row[4]}


def main():
    now = datetime.now(timezone.utc)
    print('=== 存量挂单安检 | %s UTC ===' % now.strftime('%Y-%m-%d %H:%M:%S'))
    print('')

    client = load_client()
    orders = fetch_open_orders(client)
    print('真实未成交挂单: %d 张' % len(orders))
    if not orders:
        print('')
        print('账户当前没有任何挂单 —— 无敞口,无需处理。')
        return

    conn = sqlite3.connect('file:%s?mode=ro' % DB_PATH, uri=True)
    cur = conn.cursor()

    total_locked = 0.0
    live_locked = 0.0
    live_rows = []

    print('')
    for i, o in enumerate(orders, 1):
        token = o.get('asset_id') or o.get('token_id') or ''
        price = float(o.get('price') or 0)
        orig = float(o.get('original_size') or 0)
        matched = float(o.get('size_matched') or 0)
        remain = orig - matched
        locked = round(price * remain, 2)
        total_locked += locked

        meta = lookup_meta(cur, token)
        st = parse_start(meta.get('start_time'))
        delta = (st - now).total_seconds() if st else None
        started = (delta is not None and delta <= 0)

        try:
            ask = float(with_retry('get_price ask', lambda: client.get_price(token, 'SELL'))['price'])
            bid = float(with_retry('get_price bid', lambda: client.get_price(token, 'BUY'))['price'])
            spread = round(ask - bid, 4)
        except Exception as e:
            ask = bid = spread = None
            sys.stderr.write('  [warn] 取不到盘口: %s\n' % type(e).__name__)

        flags = []
        if started:
            flags.append('⚠️已开赛')
        if spread is not None and spread >= WIDE_SPREAD:
            flags.append('⚠️宽盘')

        print('[%d] %s' % (i, meta.get('event') or '(库中无记录)'))
        print('    标的: %s | tier=%s' % (meta.get('asset') or '?', meta.get('tier') or '?'))
        print('    挂单价 %.3f | 剩余 %.2f 股 | 锁定 $%.2f' % (price, remain, locked))
        if spread is not None:
            print('    实时盘口 bid=%.3f ask=%.3f spread=%.4f' % (bid, ask, spread))
        print('    开赛时间 %s   %s' % (
            meta.get('start_time') or '?',
            humanize(delta) if delta is not None else '(无 start_time)'))
        print('    order_id %s' % (o.get('id') or '?'))
        if flags:
            print('    >>> %s' % '  '.join(flags))
        print('')

        if started:
            live_locked += locked
            live_rows.append((meta.get('asset') or '?', locked, o.get('id') or '?'))

    print('---------------------------------------------')
    print('合计锁定资金: $%.2f' % total_locked)
    print('其中已开赛still挂着: %d 张 / $%.2f' % (len(live_rows), live_locked))
    if live_rows:
        print('')
        print('已开赛仍挂着的单(这批就是"被砸穿"风险敞口):')
        for asset, locked, oid in live_rows:
            print('  - %-24s $%6.2f  order_id=%s' % (asset[:24], locked, oid))
        print('')
        print('撤单需要你人工拍板 —— 确认后我再出带 orderID 的撤单命令。')
    conn.close()


if __name__ == '__main__':
    main()
