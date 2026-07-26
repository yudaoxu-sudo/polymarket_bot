#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auto_trade.py — Polymarket CLOB 自动下单 (A方案: 照推送挂maker限价单)
- 默认 dry-run (只打印计划, 不下单)
- --execute 才真实下单
- 凭证从 .clob_creds 读 (权限600)
- A方案: limit=min(db_price, ask)按tick对齐, size=bet_amount/limit, 无drift/spread/熔断
"""
import argparse, json, sqlite3, sys, datetime

DB = "/root/polymarket_data/shadow_book.db"
CREDS = "/root/polymarket_bot/.clob_creds"
HOST = "https://clob.polymarket.com"
MIN_ORDER_USD = 5.0
TICK_BUMP_ENABLED = True  # 窄spread(0.01<=s<0.05)让1tick实验, 一键关
MAX_SPREAD_REAL = 0.20  # spread门: 实时spread>=此值不下真实单(影子照记), 设 99 即关闭


def load_creds():
    with open(CREDS) as f:
        return json.load(f)


def build_client(cr):
    from py_clob_client_v2.client import ClobClient
    from py_clob_client_v2 import ApiCreds
    return ClobClient(
        host=HOST, chain_id=137, key=cr["private_key"],
        creds=ApiCreds(api_key=cr["api_key"], api_secret=cr["api_secret"],
                       api_passphrase=cr["api_passphrase"]),
        signature_type=cr["signature_type"], funder=cr["funder"],
    )


def load_latest_approved():
    con = sqlite3.connect(DB); con.row_factory = sqlite3.Row
    cur = con.cursor()
    cur.execute("SELECT MAX(run_timestamp) FROM candidates")
    latest = cur.fetchone()[0]
    cur.execute("""SELECT id,run_timestamp,sport,event_title,asset,token_id,price,
                   bet_amount,p_calibrated,ev,edge,tier,slug FROM candidates
                   WHERE run_timestamp=? AND status=\"APPROVED\" AND sport!=\"SOCCER\"
                   AND token_id IS NOT NULL AND token_id!=\"\" ORDER BY id""", (latest,))
    rows = cur.fetchall(); con.close()
    return latest, rows


def build_plans(client, rows):
    plans, skips, seen = [], [], set()
    for row in rows:
        token = str(row["token_id"])
        if token in seen:
            skips.append((row, "duplicate token")); continue
        seen.add(token)
        amount = float(row["bet_amount"] or 0)
        if amount < MIN_ORDER_USD:
            skips.append((row, f"amount ${amount:.2f} < min ${MIN_ORDER_USD}")); continue
        db_price = float(row["price"])
        try:
            ask = float(client.get_price(token, "SELL")["price"])
            bid = float(client.get_price(token, "BUY")["price"])
            tick = float(client.get_tick_size(token))
            spread = ask - bid
        except Exception as e:
            skips.append((row, f"no book: {type(e).__name__}")); continue
        if spread >= MAX_SPREAD_REAL:
            skips.append((row, "WIDE_SPREAD spread=%.3f>=%.2f tier=%s" % (spread, MAX_SPREAD_REAL, row["tier"])))
            continue
        # A方案: maker限价 = min(推送价, ask), tick对齐
        limit = min(db_price, ask)
        if tick > 0:
            limit = round(limit / tick) * tick
            if limit > ask:
                limit = int(ask / tick) * tick
            limit = round(limit, 6)
        if TICK_BUMP_ENABLED and 0.01 <= spread < 0.05 and tick > 0:
            bumped = round(limit + tick, 6)
            if bumped <= ask:
                print("[TICK_BUMP] %s spread=%.3f limit %.3f->%.3f (ask=%.3f)" % (token, spread, limit, bumped, ask))
                limit = bumped
        if limit <= 0:
            skips.append((row, "invalid limit")); continue
        size = round(amount / limit, 2)
        plans.append({"row": row, "token": token, "limit": limit, "size": size,
                      "ask": ask, "tick": tick, "amount": amount})
    return plans, skips


