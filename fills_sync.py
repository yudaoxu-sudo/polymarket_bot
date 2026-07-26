#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""real_fills 自动同步 v2 (2026-07-26 修复版)
修复: 1) closed-positions limit 100->50 (上游 07-24 起新上限, 超出恒 400)
      2) 翻页阈值与 limit 联动
      3) 只进不退: 上游缺数时绝不降级/抹除已有 filled
      4) ADDR 从 .clob_creds 读 funder, 不再硬编码
不变: 只读 candidates + 公开接口, 只写 real_fills; engine/prod/exp 永不读此表。
用法: fills_sync.py [--dry-run]   dry-run 只打印将发生的变化, 不写库。"""
import sqlite3, json, urllib.request, urllib.parse, datetime, sys

DB = "/root/polymarket_data/shadow_book.db"
ADDR = json.load(open("/root/polymarket_bot/.clob_creds"))["funder"]
UA = {"User-Agent": "Mozilla/5.0"}
LIMIT = 50
DRY = "--dry-run" in sys.argv

def gj(u):
    return json.load(urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=25))

def pull(path):
    out, off, ok = [], 0, True
    while True:
        u = "https://data-api.polymarket.com/" + path + "?" + urllib.parse.urlencode(
            {"user": ADDR, "limit": LIMIT, "offset": off})
        try:
            d = gj(u)
        except Exception as e:
            print("[fills_sync] %s 拉取出错(offset=%d): %s" % (path, off, e))
            ok = False
            break
        if not d: break
        out.extend(d)
        if len(d) < LIMIT: break
        off += LIMIT
    return out, ok

def main():
    db = sqlite3.connect(DB); c = db.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS real_fills(
        candidate_id INTEGER PRIMARY KEY,
        run_timestamp TEXT, sport TEXT, event_title TEXT, asset TEXT, tier TEXT,
        recommended_price REAL, recommended_stake REAL, liquidity REAL, spread REAL,
        filled_amount REAL, avg_fill_price REAL, fill_rate REAL,
        order_status TEXT, settle_status TEXT, real_pnl REAL, synced_at TEXT)""")
    db.commit()
    cp, cp_ok = pull("closed-positions")
    ps, ps_ok = pull("positions")
    fill_map = {}
    for x in cp:
        a = str(x.get("asset")); tb = x.get("totalBought", 0) or 0; av = x.get("avgPrice") or 0
        fill_map[a] = (tb * av, av)
    for p in ps:
        a = str(p.get("asset"))
        if a not in fill_map:
            fill_map[a] = (p.get("initialValue", 0) or 0, p.get("avgPrice"))
    old = {}
    for cid, f, av, ss in c.execute("SELECT candidate_id, filled_amount, avg_fill_price, settle_status FROM real_fills"):
        old[cid] = (f or 0.0, av, ss)
    c.execute("""SELECT id,run_timestamp,sport,event_title,asset,token_id,price,bet_amount,
                 tier,liquidity,spread,slug,outcome FROM candidates WHERE status='APPROVED'""")
    rows = c.fetchall()
    now = datetime.datetime.now().isoformat()
    n = up = prot = 0
    trans = {}
    for cid, rt, sport, ev, asset, tk, pr, bet, tier, liq, spread, slug, sysout in rows:
        tk = str(tk); rec = bet or 0
        api_f, api_av = fill_map.get(tk, (0.0, None))
        old_f, old_av, old_ss = old.get(cid, (0.0, None, None))
        if api_f >= old_f - 1e-9:
            filled = api_f
            avg = api_av if api_f > 0 else old_av
            if api_f > old_f + 1e-9: up += 1
        else:
            filled, avg = old_f, old_av
            prot += 1
        ostatus = "filled" if (filled >= rec * 0.97 and filled > 0) else ("partial" if filled > 0 else "unfilled")
        fr = (filled / rec) if rec else 0
        so = (sysout or "PENDING").upper()
        if so == "WIN" and filled > 0 and avg: rp = filled / avg - filled; ss = "win"
        elif so == "LOSS" and filled > 0:      rp = -filled;              ss = "loss"
        elif so == "REFUND" and filled > 0:    rp = 0.0;                  ss = "refund"
        else:                                  rp = None;                 ss = "pending"
        if ss != (old_ss or "新行"):
            k = "%s->%s" % (old_ss or "新行", ss); trans[k] = trans.get(k, 0) + 1
        if not DRY:
            c.execute("INSERT OR REPLACE INTO real_fills VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, rt, sport, ev, asset, tier, pr, rec, liq, spread, filled, avg, fr, ostatus, ss, rp, now))
        n += 1
    tag = "DRY-RUN 未写库" if DRY else "已同步"
    if not DRY: db.commit()
    print("[fills_sync] %s %s %d 条 | filled增大 %d | 降级拦截(只进不退) %d | 上游: closed=%s(%d条) pos=%s(%d条)"
          % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), tag, n, up, prot, cp_ok, len(cp), ps_ok, len(ps)))
    if trans:
        print("[fills_sync] settle 变化: %s" % ", ".join("%s:%d" % kv for kv in sorted(trans.items())))
    db.close()

if __name__ == "__main__": main()
