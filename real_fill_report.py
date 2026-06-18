#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Real Fill 报告 — 官方真实成交策略报告(只读)。
口径: 成交真实 | 赢输=系统结算(非链上审计PnL)
DEDUP key = candidates.token_id。2026-06-16: 修复 asset 误去重; refund 独立计数; 加样本门槛表 + 影子vs真实兑现率表。"""
import sqlite3
DB="/root/polymarket_data/shadow_book.db"

DEDUP_SUB = """
  SELECT cand.token_id tk,
         MAX(rf.filled_amount) filled_amount, MAX(rf.recommended_stake) recommended_stake,
         MAX(rf.real_pnl) real_pnl, MAX(rf.liquidity) liquidity, MAX(rf.spread) spread,
         MAX(rf.sport) sport, MAX(rf.tier) tier,
         MAX(CASE WHEN rf.settle_status IN('win','loss','refund') THEN 1 ELSE 0 END) settled,
         MAX(CASE WHEN rf.settle_status='win' THEN 1 ELSE 0 END) iswin,
         MAX(CASE WHEN rf.settle_status='loss' THEN 1 ELSE 0 END) isloss,
         MAX(CASE WHEN rf.settle_status='refund' THEN 1 ELSE 0 END) isref
  FROM real_fills rf LEFT JOIN candidates cand ON rf.candidate_id=cand.id
  WHERE cand.token_id IS NOT NULL AND cand.token_id!='' GROUP BY cand.token_id
"""
RAW_SUB = """
  SELECT rf.filled_amount, rf.recommended_stake, rf.real_pnl,
         CASE WHEN rf.settle_status IN('win','loss','refund') THEN 1 ELSE 0 END settled
  FROM real_fills rf
