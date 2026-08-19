#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cancel_started.py v5 — 撤掉「比赛已真实开打、但仍挂着没成交」的单

判据:Polymarket 自己的 gamma API(免费、无 key、按 slug 直查、不需要姓名匹配)
  live=True                  -> 正在打   -> CANCEL
  ended=True 或 closed=True  -> 已结束   -> CANCEL
  以上都不是                  -> 未开打   -> KEEP  ★ 这条就是"不错失机会"
  gamma 查不到 / 没 slug / 查询失败 -> KEEP + Telegram 报警,绝不靠排程猜着撤

为什么不用排程时间(Poly 的 start_time)判:
  2026-08-19 实测 176 场,Poly start_time 与真实开赛偏差 中位 +25min、95 分位 +240min。
  纯排程口径误撤率: 宽限15min->52% / 60min->25% / 120min->17%,长尾太肥,任何阈值都错。
  gamma 的 live/ended 是实时真值,直接绕开这个问题。

为什么不用 API-Tennis:
  v3/v4 曾用 get_fixtures,但那是付费/限额 key(用户白嫖轮换,失效是迟早的),
  且需要姓名模糊匹配(实测匹配率约五成)。gamma 免费且按 slug 精确命中,严格更优。

延期/改期: gamma 的 live 是实时状态,延期的比赛就是没 live,天然正确。

