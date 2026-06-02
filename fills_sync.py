#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""real_fills 自动同步: 只读 candidates + 只读公开 Polymarket 接口, 只写独立表 real_fills。
   engine/prod/exp 永不读此表。赢输口径=candidates.outcome(路线甲)。"""
import sqlite3, json, urllib.request, urllib.parse, datetime
ADDR="0xBF79CE139C837Cd34C492c5986491104ad7F97cA"
UA={"User-Agent":"Mozilla/5.0"}
DB="/root/polymarket_data/shadow_book.db"
def gj(u): return json.load(urllib.request.urlopen(urllib.request.Request(u,headers=UA),timeout=25))
def pull(path):
    out,off=[],0
    while True:
        u=f"https://data-api.polymarket.com/{path}?"+urllib.parse.urlencode({"user":ADDR,"limit":100,"offset":off})
        try: d=gj(u)
        except Exception as e:
            print(f"[fills_sync] {path} 拉取出错: {e}"); break
        if not d: break
        out.extend(d)
        if len(d)<100: break
        off+=100
    return out

def main():
    db=sqlite3.connect(DB);c=db.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS real_fills(
        candidate_id INTEGER PRIMARY KEY,
        run_timestamp TEXT, sport TEXT, event_title TEXT, asset TEXT, tier TEXT,
        recommended_price REAL, recommended_stake REAL, liquidity REAL, spread REAL,
        filled_amount REAL, avg_fill_price REAL, fill_rate REAL,
        order_status TEXT, settle_status TEXT, real_pnl REAL, synced_at TEXT)""")
    db.commit()
    fill_map={}
    for x in pull("closed-positions"):
        a=str(x.get("asset")); tb=x.get("totalBought",0)or 0; av=x.get("avgPrice")or 0
        fill_map[a]=(tb*av, av)
    for p in pull("positions"):
        a=str(p.get("asset"))
        if a not in fill_map:
            fill_map[a]=(p.get("initialValue",0)or 0, p.get("avgPrice"))
    c.execute("""SELECT id,run_timestamp,sport,event_title,asset,token_id,price,bet_amount,
                 tier,liquidity,spread,slug,outcome FROM candidates WHERE status=\"APPROVED\"""")
    n=0
    for cid,rt,sport,ev,asset,tk,pr,bet,tier,liq,spread,slug,sysout in c.fetchall():
        tk=str(tk); rec=bet or 0
        filled,avg=fill_map.get(tk,(0.0,None))
        ostatus="filled" if (filled>=rec*0.97 and filled>0) else ("partial" if filled>0 else "unfilled")
        fr=(filled/rec) if rec else 0
        so=(sysout or "PENDING").upper()
        if so=="WIN" and filled>0 and avg: rp=filled/avg-filled; ss="win"
        elif so=="LOSS" and filled>0:      rp=-filled;            ss="loss"
        elif so=="REFUND" and filled>0:    rp=0.0;                ss="refund"
        else:                              rp=None;               ss="pending"
        c.execute("INSERT OR REPLACE INTO real_fills VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid,rt,sport,ev,asset,tier,pr,rec,liq,spread,filled,avg,fr,ostatus,ss,rp,
             datetime.datetime.now().isoformat()))
        n+=1
    db.commit(); db.close()
    print(f"[fills_sync] {datetime.datetime.now():%Y-%m-%d %H:%M} 已同步 {n} 条")

if __name__=="__main__": main()
