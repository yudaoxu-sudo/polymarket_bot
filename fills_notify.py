#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成交通知: 查 auto_orders 里已下的单, 对照CLOB真实成交, 新成交推送一次(不重复)。
挂cron每30分钟。成交量看 size_matched。

2026-08-20 修复三处:
1) 死单池只进不出。原查询 WHERE notified_fill=0 会把过期/失效的单永远留在池里,
   每 30 分钟全量重查。实测 295 笔里 291 笔已死(最老 2026-06-05),
   每天产生 14160 次无效 CLOB 调用 + 65 万行日志(76MB)。
   -> 新增 giveup_at 列(纯加法,不动 status 语义,下游 cancel_started /
      real_fill_audit 仍按 PLACED/FILLED 读):超过 GIVEUP_DAYS 天且查询失败的单
      标记放弃,不再重查。
2) UPDATE 用 WHERE token_id=? 而非 order_id -> 同 token 多单会连坐误标。
   (实测目前 0 个 token 有多笔单,是地雷不是火灾,但顺手拆掉。)
3) 日志噪音:每笔失败一行 -> 改为汇总一行。
"""
import json, sqlite3, sys, time
import datetime as dt

DB = "/root/polymarket_data/shadow_book.db"
CREDS = "/root/polymarket_bot/.clob_creds"
sys.path.insert(0, "/root/polymarket_bot")

GIVEUP_DAYS = 3       # 下单超过这么多天且查不到 -> 判定死单,不再重查
                      # (实测下单到开赛中位 23 小时,3 天足够宽松)
HTTP_TIMEOUT = 75.0   # 库单例默认 5s,而该通道实测会卡 30s+


def build_client():
    cr = json.load(open(CREDS))
    from py_clob_client_v2.client import ClobClient
    from py_clob_client_v2 import ApiCreds
    # 只在本进程内加大超时,不改库文件(auto_trade 共用同一个库)
    try:
        import httpx
        import py_clob_client_v2.http_helpers.helpers as _H
        if getattr(_H._http_client, '_fn_patched', None) is None:
            c = httpx.Client(http2=True, timeout=HTTP_TIMEOUT)
            c._fn_patched = True
            _H._http_client = c
    except Exception:
        pass
    return ClobClient(host="https://clob.polymarket.com", chain_id=137,
        key=cr["private_key"],
        creds=ApiCreds(api_key=cr["api_key"], api_secret=cr["api_secret"],
                       api_passphrase=cr["api_passphrase"]),
        signature_type=cr["signature_type"], funder=cr["funder"])


def ensure_column(cur):
    """giveup_at: 纯新增列,老库自动补上。"""
    cols = [r[1] for r in cur.execute("PRAGMA table_info(auto_orders)").fetchall()]
    if "giveup_at" not in cols:
        cur.execute("ALTER TABLE auto_orders ADD COLUMN giveup_at TEXT")
        print("  [已新增 giveup_at 列]")


def main():
    con = sqlite3.connect(DB); con.row_factory = sqlite3.Row; cur = con.cursor()
    ensure_column(cur); con.commit()

    # 2026-08-21 修:原来只查 notified_fill=0。而下面一见到成交就置 notified_fill=1,
    # 于是部分成交的单从此再不复查 —— 后来成交满了,库里那个数还停在第一次看到的量。
    # 实测 185 笔可比交易中 25 笔被低估,合计少记 $174.97,单向偏差。
    # 改为:未通知过的、或"已通知但尚未成交满"的,都继续查;通知只在成交量增加时发。
    rows = cur.execute(
        "SELECT * FROM auto_orders WHERE giveup_at IS NULL "
        "AND order_id IS NOT NULL AND order_id!='' "
        "AND (notified_fill=0 OR COALESCE(filled,0) < size*0.99)").fetchall()
    if not rows:
        con.close(); print("无待检查订单"); return

    now = dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(days=GIVEUP_DAYS)
    client = build_client()
    newly, failed, gaveup, backfilled = [], 0, 0, []

    for r in rows:
        oid = r["order_id"]
        try:
            o = client.get_order(oid)
            matched = float(o.get("size_matched") or 0)
        except Exception:
            failed += 1
            # 老单查不到 = 已过期/失效,永久放弃,别再每 30 分钟敲一次
            placed = r["placed_at"]
            old = False
            if placed:
                try:
                    p = dt.datetime.fromisoformat(str(placed).replace("Z", "+00:00"))
                    if p.tzinfo is None:
                        p = p.replace(tzinfo=dt.timezone.utc)
                    old = p < cutoff
                except Exception:
                    old = True     # 时间戳都解析不了的老数据,一并放弃
            if old:
                cur.execute("UPDATE auto_orders SET giveup_at=? WHERE order_id=?",
                            (now.isoformat(timespec="seconds"), oid))
                gaveup += 1
            continue

        prev = float(r["filled"] or 0)
        if matched > 0 and matched > prev + 1e-9:
            # ★ 按 order_id 更新(原来用 token_id,同 token 多单会连坐)
            cur.execute("UPDATE auto_orders SET filled=?,notified_fill=1,status=? WHERE order_id=?",
                        (matched, "FILLED" if matched >= r["size"] * 0.99 else "PARTIAL", oid))
            pct = matched / r["size"] * 100 if r["size"] else 0
            # 只在"新增成交"时通知;补记历史遗漏(prev>0)时不再打扰
            if prev <= 0:
                newly.append("%s 成交 %.1f/%.1f 份(%.0f%%) @ %.3f" % (
                    r["asset"], matched, r["size"], pct, r["limit_price"]))
            else:
                backfilled.append("%s %.1f -> %.1f 份" % (r["asset"], prev, matched))

    con.commit()
    left = cur.execute("SELECT COUNT(*) FROM auto_orders WHERE notified_fill=0 "
                       "AND giveup_at IS NULL AND order_id IS NOT NULL AND order_id!=''").fetchone()[0]
    con.close()

    print("检查 %d 笔 | 新成交 %d | 补记成交 %d | 查询失败 %d | 放弃死单 %d | 池中剩余 %d"
          % (len(rows), len(newly), len(backfilled), failed, gaveup, left))
    for b in backfilled[:8]:
        print("   [补记] %s" % b)

    if newly:
        from telegram_push import send
        msg = "✅ 成交通知 %d 笔:\n" % len(newly) + "\n".join("• " + s for s in newly)
        send(msg); print("已推送成交通知:", len(newly))


if __name__ == "__main__":
    main()