调用量: 每轮按"当前未成交挂单"涉及的 distinct slug 查,通常 0-3 次;无挂单时 0 次。
默认 dry-run。--execute 才真撤。
"""
import sys, os, json, time, sqlite3, argparse
import datetime as dt

sys.path.insert(0, '/root/polymarket_bot')
os.chdir('/root/polymarket_bot')

DB = '/root/polymarket_data/shadow_book.db'
CREDS = '/root/polymarket_bot/.clob_creds'
GAMMA = 'https://gamma-api.polymarket.com/events'

HTTP_TIMEOUT = 75.0
RETRY = 3
ALERT_STATE = '/root/polymarket_bot/.cancel_started_alert'
ALERT_EVERY_H = 6

UTC = dt.timezone.utc


def notify(text, throttle_key=None):
    try:
        if throttle_key:
            last = 0.0
            try:
                for line in open(ALERT_STATE):
                    k, v = line.strip().split('=', 1)
                    if k == throttle_key:
                        last = float(v)
            except Exception:
                pass
            if time.time() - last < ALERT_EVERY_H * 3600:
                return
        import telegram_push
        telegram_push.send(text)
        if throttle_key:
            rows = {}
            try:
                for line in open(ALERT_STATE):
                    k, v = line.strip().split('=', 1)
                    rows[k] = v
            except Exception:
                pass
            rows[throttle_key] = str(time.time())
            with open(ALERT_STATE, 'w') as f:
                for k, v in rows.items():
                    f.write('%s=%s\n' % (k, v))
    except Exception as e:
        print('   [Telegram 推送失败: %s]' % type(e).__name__)


def parse_ts(s):
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(str(s).strip().replace('Z', '+00:00'))
    except Exception:
        return None
    return d.astimezone(UTC) if d.tzinfo else d.replace(tzinfo=UTC)


def token_info(cur, token_id):
    """该 token 最新一轮的记录(slug 是查 gamma 的钥匙)。"""
    row = cur.execute(
        "SELECT slug, event_title, asset, start_time FROM candidates "
        "WHERE token_id=? AND slug IS NOT NULL AND slug!='' "
        "ORDER BY run_timestamp DESC LIMIT 1", (token_id,)).fetchone()
    if not row:
        return None
    return dict(slug=row[0], title=row[1], asset=row[2], start=parse_ts(row[3]))


def gamma_state(slug, cache):
    """返回 (状态, 详情)。状态: LIVE / OVER / NOT_STARTED / UNKNOWN"""
    if slug in cache:
        return cache[slug]
    import requests
    try:
        r = requests.get(GAMMA, params={'slug': slug}, timeout=25)
        r.raise_for_status()
        d = r.json()
        evs = d if isinstance(d, list) else d.get('events', [])
        ev = evs[0] if evs else None
    except Exception as e:
        cache[slug] = ('UNKNOWN', 'gamma 查询失败: %s' % type(e).__name__)
        return cache[slug]
    if not ev:
        cache[slug] = ('UNKNOWN', 'gamma 查不到该 slug')
        return cache[slug]
    live, ended, closed = ev.get('live'), ev.get('ended'), ev.get('closed')
    period, score = ev.get('period'), ev.get('score')
    if live:
        cache[slug] = ('LIVE', '正在打(%s,比分 %s)' % (period, score))
    elif ended or closed:
        cache[slug] = ('OVER', '已结束(%s,比分 %s)' % (period, score))
    else:
        cache[slug] = ('NOT_STARTED', '尚未开打(live=%s ended=%s closed=%s)' % (live, ended, closed))
    return cache[slug]


def decide(info, cache, now):
    if info is None:
        return 'SKIP', '库里查不到该 token / 无 slug(不认识的单,不碰)', False
    state, why = gamma_state(info['slug'], cache)
    hrs = (now - info['start']).total_seconds() / 3600.0 if info.get('start') else None
    tail = '' if hrs is None else '(排程 %+.1fh)' % hrs
    if state == 'LIVE':
        return 'CANCEL', why + tail, False
    if state == 'OVER':
        return 'CANCEL', why + tail, False
    if state == 'NOT_STARTED':
        return 'KEEP', why + tail, False
    return 'KEEP', why + ' -> 不猜,保留' + tail, True   # UNKNOWN 需要报警


def build_client():
    from py_clob_client_v2.client import ClobClient
    from py_clob_client_v2 import ApiCreds
    # 库的 _http_client 是模块级单例,用 httpx 默认 5s;而这条通道实测会卡 30.26s
    # (最终仍返回 200)。只在本进程内换掉它,不动库文件(auto_trade 共用同一个库)。
    try:
        import httpx
        import py_clob_client_v2.http_helpers.helpers as _H
        if getattr(_H._http_client, '_cs_patched', None) is None:
            c = httpx.Client(http2=True, timeout=HTTP_TIMEOUT)
            c._cs_patched = True
            _H._http_client = c
    except Exception as e:
        print('   [超时补丁未生效(%s),退回库默认 + 重试]' % type(e).__name__)
    cr = json.load(open(CREDS))
    return ClobClient(host='https://clob.polymarket.com', chain_id=137,
                      key=cr['private_key'],
                      creds=ApiCreds(api_key=cr['api_key'], api_secret=cr['api_secret'],
                                     api_passphrase=cr['api_passphrase']),
                      signature_type=cr['signature_type'], funder=cr['funder'])


def with_retry(fn, label):
    last = None
    for i in range(RETRY):
        t0 = time.time()
        try:
            return fn()
        except Exception as e:
            last = e
            print('   [%s 第%d次失败 %.1fs: %s]' % (label, i + 1, time.time() - t0, type(e).__name__))
    raise last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--execute', action='store_true')
    ap.add_argument('--backtest', action='store_true')
    args = ap.parse_args()

    now = dt.datetime.now(UTC)
    con = sqlite3.connect('file:%s?mode=ro' % DB, uri=True)
    cur = con.cursor()
    cache = {}

    mode = 'EXECUTE 真撤' if args.execute else ('BACKTEST 回放' if args.backtest else 'DRY-RUN 只看')
    print('=== cancel_started v5  %s UTC | %s ===' % (now.strftime('%Y-%m-%d %H:%M:%S'), mode))

    if args.backtest:
        rows = cur.execute("SELECT order_id, token_id FROM auto_orders WHERE status='PLACED' "
                           "ORDER BY placed_at DESC LIMIT 25").fetchall()
        tally = {}
        for oid, tok in rows:
            info = token_info(cur, tok)
            act, why, _ = decide(info, cache, now)
            tally[act] = tally.get(act, 0) + 1
            print('   [%-6s] %-38s %s' % (act, ((info or {}).get('title') or '?')[:38], why))
        print('')
        print('回放 %d 笔 -> %s | gamma 调用 %d 次' % (len(rows), tally, len(cache)))
        con.close()
        return

    client = build_client()
    orders = with_retry(lambda: client.get_open_orders(), 'get_open_orders')
    print('    账户当前活挂单: %d 笔' % len(orders))
    if not orders:
        print('没有活挂单,无事可做(本轮 0 次 gamma 调用)。')
        con.close()
        return
    print('')

    buckets = {'CANCEL': [], 'KEEP': [], 'SKIP': []}
    need_alert = []
    for o in orders:
        tok = o.get('asset_id') or o.get('token_id') or o.get('asset')
        oid = o.get('id') or o.get('order_id') or o.get('orderID')
        size = float(o.get('original_size') or 0)
        matched = float(o.get('size_matched') or 0)
        price = float(o.get('price') or 0)
        info = token_info(cur, tok)
        act, why, alert = decide(info, cache, now)
        rec = dict(oid=oid, title=(info or {}).get('title') or '?', price=price,
                   locked=round((size - matched) * price, 2), matched=matched, why=why)
        buckets[act].append(rec)
        if alert:
            need_alert.append(rec)

    for name in ('CANCEL', 'KEEP', 'SKIP'):
        arr = buckets[name]
        print('--- %s (%d 笔) ---' % (name, len(arr)))
        for r in arr:
            print('   %-36s $%-7s 价%-6s 已成交%-6s | %s' % (r['title'][:36], r['locked'], r['price'], r['matched'], r['why']))
            print('       orderID: %s' % r['oid'])
        if not arr:
            print('   (无)')
        print('')

    print('gamma 调用 %d 次 | 拟撤销合计锁定 $%.2f' % (len(cache), sum(r['locked'] for r in buckets['CANCEL'])))

    if need_alert:
        notify('⚠️ *撤单防护有盲区*\n\n%d 笔挂单在 gamma 里查不到状态,已按"不猜"保留:\n%s\n'
               '(此提醒每 %d 小时最多一次)' % (
                   len(need_alert), '\n'.join('• %s — %s' % (r['title'][:40], r['why']) for r in need_alert[:5]),
                   ALERT_EVERY_H), throttle_key='gamma_unknown')

    to_cancel = buckets['CANCEL']
    if not args.execute:
        print('>>> DRY-RUN 结束,什么都没动。')
        con.close()
        return
    if not to_cancel:
        con.close()
        return

    print('>>> EXECUTE:撤单 %d 笔' % len(to_cancel))
    res = with_retry(lambda: client.cancel_orders([r['oid'] for r in to_cancel]), 'cancel_orders')
    ok = res.get('canceled') or []
    bad = res.get('not_canceled') or {}
    print('   canceled     : %s' % ok)
    print('   not_canceled : %s' % bad)
    lines = ['🔕 *已撤开赛挂单* %d 笔' % len(ok), '']
    for r in to_cancel:
        lines.append('• %s' % r['title'][:44])
        lines.append('  $%s @ %s — %s' % (r['locked'], r['price'], r['why']))
    if bad:
        lines.append('')
        lines.append('未撤成功 %d 笔(多为已成交/已失效)' % len(bad))
    notify('\n'.join(lines))
    con.close()


if __name__ == '__main__':
    main()
