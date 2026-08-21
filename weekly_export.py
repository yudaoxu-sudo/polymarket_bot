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


def _real_money(since_iso=None):
    """真金白银口径:auto_orders(真提交过的单) 联结 下单时那一行候选的 outcome。

    为什么不用 real_fills:那张表按每小时的候选逐行写入,同一笔成交会被重复记录
    (实测 1171 行只对应 420 个标的);而且它的成交数据来自钱包级 API,
    会把人工手动下的单也算进来。auto_orders 每个标的只有一单,是干净的。

    口径:本金 = 成交份数 x 成交价;赢 = 份数 x (1-价);输 = -份数 x 价;
         退款不计盈亏但计入本金占用。
    四种独立算法交叉验证过(MAX/MIN/最新/按candidate_id),ROI 落在 +4.1%~+5.5%。
    """
    w = "AND a.placed_at >= ?" if since_iso else ""
    args = (since_iso,) if since_iso else ()
    _c = _get_conn()
    row = _c.execute("""
        SELECT COUNT(*) n,
               SUM(a.filled*a.limit_price) stake,
               SUM(CASE c.outcome WHEN 'WIN'  THEN a.filled*(1-a.limit_price)
                                  WHEN 'LOSS' THEN -a.filled*a.limit_price
                                  ELSE 0 END) pnl,
               SUM(CASE WHEN c.outcome='WIN'    THEN 1 ELSE 0 END) w,
               SUM(CASE WHEN c.outcome='LOSS'   THEN 1 ELSE 0 END) l,
               SUM(CASE WHEN c.outcome='REFUND' THEN 1 ELSE 0 END) r
        FROM auto_orders a JOIN candidates c ON c.id = a.candidate_id
        WHERE a.filled > 0 AND c.outcome IN ('WIN','LOSS','REFUND') """ + w, args).fetchone()
    _c.close()
    if not row or not row[0]:
        return None
    n, stake, pnl, w_, l_, r_ = row
    stake = stake or 0.0; pnl = pnl or 0.0
    return dict(n=n, stake=stake, pnl=pnl, wins=w_, losses=l_, refund=r_,
                roi=(pnl/stake*100 if stake else 0.0),
                win_rate=(w_*100.0/(w_+l_) if (w_+l_) else 0.0))


