"""
daily_report.py - 每日影子账本简报
每天 08:00 由 cron 触发，推送 Telegram
报告昨天结算情况：影子 ROI、各 Tier/Sport 表现、拦截质量
"""
import sys
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).resolve().parent))

from db_logger import _get_conn
from telegram_push import send

# 时区：北京时间
CN_TZ = timezone(timedelta(hours=8))


def _yesterday_window():
    """返回昨天北京时间 00:00 到今天 00:00 的 UTC 时间字符串"""
    now_cn = datetime.now(CN_TZ)
    today_cn = now_cn.replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday_cn = today_cn - timedelta(days=1)
    return yesterday_cn.astimezone(timezone.utc).isoformat(), today_cn.astimezone(timezone.utc).isoformat()


def _calc_pnl_per_unit(price, outcome):
    """
    每 $1 投入的盈亏（不考虑实际下注金额，只看单位收益）：
    - WIN: 赢得 (1-price)/price 美元（投 $price 拿回 $1）
    - LOSS: 亏 -1 美元
    - REFUND: 0
    - PENDING: 跳过
    """
    if outcome == "WIN":
        return (1 - price) / price if price > 0 else 0
    if outcome == "LOSS":
        return -1.0
    return 0.0


def build_report():
    start_iso, end_iso = _yesterday_window()
    yesterday_label = (datetime.now(CN_TZ) - timedelta(days=1)).strftime("%m-%d")
    
    conn = _get_conn()
    cur = conn.cursor()
    
    # 关键升级：同场比赛去重 - 用窗口函数取每个 (event_title, asset) 最近一次记录
    # 新逻辑：每个 (event_title, asset) 只要"曾经"是 APPROVED 就算 APPROVED（反映真实下单）
    # 分两步：1) 找出所有曾 APPROVED 的 (event_title, asset) 2) 其余的按最新 status
    rows_raw = cur.execute("""
        SELECT status, gate, sport, tier, price, edge, ev, fraction, outcome, asset, event_title, p_source,
               run_timestamp, id,
               MAX(CASE WHEN status='APPROVED' THEN 1 ELSE 0 END) OVER (PARTITION BY event_title, asset) as ever_approved
        FROM candidates
        WHERE settle_time IS NOT NULL
          AND settle_time >= ?
          AND settle_time < ?
    """, (start_iso, end_iso)).fetchall()
    
    # 为每个 (event_title, asset) 选择一条记录：
    # - 如果 ever_approved=1，选 status='APPROVED' 中 id 最小的那条（首次推送信息最真实）
    # - 否则选 id 最大的那条（最新状态）
    from collections import defaultdict
    groups = defaultdict(list)
    for r in rows_raw:
        key = (r[10], r[9])  # event_title, asset
        groups[key].append(r)
    
    rows = []
    for key, records in groups.items():
        ever_approved = records[0][14]
        if ever_approved:
            approved_records = [r for r in records if r[0] == 'APPROVED']
            chosen = min(approved_records, key=lambda x: x[13])
        else:
            chosen = max(records, key=lambda x: x[13])
        # 回退到原字段格式（去掉新增的 run_timestamp / id / ever_approved）
        rows.append(chosen[:12])
    
    total_in_db = cur.execute("SELECT COUNT(*) FROM candidates").fetchone()[0]
    settled_total = cur.execute("SELECT COUNT(DISTINCT event_title || '|' || asset) FROM candidates WHERE outcome != 'PENDING'").fetchone()[0]
    pending_total = cur.execute("SELECT COUNT(DISTINCT event_title || '|' || asset) FROM candidates WHERE outcome = 'PENDING'").fetchone()[0]
    
    conn.close()
    
    if not rows:
        return (
            f"📊 影子账本日报 | {yesterday_label}\n\n"
            f"昨天无新结算记录（数据还在积累中）。\n\n"
            f"📦 数据库累计（去重后）：\n"
            f"• 已结算标的：{settled_total}\n"
            f"• 待结算标的：{pending_total}\n"
            f"• 总写库次数：{total_in_db}（含同场重复抓取）"
        )
    
    # 4 大桶分类
    bucket_approved = []      # 系统推送下注
    bucket_pending_manual = []  # 赔率缺失审查列表
    bucket_rejected_g1 = []   # 价格门拦截
    bucket_rejected_g2 = []   # Edge 门拦截
    bucket_rejected_g3 = []   # EV 门拦截
    by_sport = defaultdict(list)
    by_tier = defaultdict(list)
    
    for status, gate, sport, tier, price, edge, ev, fraction, outcome, asset, event_title, p_source in rows:
        rec = {
            "status": status, "gate": gate, "sport": sport, "tier": tier,
            "price": price or 0, "edge": edge or 0, "ev": ev or 0,
            "fraction": fraction or 0, "outcome": outcome,
            "asset": asset, "event_title": event_title, "p_source": p_source,
            "pnl_unit": _calc_pnl_per_unit(price or 0, outcome)
        }
        if status == "APPROVED":
            bucket_approved.append(rec)
        elif status == "PENDING_MANUAL":
            bucket_pending_manual.append(rec)
        elif status == "REJECTED":
            if gate == "G1":
                bucket_rejected_g1.append(rec)
            elif gate == "G2":
                bucket_rejected_g2.append(rec)
            elif gate == "G3":
                bucket_rejected_g3.append(rec)
        # 只统计 APPROVED 的 sport/tier 分布（其他类别不太有意义）
        if status == "APPROVED":
            by_sport[sport].append(rec)
            if tier:
                by_tier[tier].append(rec)
    
    def _stats(bucket):
        if not bucket:
            return None
        valid = [r for r in bucket if r["outcome"] in ("WIN", "LOSS")]
        if not valid:
            return None
        wins = sum(1 for r in valid if r["outcome"] == "WIN")
        losses = sum(1 for r in valid if r["outcome"] == "LOSS")
        refund = sum(1 for r in bucket if r["outcome"] == "REFUND")
        pnl_total = sum(r["pnl_unit"] for r in valid)
        roi = pnl_total / len(valid) * 100 if valid else 0
        return {
            "n": len(valid), "wins": wins, "losses": losses, "refund": refund,
            "win_rate": wins / len(valid) * 100 if valid else 0,
            "pnl_total": pnl_total, "roi": roi
        }
    
    lines = []
    lines.append(f"📊 影子账本日报 | {yesterday_label}")
    lines.append(f"窗口：{yesterday_label} 全天结算 | 同场已去重")
    lines.append("")
    
    # ============ 1. 系统推送 (APPROVED) - 真金白银 ============
    s = _stats(bucket_approved)
    lines.append("【1️⃣ 系统推送下注 (APPROVED)】")
    if s:
        lines.append(f"  {s['n']}单 | 胜{s['wins']} 负{s['losses']}" + (f" 退款{s['refund']}" if s['refund'] else ""))
        lines.append(f"  胜率 {s['win_rate']:.0f}% | 影子 ROI {s['roi']:+.1f}%")
    else:
        lines.append("  （昨天无 APPROVED 结算）")
    lines.append("")
    
    # ============ 2. 三关拦截 - 检验门槛对不对 ============
    lines.append("【2️⃣ 三关拦截 (REJECTED) 影子表现】")
    has_any_gate = False
    for gate_name, bucket in [("G1 价格门", bucket_rejected_g1),
                                ("G2 Edge 门", bucket_rejected_g2),
                                ("G3 EV 门", bucket_rejected_g3)]:
        s = _stats(bucket)
        if s:
            has_any_gate = True
            sign = "✓拦对" if s['roi'] < -2 else ("⚠️漏钱" if s['roi'] > 2 else "≈中性")
            lines.append(f"  {gate_name}：{s['n']}单 胜率{s['win_rate']:.0f}% ROI{s['roi']:+.1f}% {sign}")
    if not has_any_gate:
        lines.append("  （昨天无 REJECTED 结算）")
    lines.append("")
    
    # ============ 3. 审查列表 (PENDING_MANUAL) - 决定是否扩源 ============
    s = _stats(bucket_pending_manual)
    lines.append("【3️⃣ 赔率缺失审查 (PENDING_MANUAL)】")
    if s:
        verdict = "💰扩源有价值" if s['roi'] > 5 else ("🚫别扩源" if s['roi'] < -5 else "≈中性观望")
        lines.append(f"  {s['n']}单 胜率{s['win_rate']:.0f}% ROI{s['roi']:+.1f}% {verdict}")
    else:
        lines.append("  （昨天无 PENDING_MANUAL 结算）")
    lines.append("")
    
    # ============ 4. APPROVED 内部细分 ============
    if by_sport or by_tier:
        lines.append("【4️⃣ APPROVED 细分】")
        for sport in sorted(by_sport.keys()):
            s = _stats(by_sport[sport])
            if s:
                lines.append(f"  🎾🏀 {sport}: {s['n']}单 ROI{s['roi']:+.1f}%")
        for tier in ["deep", "mid", "stable"]:
            if tier in by_tier:
                s = _stats(by_tier[tier])
                if s:
                    lines.append(f"  📊 {tier:7s}: {s['n']}单 胜率{s['win_rate']:.0f}% ROI{s['roi']:+.1f}%")
        lines.append("")
    
    # ============ v9 实验组对比 ============
    # 拉昨天结算的所有标的,对比 prod vs exp 的 ROI
    _conn3 = _get_conn()
    _cur3 = _conn3.cursor()
    exp_rows = _cur3.execute("""
        SELECT 
            price, outcome, status, exp_status, tier, exp2_status
        FROM candidates
        WHERE settle_time >= ?
          AND settle_time < ?
          AND outcome IN ('WIN', 'LOSS')
          AND p_source != 'missing'
    """, (start_iso, end_iso)).fetchall()
    _conn3.close()
    
    def _calc_one_strategy(rows, use_exp=False):
        """计算 prod 或 exp 策略下的盈亏统计"""
        prefix = 'exp_' if use_exp else ''
        status_col = 3 if use_exp else 2
        valid = [r for r in rows if r[status_col] == 'APPROVED']
        if not valid:
            return None
        wins = sum(1 for r in valid if r[1] == 'WIN')
        losses = sum(1 for r in valid if r[1] == 'LOSS')
        pnl = sum(((1-r[0])/r[0] if r[1]=='WIN' and r[0]>0 else -1.0) for r in valid)
        return {
            'n': len(valid), 'wins': wins, 'losses': losses,
            'pnl': pnl, 'roi': pnl/len(valid)*100 if valid else 0,
            'win_rate': wins/len(valid)*100 if valid else 0,
        }
    
    if exp_rows:
        prod_s = _calc_one_strategy(exp_rows, use_exp=False)
        exp_s = _calc_one_strategy(exp_rows, use_exp=True)
        lines.append("【🧪 实验组对比 (exp_v1)】")
        if prod_s and exp_s:
            prod_flag = "✅盈" if prod_s['roi'] > 0 else "❌亏"
            exp_flag = "✅盈" if exp_s['roi'] > 0 else "❌亏"
            diff_roi = exp_s['roi'] - prod_s['roi']
            diff_pnl = exp_s['pnl'] - prod_s['pnl']
            lines.append(f"  prod : {prod_s['n']}单 胜{prod_s['wins']}/{prod_s['losses']} ROI{prod_s['roi']:+.1f}% {prod_flag}")
            lines.append(f"  exp  : {exp_s['n']}单 胜{exp_s['wins']}/{exp_s['losses']} ROI{exp_s['roi']:+.1f}% {exp_flag}")
            lines.append(f"  差异 : ROI{diff_roi:+.1f}% | 单位盈亏{diff_pnl:+.2f}")
        elif prod_s:
            lines.append(f"  prod : {prod_s['n']}单 ROI{prod_s['roi']:+.1f}% | exp 无 APPROVED")
        elif exp_s:
            lines.append(f"  exp  : {exp_s['n']}单 ROI{exp_s['roi']:+.1f}% | prod 无 APPROVED")
        lines.append("")
    
    # ============ exp_v2 实验组对比 (2026-05-30) ============
    # exp_v2 字段从上线时刻起才写库, 头几天会显示数据积累中
    if exp_rows:
        def _calc_exp2(rows):
            valid = [r for r in rows if r[5] == "APPROVED"]  # r[5] = exp2_status
            if not valid:
                return None
            wins = sum(1 for r in valid if r[1] == "WIN")
            pnl = sum(((1-r[0])/r[0] if r[1]=="WIN" and r[0]>0 else -1.0) for r in valid)
            return {"n": len(valid), "wins": wins,
                    "pnl": pnl, "roi": pnl/len(valid)*100 if valid else 0,
                    "win_rate": wins/len(valid)*100 if valid else 0}
        prod_s2 = _calc_one_strategy(exp_rows, use_exp=False)
        exp2_s = _calc_exp2(exp_rows)
        lines.append("【🧪 实验组对比 (exp_v2)】TENNIS门槛调整")
        if exp2_s and prod_s2:
            d_roi = exp2_s["roi"] - prod_s2["roi"]
            f2 = "✅盈" if exp2_s["roi"] > 0 else "❌亏"
            lines.append(f"  prod : {prod_s2['n']}单 ROI{prod_s2['roi']:+.1f}%")
            lines.append(f"  exp2 : {exp2_s['n']}单 胜{exp2_s['wins']} ROI{exp2_s['roi']:+.1f}% {f2}")
            lines.append(f"  差异 : ROI{d_roi:+.1f}%")
        else:
            lines.append("  (exp_v2 数据积累中, 上线后新单结算才显示)")
        lines.append("")

    # ============ 累计数据 ============
    # ============ 累计 APPROVED 战绩（v8.7 新增）============
    # 用独立连接，避免主连接早已关闭
    _conn2 = _get_conn()
    _cur2 = _conn2.cursor()
    cum_rows = _cur2.execute("""
        WITH ever_approved AS (
            SELECT event_title, asset, MIN(id) as first_id
            FROM candidates
            WHERE status = 'APPROVED'
            GROUP BY event_title, asset
        )
        SELECT c.price, c.tier, c.outcome
        FROM candidates c
        JOIN ever_approved ea ON c.id = ea.first_id
    """).fetchall()
    _conn2.close()
    
    cum_settled = [r for r in cum_rows if r[2] in ('WIN', 'LOSS')]
    if cum_settled:
        cum_wins = sum(1 for r in cum_settled if r[2] == 'WIN')
        cum_pnl = sum(((1-r[0])/r[0] if r[2]=='WIN' and r[0]>0 else (-1.0 if r[2]=='LOSS' else 0)) for r in cum_settled)
        cum_roi = cum_pnl / len(cum_settled) * 100
        cum_refund = sum(1 for r in cum_rows if r[2] == 'REFUND')
        cum_pending = sum(1 for r in cum_rows if r[2] == 'PENDING')
        lines.append(f"📈 历史累计 APPROVED：{len(cum_settled)}已结 | {cum_wins}胜{len(cum_settled)-cum_wins}负 | 胜率{cum_wins/len(cum_settled)*100:.0f}% | ROI{cum_roi:+.1f}%")
        if cum_refund or cum_pending:
            lines.append(f"   待结算: {cum_pending} | 退款: {cum_refund}")
        # 按 Tier 拆累计
        from collections import defaultdict as _dd
        cum_by_tier = _dd(list)
        for r in cum_settled:
            if r[1]: cum_by_tier[r[1]].append(r)
        tier_lines = []
        for tier in ['deep', 'mid', 'stable']:
            if tier in cum_by_tier:
                rs = cum_by_tier[tier]
                w = sum(1 for r in rs if r[2]=='WIN')
                p = sum(((1-r[0])/r[0] if r[2]=='WIN' and r[0]>0 else -1.0) for r in rs)
                tier_lines.append(f"{tier} {len(rs)}单 ROI{p/len(rs)*100:+.0f}%")
        if tier_lines:
            lines.append("   分档: " + " | ".join(tier_lines))
        lines.append("")
    
    lines.append(f"📦 累计（去重后）：已结算 {settled_total} | 待结算 {pending_total}")
    
    return "\n".join(lines)


def main():
    print(f"[{datetime.now().isoformat(timespec='seconds')}] 生成日报")
    try:
        report = build_report()
        print("=" * 60)
        print(report)
        print("=" * 60)
        send(report)
        print("✅ 已推送 Telegram")
    except Exception as e:
        import traceback
        err = f"daily_report 失败: {e}\n{traceback.format_exc()}"
        print(err)
        try:
            send(f"⚠️ 影子账本日报生成失败：\n{e}")
        except Exception:
            pass


if __name__ == "__main__":
    main()
