#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sqlite3
DB = "/root/polymarket_data/shadow_book.db"
def winflag(o): return str(o).strip().upper() == "WIN"
def fetch_settled():
    con = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    rows = con.execute("""SELECT ao.token_id, ao.limit_price, ao.size, ao.filled, ao.placed_at,
        ao.status, cand.outcome, cand.tier, cand.liquidity, cand.sport
        FROM auto_orders ao LEFT JOIN candidates cand ON ao.candidate_id = cand.id
        WHERE ao.status IN ('FILLED','PARTIAL') AND cand.outcome IN ('WIN','LOSS')""").fetchall()
    con.close(); return rows
def pnl_of(r):
    lp, size, filled, oc = r[1], r[2], r[3], r[6]
    shares = filled if filled else size
    try: shares = float(shares)
    except: shares = float(size) if size else 0.0
    if lp is None: return 0.0, 0.0
    cost = shares * float(lp); payout = shares if winflag(oc) else 0.0
    return cost, payout - cost
def summarize(rows, label):
    n = len(rows)
    if n == 0: print("  [%s] 0 单" % label); return
    w = sum(1 for r in rows if winflag(r[6]))
    tc = tp = 0.0
    for r in rows:
        c, p = pnl_of(r); tc += c; tp += p
    roi = (tp/tc*100) if tc else 0
    warn = "  <30样本-仅参考" if n < 30 else ""
    print("  [%-16s] %3d单 胜%3d(%2.0f%%) 成本$%7.2f 盈亏$%+8.2f ROI%+6.1f%%%s" % (label,n,w,w/n*100,tc,tp,roi,warn))
def dedup(rows):
    best = {}
    for r in rows:
        tk = r[0]
        if tk not in best or (r[4] or "") < (best[tk][4] or ""): best[tk] = r
    return list(best.values())
def main():
    rows = fetch_settled()
    print("="*64); print("真实成交账本审计 (FILLED+PARTIAL, 已结算)"); print("="*64)
    print("\n--- 整体 (raw 行 vs dedup token) ---")
    summarize(rows,"raw 全部"); summarize(dedup(rows),"dedup token")
    dd = dedup(rows)
    print("\n--- 按档位 (dedup) ---")
    for t in ("deep","mid","stable"): summarize([r for r in dd if r[7]==t], t)
    buckets=[(0,500,"<500"),(500,2000,"500-2k"),(2000,5000,"2k-5k"),(5000,15000,"5k-15k"),(15000,9e9,">15k")]
    print("\n--- 按流动性桶 (dedup) ---")
    for lo,hi,lb in buckets: summarize([r for r in dd if r[8] is not None and lo<=r[8]<hi],"liq "+lb)
    con=sqlite3.connect("file:%s?mode=ro"%DB,uri=True)
    allo=con.execute("""SELECT ao.status,cand.liquidity FROM auto_orders ao
        LEFT JOIN candidates cand ON ao.candidate_id=cand.id
        WHERE ao.status IN ('PLACED','FILLED','PARTIAL')""").fetchall()
    con.close()
    print("\n--- Fill Rate (含未结算) ---")
    tot=len(allo); fp=sum(1 for s,_ in allo if s in("FILLED","PARTIAL"))
    print("  整体: %d 单, 成交 %d, Fill Rate %.0f%%"%(tot,fp,(fp/tot*100 if tot else 0)))
    for lo,hi,lb in buckets:
        sub=[s for s,liq in allo if liq is not None and lo<=liq<hi]
        n=len(sub); f=sum(1 for s in sub if s in("FILLED","PARTIAL"))
        print("  liq %-8s: %3d单 成交率 %3.0f%%"%(lb,n,(f/n*100 if n else 0)))
    print("\n注: ROI为真实成交口径(filled*limit), 低于影子理论值正常。<30分组仅观察。")
if __name__=="__main__": main()
