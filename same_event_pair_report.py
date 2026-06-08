#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同场双边 APPROVED 只读分析报告。
判据(Codex): 按实际shares算最坏PnL, min(profit_if_A,profit_if_B)>0 才是真套利。
不下单, 不改库。"""
import sqlite3, datetime
DB="/root/polymarket_data/shadow_book.db"
DAYS=7

def main():
    since=(datetime.datetime.now()-datetime.timedelta(days=DAYS)).strftime("%Y-%m-%d")
    db=sqlite3.connect(DB);db.row_factory=sqlite3.Row;c=db.cursor()
    # 找同场(event_title)出现>=2个不同token的APPROVED
    c.execute("""SELECT event_title FROM candidates
        WHERE status="APPROVED" AND run_timestamp>=? AND token_id!=""
        GROUP BY event_title HAVING COUNT(DISTINCT token_id)>1""",(since,))
    events=[r["event_title"] for r in c.fetchall()]
    print("="*70)
    print("同场双边 APPROVED 分析 (近%d天, 自%s)"%(DAYS,since))
    print("判据: 按实际shares算最坏PnL, min>0 才是真套利(非看price和)")
    print("="*70)
    if not events:
        print("无同场双边案例"); db.close(); return

    n_arb=0; n_fake=0
    for ev in events:
        # 取该场每个token最新一条APPROVED
        c.execute("""SELECT token_id, asset, price, bet_amount, outcome, start_time,
            MAX(run_timestamp) rt FROM candidates
            WHERE event_title=? AND status="APPROVED" AND token_id!=""
            GROUP BY token_id""",(ev,))
        legs=c.fetchall()
        if len(legs)<2: continue
        # 只取前两腿(双边)
        a,b=legs[0],legs[1]
        pa,pb=float(a["price"]),float(b["price"])
        amta=float(a["bet_amount"] or 0); amtb=float(b["bet_amount"] or 0)
        sha=amta/pa if pa>0 else 0
        shb=amtb/pb if pb>0 else 0
        cost=sha*pa+shb*pb
        # A赢: A的shares按$1结算, B归零
        prof_a=sha*1.0-cost
        prof_b=shb*1.0-cost
        worst=min(prof_a,prof_b)
        is_arb = worst>0
        if is_arb: n_arb+=1
        else: n_fake+=1
        print("\n场次: %s"%ev[:50])
        print("  A: %-22s price=%.2f $%.2f -> %.1f shares (outcome=%s)"%(a["asset"][:22],pa,amta,sha,a["outcome"]))
        print("  B: %-22s price=%.2f $%.2f -> %.1f shares (outcome=%s)"%(b["asset"][:22],pb,amtb,shb,b["outcome"]))
        print("  price_A+price_B = %.2f %s"%(pa+pb, "(<1 看着像套利)" if pa+pb<1 else "(>=1)"))
        print("  实际成本 cost=$%.2f | A赢PnL=$%+.2f | B赢PnL=$%+.2f"%(cost,prof_a,prof_b))
        print("  最坏情况 min=$%+.2f -> %s"%(worst, "✅真套利(锁定正收益)" if is_arb else "❌非套利(单边会亏)"))
        # 份额是否对齐
        if abs(sha-shb)/max(sha,shb,1)>0.1:
            print("  ⚠️ 份额不等(%.0f vs %.0f), 即使price和<1也非锁定套利"%(sha,shb))
        # 开打后成交? (需auto_orders/real_fills, 这里先标注start_time)
        print("  开赛: %s"%(a["start_time"] or "?"))

    print("\n"+"="*70)
    print("汇总: 共%d组同场双边 | 真套利%d组 | 看着像实际非套利%d组"%(len(events),n_arb,n_fake))
    print("结论: price和<1 不等于套利; 必须按实际shares算min PnL")
    db.close()

if __name__=="__main__": main()