def _fill_funnel():
    """漏斗:批准 -> 下单 -> 成交。成交率是这套系统最关键的损耗点。"""
    _c = _get_conn()
    q = lambda s: _c.execute(s).fetchone()[0]
    appr = q("SELECT COUNT(DISTINCT token_id) FROM candidates WHERE status='APPROVED' AND token_id IS NOT NULL")
    placed = q("SELECT COUNT(*) FROM auto_orders")
    filled = q("SELECT COUNT(*) FROM auto_orders WHERE filled>0")
    _c.close()
    return appr, placed, filled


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
    lines.append("═══ ① APPROVED（影子口径·理论）═══")
    sw = _stats(bw["approved"])
    sc = _stats(bc["approved"])
    if sw:
        lines.append(f"本周: {sw['n']}单 | 胜{sw['wins']} 负{sw['losses']}{' 退款'+str(sw['refund']) if sw['refund'] else ''}")
        lines.append(f"      胜率 {sw['win_rate']:.0f}% | ROI {sw['roi']:+.1f}%")
    else:
        lines.append("本周: 无结算数据")
    if sc:
        lines.append(f"累计: {sc['n']}单 | ROI {sc['roi']:+.1f}% | 胜率 {sc['win_rate']:.0f}%")
    lines.append("⚠️ 以上是影子口径:假设每单都按推荐价全额成交")
    lines.append("")

    # ①b 真金白银(2026-08-21 新增) —— 上面那个从来不是真钱
    rm_w = _real_money(week_ago.strftime("%Y-%m-%dT%H:%M:%S"))
    rm_c = _real_money()
    lines.append("═══ ①b 真金白银（实际到账）═══")
    if rm_w:
        lines.append(f"本周: {rm_w['n']}单 | 胜{rm_w['wins']} 负{rm_w['losses']}"
                     + (f" 退款{rm_w['refund']}" if rm_w['refund'] else ""))
        lines.append(f"      本金 ${rm_w['stake']:.2f} | 盈亏 ${rm_w['pnl']:+.2f} | ROI {rm_w['roi']:+.1f}%")
    else:
        lines.append("本周: 无已结算的真实成交")
    if rm_c:
        lines.append(f"累计: {rm_c['n']}单 | 本金 ${rm_c['stake']:.2f} | 盈亏 ${rm_c['pnl']:+.2f}"
                     f" | ROI {rm_c['roi']:+.1f}% | 胜率 {rm_c['win_rate']:.0f}%")
        if sc and sc.get("roi") is not None:
            lines.append(f"↕️ 影子 {sc['roi']:+.1f}% vs 真实 {rm_c['roi']:+.1f}%"
                         f" = 差 {sc['roi']-rm_c['roi']:.1f} 个点")
    try:
        appr, placed, filled = _fill_funnel()
        lines.append(f"漏斗: 批准 {appr} → 下单 {placed} → 成交 {filled}"
                     f" (成交率 {filled*100.0/placed:.0f}%)")
        lines.append("差距主因是成交率:最肥的机会往往挂着没人接")
    except Exception:
        pass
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
    
    # 4.5 v9 实验组对比
    _conn3 = _get_conn()
    _cur3 = _conn3.cursor()
    
    # 本周对比 - EVER_APPROVED 去重,跟 ① APPROVED 区块逻辑一致
    week_raw_exp = _cur3.execute("""
        SELECT price, outcome, status, exp_status, tier, sport,
               event_title, asset, id,
               MAX(CASE WHEN status='APPROVED' THEN 1 ELSE 0 END) OVER (PARTITION BY event_title, asset) as ever_app_prod,
               MAX(CASE WHEN exp_status='APPROVED' THEN 1 ELSE 0 END) OVER (PARTITION BY event_title, asset) as ever_app_exp
        FROM candidates
        WHERE settle_time >= ? AND settle_time < ?
          AND outcome IN ('WIN', 'LOSS')
          AND p_source != 'missing'
    """, (start_iso, now_iso)).fetchall()
    
    # 同场比赛去重: 跟 ① APPROVED 完全一致的 EVER_APPROVED 逻辑
    # 如果曾经 APPROVED 过 -> 选 status='APPROVED' 中 id 最小的那条(首次推送)
    # 否则 -> 选 id 最大的那条(最新状态)
    from collections import defaultdict as _dd_eva
    _wgroups = _dd_eva(list)
    for r in week_raw_exp:
        _wgroups[(r[6], r[7])].append(r)
    week_exp_rows = []
    for key, records in _wgroups.items():
        ever_app_prod = records[0][9]
        ever_app_exp  = records[0][10]
        # 选哪一条记录:prod 视角 - 如果曾 APPROVED 选最早 APPROVED
        if ever_app_prod:
            app_records = [x for x in records if x[2] == 'APPROVED']
            chosen = min(app_records, key=lambda x: x[8])
        else:
            chosen = max(records, key=lambda x: x[8])
        # 重写 status/exp_status 为 EVER_APPROVED 视角
        status_eva = 'APPROVED' if ever_app_prod else chosen[2]
        exp_status_eva = 'APPROVED' if ever_app_exp else chosen[3]
        week_exp_rows.append((chosen[0], chosen[1], status_eva, exp_status_eva, chosen[4], chosen[5]))
    
    # 累计对比 - 同样 EVER_APPROVED 去重
    cum_raw_exp = _cur3.execute("""
        SELECT price, outcome, status, exp_status, tier, sport,
               event_title, asset, id,
               MAX(CASE WHEN status='APPROVED' THEN 1 ELSE 0 END) OVER (PARTITION BY event_title, asset) as ever_app_prod,
               MAX(CASE WHEN exp_status='APPROVED' THEN 1 ELSE 0 END) OVER (PARTITION BY event_title, asset) as ever_app_exp
        FROM candidates
        WHERE outcome IN ('WIN', 'LOSS')
          AND p_source != 'missing'
          AND exp_status IS NOT NULL
    """).fetchall()
    
    _cgroups = _dd_eva(list)
    for r in cum_raw_exp:
        _cgroups[(r[6], r[7])].append(r)
    cum_exp_rows = []
    for key, records in _cgroups.items():
        ever_app_prod = records[0][9]
        ever_app_exp  = records[0][10]
        if ever_app_prod:
            app_records = [x for x in records if x[2] == 'APPROVED']
            chosen = min(app_records, key=lambda x: x[8])
        else:
            chosen = max(records, key=lambda x: x[8])
        status_eva = 'APPROVED' if ever_app_prod else chosen[2]
        exp_status_eva = 'APPROVED' if ever_app_exp else chosen[3]
        cum_exp_rows.append((chosen[0], chosen[1], status_eva, exp_status_eva, chosen[4], chosen[5]))
    _conn3.close()
    
    def _strat_stats(rows, use_exp=False):
        col = 3 if use_exp else 2
        valid = [r for r in rows if r[col] == 'APPROVED']
        if not valid: return None
        wins = sum(1 for r in valid if r[1] == 'WIN')
        pnl = sum(((1-r[0])/r[0] if r[1]=='WIN' and r[0]>0 else -1.0) for r in valid)
        return {'n': len(valid), 'wins': wins, 'losses': len(valid)-wins,
                'pnl': pnl, 'roi': pnl/len(valid)*100, 'win_rate': wins/len(valid)*100}
    
    lines.append("═══ ④⁺ 实验组 vs Prod 对比 (exp_v1) ═══")
    
    # 本周
    if week_exp_rows:
        ws_prod = _strat_stats(week_exp_rows, False)
        ws_exp = _strat_stats(week_exp_rows, True)
        lines.append("[本周]")
        if ws_prod:
            flag = "✅盈" if ws_prod['roi'] > 0 else "❌亏"
            lines.append(f"  prod: {ws_prod['n']}单 胜率{ws_prod['win_rate']:.0f}% ROI{ws_prod['roi']:+.1f}% {flag}")
        else:
            lines.append("  prod: 本周无 APPROVED 结算")
        if ws_exp:
            flag = "✅盈" if ws_exp['roi'] > 0 else "❌亏"
            lines.append(f"  exp : {ws_exp['n']}单 胜率{ws_exp['win_rate']:.0f}% ROI{ws_exp['roi']:+.1f}% {flag}")
        else:
            lines.append("  exp : 本周无 APPROVED 结算")
        if ws_prod and ws_exp:
            diff = ws_exp['roi'] - ws_prod['roi']
            pnl_diff = ws_exp['pnl'] - ws_prod['pnl']
            lines.append(f"  差异: ROI{diff:+.1f}% | 单位盈亏{pnl_diff:+.2f}")
    
    # 累计
    if cum_exp_rows:
        cs_prod = _strat_stats(cum_exp_rows, False)
        cs_exp = _strat_stats(cum_exp_rows, True)
        lines.append("")
        lines.append("[累计 v9 上线后]")
        if cs_prod:
            flag = "✅盈" if cs_prod['roi'] > 0 else "❌亏"
            lines.append(f"  prod: {cs_prod['n']}单 ROI{cs_prod['roi']:+.1f}% {flag}")
        if cs_exp:
            flag = "✅盈" if cs_exp['roi'] > 0 else "❌亏"
            lines.append(f"  exp : {cs_exp['n']}单 ROI{cs_exp['roi']:+.1f}% {flag}")
        if cs_prod and cs_exp:
            diff = cs_exp['roi'] - cs_prod['roi']
            lines.append(f"  差异: ROI{diff:+.1f}% | exp {'多赚' if diff > 0 else '少赚'}")
    
    lines.append("")
    
    # 4.6 EV 兑现度诊断(校准准不准)
    _conn4 = _get_conn()
    _cur4 = _conn4.cursor()
    
    # 查 v9 上线后(2026-05-18 起)所有结算的标的,prod 和 exp 视角各算一遍
    ev_rows = _cur4.execute("""
        SELECT 
            sport, tier, price, outcome,
            status, ev,
            exp_status, exp_ev
        FROM candidates
        WHERE outcome IN ('WIN', 'LOSS')
          AND p_source != 'missing'
          AND tier IS NOT NULL
          AND ev IS NOT NULL
    """).fetchall()
    _conn4.close()
    
    def _ev_calibration(rows, use_exp=False):
        """对每个 (sport, tier),算理论 EV vs 实际 ROI 偏差"""
        from collections import defaultdict
        status_col = 6 if use_exp else 4
        ev_col = 7 if use_exp else 5
        groups = defaultdict(list)
        for r in rows:
            if r[status_col] != 'APPROVED':
                continue
            groups[(r[0], r[1])].append((r[2], r[3], r[ev_col]))
        
        results = []
        for (sport, tier), bucket in sorted(groups.items()):
            n = len(bucket)
            if n < 5:  # 样本太少不显示
                continue
            avg_ev = sum(b[2] for b in bucket) / n * 100
            wins = sum(1 for b in bucket if b[1] == 'WIN')
            roi = sum(((1-b[0])/b[0] if b[1]=='WIN' and b[0]>0 else -1.0) for b in bucket) / n * 100
            diff = roi - avg_ev
            if abs(diff) < 5:
                flag = "✅ 准"
            elif diff > 0:
                flag = "📈 EV低估"
            else:
                flag = "📉 EV高估"
            results.append((sport, tier, n, avg_ev, roi, diff, flag))
        return results
    
    if ev_rows:
        prod_cal = _ev_calibration(ev_rows, use_exp=False)
        exp_cal  = _ev_calibration(ev_rows, use_exp=True)
        
        lines.append("═══ ④⁺⁺ 校准准不准 (EV 兑现度) ═══")
        lines.append("理论EV vs 实际ROI 的偏差。准 = 校准合适;高估 = 该再调严;低估 = 可放宽")
        lines.append("")
        
        if prod_cal:
            lines.append("[prod 视角]")
            lines.append("              单数  理论EV   实际ROI   偏差    状态")
            for sport, tier, n, avg_ev, roi, diff, flag in prod_cal:
                lines.append("  %-7s %-7s %3d   %+5.1f%%   %+6.1f%%   %+5.1f%%  %s" % (
                    sport, tier, n, avg_ev, roi, diff, flag
                ))
            lines.append("")
        
        if exp_cal:
            lines.append("[exp 视角]")
            lines.append("              单数  理论EV   实际ROI   偏差    状态")
            for sport, tier, n, avg_ev, roi, diff, flag in exp_cal:
                lines.append("  %-7s %-7s %3d   %+5.1f%%   %+6.1f%%   %+5.1f%%  %s" % (
                    sport, tier, n, avg_ev, roi, diff, flag
                ))
            lines.append("")
        
        if not prod_cal and not exp_cal:
            lines.append("(每个 sport+tier 都不足 5 单已结算,等数据累积)")
            lines.append("")
    
    # 4.7 Prod vs Exp 决策分歧表(看 4 周后能否升级 exp)
    _conn5 = _get_conn()
    _cur5 = _conn5.cursor()
    split_rows = _cur5.execute("""
        SELECT 
            sport, tier, price, outcome,
            status, exp_status
        FROM candidates
        WHERE outcome IN ('WIN', 'LOSS')
          AND p_source != 'missing'
          AND tier IS NOT NULL
          AND exp_status IS NOT NULL
    """).fetchall()
    _conn5.close()
    
    if split_rows:
        # 三组:两线都过 / 只 prod 过 / 只 exp 过
        both = [r for r in split_rows if r[4] == 'APPROVED' and r[5] == 'APPROVED']
        only_prod = [r for r in split_rows if r[4] == 'APPROVED' and r[5] != 'APPROVED']
        only_exp  = [r for r in split_rows if r[4] != 'APPROVED' and r[5] == 'APPROVED']
        
        def _calc_roi(rows):
            if not rows: return None
            n = len(rows)
            wins = sum(1 for r in rows if r[3] == 'WIN')
            roi = sum(((1-r[2])/r[2] if r[3]=='WIN' and r[2]>0 else -1.0) for r in rows) / n * 100
            return {'n': n, 'wins': wins, 'roi': roi}
        
        s_both = _calc_roi(both)
        s_prod = _calc_roi(only_prod)
        s_exp  = _calc_roi(only_exp)
        
        lines.append("═══ ④⁺⁺⁺ Prod vs Exp 决策分歧 (v9 累计) ═══")
        lines.append("看实验组到底好不好:只有 4 周后这块数据才有价值")
        lines.append("")
        
        if s_both:
            flag = "盈" if s_both['roi'] > 0 else "亏"
            lines.append(f"📊 两线都通过: {s_both['n']}单 胜{s_both['wins']} ROI{s_both['roi']:+.1f}% ({flag})")
            lines.append(f"   → 两策略共识区,稳定盈利来源")
        else:
            lines.append("📊 两线都通过: 暂无")
        
        if s_prod:
            flag = "盈" if s_prod['roi'] > 0 else "亏"
            verdict = "✅ prod 选对" if s_prod['roi'] > 5 else ("❌ prod 选错(应该让 exp 拦)" if s_prod['roi'] < -5 else "≈ 中性")
            lines.append(f"")
            lines.append(f"⚠️  只 prod 通过: {s_prod['n']}单 胜{s_prod['wins']} ROI{s_prod['roi']:+.1f}% ({flag}) | {verdict}")
            lines.append(f"   → exp 拦的这些单,prod 放了。看 exp 拦得对不对")
        else:
            lines.append("")
            lines.append("⚠️  只 prod 通过: 暂无")
        
        if s_exp:
            flag = "盈" if s_exp['roi'] > 0 else "亏"
            verdict = "✅ exp 发现新机会" if s_exp['roi'] > 5 else ("❌ exp 放了垃圾" if s_exp['roi'] < -5 else "≈ 中性")
            lines.append(f"")
            lines.append(f"✨ 只 exp 通过: {s_exp['n']}单 胜{s_exp['wins']} ROI{s_exp['roi']:+.1f}% ({flag}) | {verdict}")
            lines.append(f"   → prod 拦的这些单,exp 放了。看 exp 是不是发现金矿")
        else:
            lines.append("")
            lines.append("✨ 只 exp 通过: 暂无")
        
        # 最终判定
        if s_prod and s_exp and (s_prod['n'] + s_exp['n']) >= 20:
            lines.append("")
            lines.append("🎯 综合判定:")
            prod_drag = s_prod['roi']  # prod 多选的单 ROI(正=拖累 exp)
            exp_gain = s_exp['roi']    # exp 多选的单 ROI(正=超越 prod)
            if exp_gain > prod_drag + 5:
                lines.append(f"   exp 多赚 {exp_gain - prod_drag:.1f}% → 考虑升级 prod = exp")
            elif prod_drag > exp_gain + 5:
                lines.append(f"   prod 多赚 {prod_drag - exp_gain:.1f}% → exp 调过度,放弃")
            else:
                lines.append(f"   差异 {abs(exp_gain - prod_drag):.1f}%,样本不足下结论,继续观察")
        else:
            need = 20 - (s_prod['n'] if s_prod else 0) - (s_exp['n'] if s_exp else 0)
            lines.append("")
            lines.append(f"🎯 综合判定: 样本不足(再需 {need} 单分歧标的)")
        lines.append("")
    else:
        lines.append("═══ ④⁺⁺⁺ Prod vs Exp 决策分歧 ═══")
        lines.append("v9 刚上线,需要新数据累积(估计 5-25 周报后能看)")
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
        try:
            import real_fill_report
            report = report + "\n\n" + real_fill_report.build()
        except Exception as _rf_e:
            report = report + "\n\n(Real Fill 报告生成失败: %s)" % _rf_e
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
