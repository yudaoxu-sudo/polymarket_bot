#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Real Fill 报告 — 只读 real_fills。
口径声明: 成交量/成交价=Polymarket真实数据; 赢输=系统结算口径(candidates.outcome),非链上审计PnL。
主视角=DEDUP(按token去重,同一比赛多次推送只计一次真实持仓); 附RAW对照。"""
import sqlite3
DB="/root/polymarket_data/shadow_book.db"

def _m(c, dedup):
    if dedup:
        base="""FROM (SELECT asset, MAX(filled_amount) filled_amount, MAX(recommended_stake) recommended_stake,
                MAX(real_pnl) real_pnl, MAX(liquidity) liquidity,
                MAX(CASE WHEN settle_status IN(\"win\",\"loss\",\"refund\") THEN 1 ELSE 0 END) settled,
                MAX(CASE WHEN settle_status=\"win\" THEN 1 ELSE 0 END) iswin
                FROM real_fills GROUP BY asset)"""
    else:
        base="""FROM (SELECT filled_amount, recommended_stake, real_pnl, liquidity,
                CASE WHEN settle_status IN(\"win\",\"loss\",\"refund\") THEN 1 ELSE 0 END settled,
                CASE WHEN settle_status=\"win\" THEN 1 ELSE 0 END iswin FROM real_fills)"""
    c.execute(f"SELECT SUM(filled_amount),SUM(recommended_stake) {base}")
    f,rc=c.fetchone(); f=f or 0; rc=rc or 1
    c.execute(f"SELECT COUNT(*),SUM(filled_amount),SUM(real_pnl),SUM(iswin) {base} WHERE settled=1 AND filled_amount>0")
    n,sf,sp,w=c.fetchone(); n=n or 0; sf=sf or 1; sp=sp or 0; w=w or 0
    return f,rc,n,sf,sp,w,base

def build():
    db=sqlite3.connect(DB);c=db.cursor()
    L=["📊 Real Fill 报告 (主视角: DEDUP 按token去重)",
       "口径: 成交真实 | 赢输=系统结算(非链上审计PnL)",""]
    f,rc,n,sf,sp,w,base=_m(c,True)
    note="" if n>=30 else "  ⚠️<30仅参考"
    L.append("═══ 整体三指标 (DEDUP) ═══")
    L.append(f"Fill Rate    : {100*f/rc:.0f}%")
    L.append(f"Real Fill ROI: {100*sp/sf:+.0f}%  ({n}单 {w}胜{n-w}负{note})")
    rf,rrc,rn,rsf,rsp,rw,_=_m(c,False)
    L.append(f"(RAW对照: Fill {100*rf/rrc:.0f}% ROI {100*rsp/rsf:+.0f}% {rn}单 — 含重复,不作准)")
    L.append("")
    L.append("═══ 按流动性分档 (DEDUP, 口径3) ═══")
    for label,lo,hi in [("厚池>=10k",10000,9e18),("中池3-10k",3000,10000),("薄池<3k",0,3000)]:
        c.execute(f"SELECT SUM(filled_amount),SUM(recommended_stake) {base} WHERE liquidity>=? AND liquidity<?",(lo,hi))
        ff,rr=c.fetchone(); ff=ff or 0; rr=rr or 0
        c.execute(f"SELECT COUNT(*),SUM(filled_amount),SUM(real_pnl) {base} WHERE settled=1 AND filled_amount>0 AND liquidity>=? AND liquidity<?",(lo,hi))
        cn,csf,csp=c.fetchone(); cn=cn or 0
        fr=f"{100*ff/rr:.0f}%" if rr else "-"
        roi=(f"{100*(csp or 0)/(csf or 1):+.0f}%" if cn>=30 else (f"{100*(csp or 0)/(csf or 1):+.0f}%(n={cn}噪声)" if cn>0 else "样本不足"))
        L.append(f"  {label:<11} Fill{fr:>5}  ROI {roi}")
    c.execute("SELECT COUNT(DISTINCT asset) FROM real_fills WHERE liquidity IS NULL AND settle_status IN(\"win\",\"loss\",\"refund\") AND filled_amount>0")
    nn=c.fetchone()[0] or 0
    if nn: L.append(f"  (另{nn}个早期无流动性token未入分档)")
    L.append("\n注: 薄/中池样本少属正常(兑现率低),靠时间累积")
    db.close()
    return "\n".join(L)

if __name__=="__main__":
    print(build())