"""

def _metrics(c, where=""):
    w=(" WHERE "+where) if where else ""
    c.execute(f"SELECT SUM(filled_amount),SUM(recommended_stake) FROM ({DEDUP_SUB}) t{w}")
    f,rc=c.fetchone(); f=f or 0; rc=rc or 0
    w2=w+(" AND " if w else " WHERE ")+"settled=1 AND filled_amount>0"
    c.execute(f"SELECT COUNT(*),SUM(filled_amount),SUM(real_pnl),SUM(iswin),SUM(isloss),SUM(isref) FROM ({DEDUP_SUB}) t{w2}")
    n,sf,sp,win,los,ref=c.fetchone()
    n=n or 0; sf=sf or 0; sp=sp or 0; win=win or 0; los=los or 0; ref=ref or 0
    return n,(100*f/rc if rc else 0),(100*sp/sf if sf else 0),win,los,ref,f,rc

def _shadow_roi(c, where):
    # 影子单位ROI: 用 candidates.outcome + price 现算(与真实同算法,可对比)
    c.execute(f"""SELECT COUNT(*),
      SUM(CASE WHEN outcome='WIN' THEN (1-price) ELSE -price END), SUM(price)
      FROM candidates WHERE status='APPROVED' AND outcome IN('WIN','LOSS') AND {where}""")
    n,pnl,cost=c.fetchone(); n=n or 0; pnl=pnl or 0; cost=cost or 1
    return n,(100*pnl/cost if cost else 0)

def _line(label,c,where):
    n,fill,roi,win,los,ref,f,rc=_metrics(c,where)
    if n==0 and rc==0: return f"  {label:<10} 无数据"
    note="" if n>=30 else "  <30仅参考"
    rs=f"{roi:+.0f}%" if n>0 else "(未结算)"
    rr=f" {ref}退" if ref else ""
    return f"  {label:<10} Fill{fill:>4.0f}%  ROI {rs:>7}  ({n}单 {win}胜{los}负{rr}{note})"

def build():
    db=sqlite3.connect("file:%s?mode=ro"%DB,uri=True); c=db.cursor()
    L=["📊 Real Fill 报告 (主视角: DEDUP 按 token_id 去重)",
       "口径: 成交真实 | 赢输=系统结算(非链上审计PnL)",""]

    n,fill,roi,win,los,ref,f,rc=_metrics(c)
    note="" if n>=30 else "  ⚠️<30仅参考"
    rr=f" {ref}退" if ref else " 0退"
    L.append("═══ 整体三指标 (DEDUP token_id) ═══")
    L.append(f"Fill Rate    : {fill:.0f}%")
    L.append(f"Real Fill ROI: {roi:+.0f}%  ({n}单 {win}胜{los}负{rr}{note})")
    c.execute(f"SELECT COUNT(*),SUM(filled_amount),SUM(recommended_stake),SUM(real_pnl) FROM ({RAW_SUB}) t WHERE settled=1 AND filled_amount>0")
    rn,rf_,rrc,rsp=c.fetchone()
    c.execute(f"SELECT SUM(filled_amount),SUM(recommended_stake) FROM ({RAW_SUB}) t")
    raf,rarc=c.fetchone()
    rawfill=(100*(raf or 0)/(rarc or 1)); rawroi=(100*(rsp or 0)/(rf_ or 1))
    L.append(f"(RAW对照: Fill {rawfill:.0f}% ROI {rawroi:+.0f}% {rn or 0}单 — 含重复,不作准)")
    L.append("")

    L.append("═══ 按 sport 拆 (DEDUP) ═══")
    for s in ('TENNIS','NBA','SOCCER'): L.append(_line(s,c,f"sport='{s}'"))
    L.append("")
    L.append("═══ 按 tier 拆 (DEDUP) ═══")
    for t in ('deep','mid','stable'): L.append(_line(t,c,f"tier='{t}'"))
    L.append("")

    # 样本门槛表
    L.append("═══ 真实成交样本门槛 (>=30 才可进策略复核) ═══")
    rows=[("TENNIS","sport='TENNIS'"),("NBA","sport='NBA'"),("SOCCER","sport='SOCCER'"),
          ("deep","tier='deep'"),("mid","tier='mid'"),("stable","tier='stable'")]
    for lb,wh in rows:
        nn=_metrics(c,wh)[0]
        L.append(f"  {lb:<8} n={nn:<3} {'✅可复核' if nn>=30 else '⚠️不足-冻结'}")
    L.append("")

    # 影子 vs 真实兑现率表
    L.append("═══ 影子 vs 真实兑现率 (同算法单位ROI对比) ═══")
    L.append("  分组      Shadow   Real    Fill   n   差值")
    for lb,wh in [("TENNIS","sport='TENNIS'"),("NBA","sport='NBA'"),
                  ("deep","tier='deep'"),("mid","tier='mid'"),("stable","tier='stable'")]:
        sn,sroi=_shadow_roi(c,wh)
        rn2,rfill2,rroi2,*_=_metrics(c,wh)
        if rn2==0:
            L.append(f"  {lb:<8} {sroi:+5.0f}%   未成交   {rfill2:.0f}%  0   -")
        else:
            L.append(f"  {lb:<8} {sroi:+5.0f}%  {rroi2:+5.0f}%  {rfill2:3.0f}%  {rn2:<3} {rroi2-sroi:+.0f}%")
    L.append("")

    L.append("═══ 按 spread 拆 (DEDUP, 仅观察不过滤) ═══")
    for lo,hi,lb in [(0,0.05,'<0.05'),(0.05,0.10,'0.05-0.10'),(0.10,0.20,'0.10-0.20'),
                     (0.20,0.40,'0.20-0.40'),(0.40,9e9,'>0.40')]:
        cond=f"spread>={lo} AND spread<{hi}"
        c.execute(f"SELECT SUM(recommended_stake),SUM(filled_amount) FROM ({DEDUP_SUB}) t WHERE {cond}")
        stake,filled=c.fetchone(); stake=stake or 0; filled=filled or 0
        n2,fill2,roi2,*_=_metrics(c,cond)
        rs=f"{roi2:+.0f}%" if n2>0 else "-"
        L.append(f"  spread {lb:11} 推荐${stake:>6.1f} 成交${filled:>6.1f} Fill{fill2:>4.0f}% ROI{rs:>6} (n={n2})")
    L.append("\n注: refund 独立计数不算负。<30分组仅观察。spread块不做过滤。影子vs真实用同一单位ROI算法对比。")
    db.close()
    return "\n".join(L)

if __name__=="__main__":
    print(build())
