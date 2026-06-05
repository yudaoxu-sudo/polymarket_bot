#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成交通知: 查 auto_orders 里已下的单, 对照CLOB真实成交, 新成交推送一次(不重复)。
挂cron每30分钟。成交量看 size_matched。"""
import json, sqlite3, sys
DB="/root/polymarket_data/shadow_book.db"
CREDS="/root/polymarket_bot/.clob_creds"
sys.path.insert(0,"/root/polymarket_bot")

def build_client():
    cr=json.load(open(CREDS))
    from py_clob_client_v2.client import ClobClient
    from py_clob_client_v2 import ApiCreds
    return ClobClient(host="https://clob.polymarket.com", chain_id=137,
        key=cr["private_key"],
        creds=ApiCreds(api_key=cr["api_key"],api_secret=cr["api_secret"],api_passphrase=cr["api_passphrase"]),
        signature_type=cr["signature_type"], funder=cr["funder"])

def main():
    con=sqlite3.connect(DB);con.row_factory=sqlite3.Row;cur=con.cursor()
    # 取还没通知过成交的已下单
    rows=cur.execute("SELECT * FROM auto_orders WHERE notified_fill=0 AND order_id IS NOT NULL AND order_id!=\"\"").fetchall()
    if not rows:
        con.close();print("无待检查订单");return
    client=build_client()
    newly=[]
    for r in rows:
        oid=r["order_id"]
        try:
            o=client.get_order(oid)
            matched=float(o.get("size_matched") or 0)
        except Exception as e:
            print("查单失败 %s: %s"%(oid,e));continue
        if matched>0:
            # 有成交, 记录并准备通知
            cur.execute("UPDATE auto_orders SET filled=?,notified_fill=1,status=? WHERE token_id=?",
                (matched, "FILLED" if matched>=r["size"]*0.99 else "PARTIAL", r["token_id"]))
            pct=matched/r["size"]*100 if r["size"] else 0
            newly.append("%s 成交 %.1f/%.1f 份(%.0f%%) @ %.3f"%(r["asset"],matched,r["size"],pct,r["limit_price"]))
    con.commit();con.close()
    if newly:
        from telegram_push import send
        msg="\\u2705 \\u6210\\u4ea4\\u901a\\u77e5 %d \\u7b14:\\n"%len(newly)+"\\n".join("\\u2022 "+s for s in newly)
        send(msg);print("已推送成交通知:",len(newly))
    else:
        print("本次无新成交")

if __name__=="__main__": main()