def place_order(client, plan):
    from py_clob_client_v2 import OrderArgs, OrderType, PartialCreateOrderOptions, Side
    args = OrderArgs(token_id=plan["token"], price=plan["limit"],
                     size=plan["size"], side=Side.BUY)
    return client.create_and_post_order(
        order_args=args,
        options=PartialCreateOrderOptions(tick_size=str(plan["tick"])),
        order_type=OrderType.GTC)


def already_ordered(token):
    con = sqlite3.connect(DB)
    r = con.execute("SELECT 1 FROM auto_orders WHERE token_id=?", (str(token),)).fetchone()
    con.close()
    return r is not None


def record_order(plan, order_id, status):
    r = plan["row"]
    con = sqlite3.connect(DB)
    con.execute("INSERT OR IGNORE INTO auto_orders "
        "(token_id,candidate_id,event_title,asset,limit_price,size,amount,order_id,placed_at,status) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (plan["token"], r["id"], r["event_title"], r["asset"],
         plan["limit"], plan["size"], plan["amount"], str(order_id),
         datetime.datetime.now().isoformat(), status))
    con.commit(); con.close()


def notify(text):
    sys.path.insert(0, "/root/polymarket_bot")
    try:
        from telegram_push import send
        send(text)
    except Exception as e:
        print("   (\u901a\u77e5\u53d1\u9001\u5931\u8d25: %s)" % e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true", help="真实下单(默认dry-run)")
    args = ap.parse_args()
    mode = "EXECUTE 真实下单" if args.execute else "DRY-RUN 只计划不下单"
    print(f"=== AUTO TRADE [{mode}] {datetime.datetime.now():%Y-%m-%d %H:%M} ===")

    cr = load_creds()
    client = build_client(cr)
    latest, rows = load_latest_approved()
    print("latest_run: %s" % latest)
    print("approved rows: %d" % len(rows))
    plans, skips = build_plans(client, rows)
    print("plans: %d | skips: %d" % (len(plans), len(skips)))
    print("execute: %s" % ("true" if args.execute else "false"))

    placed_summary = []  # 本轮成功下单的摘要(用于推送)
    for i, p in enumerate(plans, 1):
        r = p["row"]
        asset = r["asset"]; sport = r["sport"]; tier = r["tier"]
        ev_title = r["event_title"][:34]; dbp = float(r["price"]); ev = float(r["ev"])
        print("\n#%d %s | %s/%s | %s" % (i, asset, sport, tier, ev_title))
        print("   db_price=%.3f ask=%.3f -> limit=%.3f" % (dbp, p["ask"], p["limit"]))
        print("   BUY size=%s @ %.3f = $%.2f | ev=%+.3f" % (p["size"], p["limit"], p["amount"], ev))
        # 去重: 下过永不重下
        if already_ordered(p["token"]):
            print("   (\u5df2\u4e0b\u8fc7\u6b64\u6807\u7684, \u8df3\u8fc7\u4e0d\u91cd\u590d)")
            continue
        if args.execute:
            try:
                resp = place_order(client, p)
                oid = ""
                try:
                    oid = resp.get("orderID") or resp.get("orderId") or resp.get("id") or str(resp)
                except Exception:
                    oid = str(resp)
                print("   >>> \u5df2\u63d0\u4ea4: %s" % resp)
                record_order(p, oid, "PLACED")
                placed_summary.append("%s @ %.3f $%.2f" % (asset, p["limit"], p["amount"]))
            except Exception as e:
                print("   >>> \u4e0b\u5355\u5931\u8d25: %s: %s" % (type(e).__name__, e))
        else:
            print("   (dry-run, \u672a\u63d0\u4ea4)")

    # 下单通知: 本轮下了哪些单
    if args.execute and placed_summary:
        msg = "\U0001f3af \u672c\u8f6e\u5df2\u4e0b\u5355 %d \u4e2a:\n" % len(placed_summary)
        msg += "\n".join("\u2022 " + s for s in placed_summary)
        notify(msg)
        print("\n\u2713 \u5df2\u63a8\u9001\u4e0b\u5355\u901a\u77e5")

    if skips:
        print("\n=== SKIPS ===")
        for r, why in skips:
            print("- %s: %s" % (r["asset"], why))
    if not args.execute:
        print("\n[DRY-RUN] 加 --execute 才真实下单")


if __name__ == "__main__":
    main()
