"""
weekly_export.py - 每周数据摘要
每周一北京 08:00 cron 触发
生成紧凑的 Telegram 摘要，便于人工或 AI 分析
"""
import sys
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).resolve().parent))

from db_logger import _get_conn
from telegram_push import send

CN_TZ = timezone(timedelta(hours=8))


def _calc_pnl_per_unit(price, outcome):
    if outcome == "WIN":
        return (1 - price) / price if price > 0 else 0
    if outcome == "LOSS":
        return -1.0
    return 0.0


def _stats(rows):
    valid = [r for r in rows if r["outcome"] in ("WIN", "LOSS")]
    if not valid:
        return None
    wins = sum(1 for r in valid if r["outcome"] == "WIN")
    pnl = sum(_calc_pnl_per_unit(r["price"], r["outcome"]) for r in valid)
    refund = sum(1 for r in rows if r["outcome"] == "REFUND")
    return {
        "n": len(valid), "wins": wins, "losses": len(valid) - wins,
        "refund": refund,
        "win_rate": wins / len(valid) * 100,
        "roi": pnl / len(valid) * 100
    }


def _verdict_gate(s, min_samples=30):
    """判断某关卡拦截是否漏钱"""
    if not s or s["n"] < min_samples:
        return "样本不足"
    if s["roi"] < -5:
        return "✓ 拦对"
    if s["roi"] > 5:
        return "⚠️ 漏钱"
    return "≈ 中性"


def _verdict_calibration_ready(n):
    return "✅ 可调" if n >= 150 else f"❌ 需 {150-n} 单"


def _verdict_tier_ready(n):
    return "✅ 可调" if n >= 30 else f"❌ 需 {30-n} 单"


