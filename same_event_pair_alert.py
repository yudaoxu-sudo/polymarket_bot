#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同场双边挂单提醒(只读+通知,不碰挂单)。
逻辑: open orders -> asset_id关联candidates拿event_title -> 同event两边都未成交 -> 🚨提醒一次。
提醒过的组(event_title)记入 .pair_alerted 不重复提醒。"""
import json, sqlite3, sys, os
sys.path.insert(0,"/root/polymarket_bot")
from collections import defaultdict
CREDS="/root/polymarket_bot/.clob_creds"
ALERTED="/root/polymarket_bot/.pair_alerted"  # 已提醒过的event_title, 每行一个

def load_alerted():
    if not os.path.exists(ALERTED): return set()
    return set(l.strip() for l in open(ALERTED) if l.strip())

def save_alerted(s):
    with open(ALERTED,"w") as f:
        f.write("\n".join(sorted(s)))

def main():
    cr=json.load(open(CREDS))
    from py_clob_client_v2.client import ClobClient
    from py_clob_client_v2 import ApiCreds
    c=ClobClient(host="https://clob.polymarket.com", chain_id=137, key=cr["private_key"],
        creds=ApiCreds(api_key=cr["api_key"],api_secret=cr["api_secret"],api_passphrase=cr["api_passphrase"]),
        signature_type=cr["signature_type"], funder=cr["funder"])
    oo=c.get_open_orders()
    if not oo:
        print("无挂单"); return
    db=sqlite3.connect("/root/polymarket_data/shadow_book.db");db.row_factory=sqlite3.Row
    by_event=defaultdict(list)
    for o in oo:
        # 只看未成交的(size_matched=0)
        if float(o.get("size_matched") or 0) > 0:
            continue
        r=db.execute("SELECT event_title,start_time FROM candidates WHERE token_id=? ORDER BY run_timestamp DESC LIMIT 1",(o["asset_id"],)).fetchone()
        if r:
            by_event[r["event_title"]].append({"outcome":o["outcome"],"price":o["price"],
                "size":o["original_size"],"start":r["start_time"]})
    db.close()

    # 找同event >=2个未成交挂单 = 双边都挂着
    alerted=load_alerted()
    new_pairs=[]
    current_events=set()
    for ev,legs in by_event.items():
        if len(legs)>=2:
            current_events.add(ev)
            if ev not in alerted:  # 提醒一次
                new_pairs.append((ev,legs))

    if not new_pairs:
        print("无新的同场双边(当前双边%d组,均已提醒过)" % len(current_events))
        return

    from telegram_push import send
    for ev,legs in new_pairs:
        msg="🚨🚨🚨 同场双边挂单 🚨🚨🚨\n‼️‼️ 需要你判断 ‼️‼️\n\n*%s*\n" % ev[:50]
        for lg in legs:
            msg+="❗ %s @ %s¢ (%s股 未成交)\n" % (lg["outcome"][:24], int(float(lg["price"])*100), lg["size"])
        st=legs[0]["start"] or "?"
        msg+="\n⏰ 开赛:%s\n➡️ 去 Polymarket 看局势,决定撤不撤\n\n🚨🚨🚨🚨🚨🚨🚨🚨🚨🚨" % st
        send(msg)
        alerted.add(ev)
        print("已提醒: %s" % ev[:40])
    save_alerted(alerted)

if __name__=="__main__": main()