def build_weekly():
    now_cn = datetime.now(CN_TZ)
    week_ago = now_cn - timedelta(days=7)

    from collections import defaultdict as _dd_w
    start_iso = week_ago.astimezone(timezone.utc).isoformat()
    now_iso = now_cn.astimezone(timezone.utc).isoformat()

    conn = _get_conn()
    cur = conn.cursor()

    # 本周数据：APPROVED 用 EVER_APPROVED
    week_raw = cur.execute("""
        SELECT status, gate, sport, tier, price, outcome, asset, event_title, run_timestamp, id,
               MAX(CASE WHEN status='APPROVED' THEN 1 ELSE 0 END) OVER (PARTITION BY event_title, asset) as ever_approved
        FROM candidates
        WHERE settle_time IS NOT NULL
          AND settle_time >= ?
          AND settle_time < ?
    """, (start_iso, now_iso)).fetchall()
    
    _wgroups = _dd_w(list)
    for r in week_raw:
        _wgroups[(r[7], r[6])].append(r)
    
    week_rows = []
    for key, recs in _wgroups.items():
        ever_app = recs[0][10]
        if ever_app:
            app_recs = [r for r in recs if r[0] == "APPROVED"]
            chosen = min(app_recs, key=lambda x: x[9])
        else:
            chosen = max(recs, key=lambda x: x[9])
        week_rows.append(chosen[:8])

    # 累计数据：APPROVED 用 EVER_APPROVED（曾经被推就算下注）
    # 其他 status（REJECTED / PENDING_MANUAL）按最新 id 取
    all_rows_raw = cur.execute("""
        SELECT status, gate, sport, tier, price, outcome, run_timestamp, id, event_title, asset,
               MAX(CASE WHEN status='APPROVED' THEN 1 ELSE 0 END) OVER (PARTITION BY event_title, asset) as ever_approved
        FROM candidates
        WHERE settle_time IS NOT NULL
    """).fetchall()
    
    _groups = _dd_w(list)
    for r in all_rows_raw:
        _groups[(r[8], r[9])].append(r)
    
    all_rows = []
    for key, recs in _groups.items():
        ever_app = recs[0][10]
        if ever_app:
            app_recs = [r for r in recs if r[0] == "APPROVED"]
            chosen = min(app_recs, key=lambda x: x[7])
        else:
            chosen = max(recs, key=lambda x: x[7])
        all_rows.append(chosen[:6])  # 只保留前 6 列，匹配旧格式

    total = cur.execute("SELECT COUNT(*) FROM candidates").fetchone()[0]
    pending = cur.execute("SELECT COUNT(*) FROM candidates WHERE outcome = 'PENDING'").fetchone()[0]

    # API-Tennis 到期
    try:
        from config import API_TENNIS_EXPIRES
        expiry = datetime.strptime(API_TENNIS_EXPIRES, "%Y-%m-%d")
        days_left = (expiry - datetime.now()).days
    except Exception:
        days_left = None

    conn.close()

    def to_dicts(rows):
        return [{"status": r[0], "gate": r[1], "sport": r[2], "tier": r[3],
                 "price": r[4] or 0, "outcome": r[5]} for r in rows]

    week = to_dicts(week_rows)
    cumul = to_dicts(all_rows)

    # 分桶
    def bucket(records):
        b = {"approved": [], "g1": [], "g2": [], "g3": [], "pending_manual": [],
             "by_sport": defaultdict(list), "by_tier": defaultdict(list)}
        for r in records:
            if r["status"] == "APPROVED":
                b["approved"].append(r)
                if r["sport"]: b["by_sport"][r["sport"]].append(r)
                if r["tier"]: b["by_tier"][r["tier"]].append(r)
            elif r["status"] == "PENDING_MANUAL":
                b["pending_manual"].append(r)
            elif r["status"] == "REJECTED":
                if r["gate"] == "G1": b["g1"].append(r)
                elif r["gate"] == "G2": b["g2"].append(r)
                elif r["gate"] == "G3": b["g3"].append(r)
        return b

    bw = bucket(week)
    bc = bucket(cumul)

    # 组装摘要
    lines = []
    lines.append(f"📈 影子账本周报 | {week_ago.strftime('%m-%d')} ~ {now_cn.strftime('%m-%d')}")
    lines.append("")
    
    # 1. APPROVED 综合
    lines.append("═══ ① APPROVED（真金白银）═══")
    sw = _stats(bw["approved"])
    sc = _stats(bc["approved"])
    if sw:
        lines.append(f"本周: {sw['n']}单 | 胜{sw['wins']} 负{sw['losses']}{' 退款'+str(sw['refund']) if sw['refund'] else ''}")
        lines.append(f"      胜率 {sw['win_rate']:.0f}% | ROI {sw['roi']:+.1f}%")
    else:
        lines.append("本周: 无结算数据")
    if sc:
        lines.append(f"累计: {sc['n']}单 | ROI {sc['roi']:+.1f}% | 胜率 {sc['win_rate']:.0f}%")
    lines.append("")
    
    # 2. 三关拦截质量
    lines.append("═══ ② G1/G2/G3 拦截质量（累计）═══")
    for name, key in [("G1 价格门", "g1"), ("G2 Edge门", "g2"), ("G3 EV门", "g3")]:
        s = _stats(bc[key])
        verdict = _verdict_gate(s)
        if s:
            lines.append(f"{name}: {s['n']}单 ROI{s['roi']:+.1f}% {verdict}")
        else:
            lines.append(f"{name}: 无数据")
    lines.append("")
    
    # 3. PENDING\_MANUAL 扩源决策
    lines.append("═══ ③ PENDING\_MANUAL 扩源决策 ═══")
    s = _stats(bc["pending_manual"])
    if s:
        verdict = "💰 扩源有价值" if s['roi'] > 5 else ("🚫 别扩源" if s['roi'] < -5 else "≈ 中性观望")
        lines.append(f"{s['n']}单 ROI{s['roi']:+.1f}% {verdict}")
    else:
        lines.append("无数据")
    lines.append("")
    
    # 4. APPROVED 细分
    if bc["by_sport"] or bc["by_tier"]:
        lines.append("═══ ④ APPROVED 细分（累计）═══")
        for sport in sorted(bc["by_sport"].keys()):
            s = _stats(bc["by_sport"][sport])
            if s:
                lines.append(f"🎾🏀 {sport}: {s['n']}单 ROI{s['roi']:+.1f}%")
        for tier in ["deep", "mid", "stable"]:
            if tier in bc["by_tier"]:
                s = _stats(bc["by_tier"][tier])
                if s:
                    lines.append(f"📊 {tier:7s}: {s['n']}单 胜{s['win_rate']:.0f}% ROI{s['roi']:+.1f}%")
        lines.append("")
    
    # 5. 参数调整建议
    lines.append("═══ ⑤ 参数调整建议 ═══")
    
    # MIN_EDGE 建议
    g2 = _stats(bc["g2"])
    if g2 and g2["n"] >= 50:
        if g2["roi"] > 5:
            lines.append(f"• MIN\_EDGE: 考虑 3% → 2.5%（G2 漏钱）")
        elif -2 < g2["roi"] < 2:
            lines.append(f"• MIN\_EDGE: 维持 3%（G2 精准）")
        else:
            lines.append(f"• MIN\_EDGE: 维持 3%（G2 拦对）")
    else:
        need = 50 - (g2["n"] if g2 else 0)
        lines.append(f"• MIN\_EDGE: 样本不足（再需 {need} 单）")
    
    # G3 建议
    g3 = _stats(bc["g3"])
    if g3 and g3["n"] >= 30:
        if g3["roi"] > 10:
            lines.append(f"• G3 EV 门: 考虑松动（漏钱 +{g3['roi']:.0f}%）")
        else:
            lines.append(f"• G3 EV 门: 维持不变")
    else:
        need = 30 - (g3["n"] if g3 else 0)
        lines.append(f"• G3 EV 门: 样本不足（再需 {need} 单）")
    
    # CALIBRATION 建议
    ap = _stats(bc["approved"])
    lines.append(f"• CALIBRATION: {_verdict_calibration_ready(ap['n'] if ap else 0)}")
    
    # Tier 建议
    min_tier = min((len(bc["by_tier"].get(t, [])) for t in ["deep", "mid", "stable"]), default=0)
    lines.append(f"• Tier 分档: {_verdict_tier_ready(min_tier)}（最小 Tier {min_tier} 单）")
    lines.append("")
    
    # 6. 系统健康
    lines.append("═══ ⑥ 系统健康 ═══")
    lines.append(f"数据库: {total} 条（去重后 {len(all_rows)}）")
    lines.append(f"待结算: {pending} 条")
    if days_left is not None:
        if days_left < 0:
            lines.append(f"⚠️⚠️⚠️ API-Tennis 已过期 {-days_left} 天！立即换 Key")
        elif days_left <= 2:
            lines.append(f"⚠️⚠️ API-Tennis 剩 {days_left} 天 紧急续命")
        elif days_left <= 7:
            lines.append(f"⚠️ API-Tennis 剩 {days_left} 天")
        else:
            lines.append(f"✅ API-Tennis 剩 {days_left} 天")
    lines.append("")
    lines.append("💡 复制以上内容给 Claude 获取深度建议")
    
    return "\n".join(lines)


def main():
    print(f"[{datetime.now().isoformat(timespec='seconds')}] 生成周报")
    try:
        report = build_weekly()
        print("=" * 60)
        print(report)
        print("=" * 60)
        send(report)
        print("✅ 已推送 Telegram")
    except Exception as e:
        import traceback
        err = f"weekly_export 失败: {e}\n{traceback.format_exc()}"
        print(err)
        try:
            send(f"⚠️ 周报生成失败：\n{str(e)[:500]}")
        except Exception:
            pass


if __name__ == "__main__":
    main()
