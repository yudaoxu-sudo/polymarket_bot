"""
主程序 - 每天 08:30 / 12:00 由 crontab 触发
v8: 主力赔率源切换到 API-Tennis（覆盖 ATP/WTA/Challenger/ITF）
    NBA 仍使用 Pinnacle via The Odds API
"""
import sys
import traceback
from datetime import datetime

from config import BANKROLL
from polymarket_fetcher import fetch_polymarket_events
from api_tennis_fetcher import fetch_odds as fetch_tennis_odds, get_expiry_days_left
from pinnacle_fetcher import fetch_pinnacle_odds
from name_matcher import find_pinnacle_match
from engine import analyze
from name_matcher import similarity as _name_sim
from bankroll import live_bankroll
from db_logger import log_run, init_db
from telegram_push import send, send_error, format_report

# 2026-09-03 cron 改成每5分钟后,Step5 的候选推送+心跳会变成 288 条/天。
# 按用户要求:只在「真的挂了单」时推送(由 auto_trade 子进程自己发)。
# 这里把 Step5 的四处 send 走 _cand_send,受开关控制。恢复推送:改回 True。
PUSH_CANDIDATES = False


def _cand_send(*a, **k):
    if PUSH_CANDIDATES:
        return send(*a, **k)
    return None


def main():
    start_time = datetime.now()
    print(f"[{start_time}] 开始执行")

    # 健康状态：每个数据源独立记录，避免单点故障导致全部失败
    health = {
        "polymarket": {"status": "未开始", "detail": ""},
        "api_tennis": {"status": "未开始", "detail": "", "days_left": None},
        "odds_api": {"status": "未开始", "detail": "", "remaining": None},
    }

    # ========== Step 1: 抓 Polymarket（必需，失败则直接报错终止）==========
    print("Step 1: 抓 Polymarket 赛程...")
    try:
        pm_events = fetch_polymarket_events()
        print(f"  Polymarket: {len(pm_events)} 场比赛")
        health["polymarket"] = {"status": "OK", "detail": f"{len(pm_events)} 场"}
    except Exception as e:
        health["polymarket"] = {"status": "FAIL", "detail": str(e)[:200]}
        send_error(f"🔴 Polymarket 抓取失败（致命，无法继续）：\n{e}\n\n{traceback.format_exc()}")
        return

    if not pm_events:
        send(f"ℹ️ 今日 Polymarket 无合格比赛（未开赛的网球/NBA）")
        return

    # ========== Step 2A: 抓 API-Tennis（主力网球赔率源）==========
    print("Step 2A: 抓 API-Tennis 赔率...")
    tennis_odds = []
    try:
        tennis_odds, at_quota = fetch_tennis_odds("TENNIS")
        days_left = at_quota.get("days_left")
        _exp = f"到期剩 {days_left} 天" if days_left is not None else "到期日未知"
        print(f"  API-Tennis: {len(tennis_odds)} 场网球（{_exp}）")
        
        if days_left is not None and days_left < 0:
            health["api_tennis"] = {"status": "EXPIRED", "detail": f"已过期 {-days_left} 天", "days_left": days_left}
        elif days_left is not None and days_left <= 3:
            health["api_tennis"] = {"status": "WARN", "detail": f"{len(tennis_odds)} 场 | ⚠️ 到期仅剩 {days_left} 天", "days_left": days_left}
        else:
            health["api_tennis"] = {"status": "OK", "detail": f"{len(tennis_odds)} 场 | {_exp}", "days_left": days_left}
    except Exception as e:
        health["api_tennis"] = {"status": "FAIL", "detail": str(e)[:200], "days_left": get_expiry_days_left()}
        print(f"  ⚠️ API-Tennis 失败: {e}")
        # 不 return，继续走 NBA + 人工审查

    # 2026-09-03: 统计本轮有多少个 Polymarket token 是库里没见过的新盘,
    # 传给 pinnacle_fetcher 决定要不要调 Odds API(按需抓,跟上盘节奏同步)。
    try:
        import os as _os, sqlite3 as _sq3
        _toks = set()
        for _e in pm_events:
            for _m in (_e.get("markets") or []):
                _t = str(_m.get("token_id") or "")
                if _t:
                    _toks.add(_t)
        _c = _sq3.connect("/root/polymarket_data/shadow_book.db")
        _known = set(x[0] for x in _c.execute(
            "SELECT DISTINCT token_id FROM candidates WHERE token_id IS NOT NULL"))
        _c.close()
        _newn = len(_toks - _known)
        _os.environ["PM_NEW_TOKENS"] = str(_newn)
        print("  (本轮新盘 %d 个)" % _newn)
    except Exception as _ne:
        import os as _os
        _os.environ["PM_NEW_TOKENS"] = "-1"
        print("  (新盘统计失败,Odds API 按最小间隔抓: %s)" % _ne)

    # ========== Step 2B: 抓 Pinnacle via Odds API（NBA + 网球兜底）==========
    print("Step 2B: 抓 Pinnacle/Odds API（NBA + 网球兜底）...")
    pinnacle_tennis = []
    pinnacle_nba = []
    odds_quota = None
    try:
        pinnacle_tennis, q1 = fetch_pinnacle_odds("TENNIS")
        pinnacle_nba, q2 = fetch_pinnacle_odds("NBA")
        odds_quota = q2 or q1
        remaining = odds_quota.get("remaining") if odds_quota else "?"
        print(f"  Pinnacle/Odds: 网球 {len(pinnacle_tennis)} 场 + NBA {len(pinnacle_nba)} 场 | 剩 {remaining} 次")
        
        if isinstance(remaining, int) and remaining < 50:
            health["odds_api"] = {"status": "WARN", "detail": f"⚠️ 额度仅剩 {remaining} 次", "remaining": remaining}
        else:
            health["odds_api"] = {"status": "OK", "detail": f"剩 {remaining} 次", "remaining": remaining}
    except Exception as e:
        health["odds_api"] = {"status": "FAIL", "detail": str(e)[:200], "remaining": None}
        print(f"  ⚠️ Pinnacle/Odds API 失败: {e}")
        # 不 return

    # 合并网球赔率：API-Tennis 优先，Pinnacle 兜底
    # 两个池子独立查，合并去重（按 home+away 字符串）
    tennis_pool = list(tennis_odds)
    tennis_names = {(g.get("home", "").lower(), g.get("away", "").lower()) for g in tennis_odds}
    for g in pinnacle_tennis:
        key = (g.get("home", "").lower(), g.get("away", "").lower())
        key_rev = (g.get("away", "").lower(), g.get("home", "").lower())
        if key not in tennis_names and key_rev not in tennis_names:
            tennis_pool.append(g)
    
    print(f"  合并后网球赔率池: {len(tennis_pool)} 场（API-Tennis {len(tennis_odds)} + Pinnacle补 {len(tennis_pool)-len(tennis_odds)}）")

    # ========== Step 3: 匹配 + 打分 ==========
    print("Step 3: 匹配 + 打分...")
    candidates = []
    for ev in pm_events:
        odds_pool = tennis_pool if ev["sport"] == "TENNIS" else pinnacle_nba

        markets = ev["markets"]
        if len(markets) < 2:
            continue

        asset_a, asset_b = markets[0], markets[1]
        # 2026-09-29:传入盘口开赛时间,匹配器据此排除时间对不上的比赛
        _mkt_start = ev.get("start_time")
        p_a, game_a = find_pinnacle_match(asset_a["asset"], odds_pool, asset_b["asset"], market_start=_mkt_start)
        p_b, game_b = find_pinnacle_match(asset_b["asset"], odds_pool, asset_a["asset"], market_start=_mkt_start)

        for asset, p_pinn, matched_game in [(asset_a, p_a, game_a), (asset_b, p_b, game_b)]:
            src = "missing"
            _mnames = _mtour = _mcom = None
            _msim = None
            if p_pinn is not None and matched_game:
                src = matched_game.get("source_bookmaker", "pinnacle") or "pinnacle"
                _onames = list((matched_game.get("outcomes") or {}).keys())
                _mnames = " vs ".join(_onames)
                _mtour = matched_game.get("tournament")
                _ct = matched_game.get("commence_time")
                _mcom = _ct.isoformat() if hasattr(_ct, "isoformat") else (str(_ct) if _ct else None)
                _msim = max([_name_sim(asset["asset"], n) for n in _onames] or [0])
            candidates.append({
                "asset": asset["asset"],
                "sport": ev["sport"],
                "price": asset["price"],
                "p_source": src,
                "p_raw": p_pinn if p_pinn is not None else None,
                "event_title": ev["title"],
                "start_time": ev["start_time"],
                "token_id": asset.get("token_id", ""),
                "best_bid": asset.get("best_bid"),
                "best_ask": asset.get("best_ask"),
                "spread": asset.get("spread"),
                "liquidity": asset.get("liquidity"),
                "slug": ev.get("slug", ""),
                "matched_names": _mnames,
                "matched_tournament": _mtour,
                "matched_commence": _mcom,
                "matched_sim": _msim,
            })

    covered = sum(1 for c in candidates if c["p_source"] != "missing")
    print(f"  候选 {len(candidates)} 个，其中赔率覆盖 {covered} 个（{covered*100//max(len(candidates),1)}%）")

    # ========== Step 3.5: 合并世界杯 candidates (2026-06-11, 与网球/NBA同流程) ==========
    try:
        import wc_fetcher
        wc_cands, _wm, _wl, _, _ = wc_fetcher.build_candidates()
        candidates.extend(wc_cands)
        print(f"  + 世界杯 candidates: {len(wc_cands)} 腿 (匹配{_wm}场/对齐{_wl}场)")
    except Exception as _ewc:
        print(f"  ⚠️ 世界杯抓取异常(不影响主流程): {_ewc}")

    # ========== Step 4: v7.2 引擎 ==========
    print("Step 4: v7.2 引擎分析...")
    # 2026-09-29:本金改为按真实总资金(现金+持仓市值)动态取,不再用 config 里写死的 300。
    # 账户跌到 181 时还按 300 下注 = 超额 1.7 倍,单笔曾押到本金的 16%。
    BK = live_bankroll(BANKROLL)
    result = analyze(candidates, BK)

    # ========== Step 4.5: 写入影子账本 ==========
    try:
        init_db()
        written = log_run(result)
        print(f"  影子账本: 已记录 {written} 条")
    except Exception as e:
        print(f"  ⚠️ 影子账本写入失败（不影响推送）: {e}")

    # ========== Step 5: 推送 ==========
    print("Step 5: 推送 Telegram...")
    # ===== 推送去重 (2026-06-04): 同标的当天只推一次, 写库在前不受影响 =====
    import sqlite3 as _sq, datetime as _dt
    _today = _dt.datetime.now().strftime("%Y-%m-%d")
    _approved = result.get("approved", [])
    _new, _supp = [], []
    try:
        _db = _sq.connect("/root/polymarket_data/shadow_book.db"); _cur = _db.cursor()
        for _a in _approved:
            _tk = str(_a.get("token_id") or "")
            _cur.execute("SELECT MAX(pushed_at) FROM candidates WHERE token_id=? AND pushed_at IS NOT NULL", (_tk,))
            _lp = _cur.fetchone()[0]
            if _lp and _lp[:10] == _today:
                _supp.append(_a)
            else:
                _new.append(_a)
        _result_new = dict(result); _result_new["approved"] = _new
        if _new:
            report = format_report(_result_new, BK, odds_quota, health=health)
            if _supp:
                report += f"\n\n(\u53e6\u6709 {len(_supp)} \u4e2a\u4eca\u65e5\u5df2\u63a8\u9001, \u4e0d\u91cd\u590d)"
            _cand_send(report)
            _now = _dt.datetime.now().isoformat()
            for _a in _new:
                _tk = str(_a.get("token_id") or "")
                _cur.execute("UPDATE candidates SET pushed_at=? WHERE id=(SELECT id FROM candidates WHERE token_id=? AND run_timestamp LIKE ? ORDER BY run_timestamp DESC LIMIT 1)", (_now, _tk, _today+"%"))
            _db.commit()
        else:
            # 无新 APPROVED 时发送轻量心跳摘要；只读 DB，不改变策略与写库结果
            try:
                _cur.execute("SELECT MAX(run_timestamp) FROM candidates")
                _last_run = _cur.fetchone()[0]
                _cur.execute("SELECT COUNT(*) FROM candidates WHERE run_timestamp=?", (_last_run,))
                _total_candidates = _cur.fetchone()[0]
                _cur.execute("SELECT status, COUNT(*) FROM candidates WHERE run_timestamp=? GROUP BY status", (_last_run,))
                _status_counts = {str(_r[0]): int(_r[1]) for _r in _cur.fetchall()}
                _cur.execute("SELECT COALESCE(gate, 'NO_GATE'), COUNT(*) FROM candidates WHERE run_timestamp=? AND status='REJECTED' GROUP BY COALESCE(gate, 'NO_GATE') ORDER BY COUNT(*) DESC", (_last_run,))
                _gate_counts = {str(_r[0]): int(_r[1]) for _r in _cur.fetchall()}

                _pending_n = _status_counts.get("PENDING_MANUAL", 0)
                _rejected_n = _status_counts.get("REJECTED", 0)
                _approved_n = _status_counts.get("APPROVED", 0)
                _days_left = (health.get("api_tennis") or {}).get("days_left")

                _gate_text = ", ".join(f"{_g}:{_n}" for _g, _n in _gate_counts.items()) or "无"
                _heartbeat = [
                    "ℹ️ 本轮无新 APPROVED",
                    f"本轮：{_last_run}",
                    f"候选总数：{_total_candidates}",
                    f"待人工审查：{_pending_n}",
                    f"已拦截：{_rejected_n}",
                    f"拒因分布：{_gate_text}",
                    f"今日已推送过：{len(_supp)}",
                ]
                if _approved_n:
                    _heartbeat.append(f"本轮 APPROVED：{_approved_n}（均已推送过）")
                if _days_left is not None:
                    _heartbeat.append(f"API-Tennis：剩 {_days_left} 天")

                _cand_send("\n".join(_heartbeat))
            except Exception as _hb_e:
                print(f"  ⚠️ 心跳摘要生成失败，回退简单提示: {_hb_e}")
                _cand_send(f"ℹ️ 本轮无新标的（{len(_supp)} 个今日已推送过）")
        _db.close()
    except Exception as _e:
        print(f"  \u26a0\ufe0f \u63a8\u9001\u53bb\u91cd\u5f02\u5e38\uff0c\u56de\u9000\u6574\u4efd\u63a8\u9001: {_e}")
        report = format_report(result, BK, odds_quota, health=health)
        _cand_send(report)

    elapsed = (datetime.now() - start_time).total_seconds()
    print(f"[完成] 耗时 {elapsed:.1f}s")
    print(f"  执行 {len(result['approved'])} 个 | "
          f"拦截 {len(result['rejected'])} 个 | "
          f"人工审查 {len(result['pending_manual'])} 个")
    # ========== Step 6: 触发自动下单 (2026-06-05 速度优先: 推送完立刻下单, 在报警之前) ==========
    try:
        import subprocess as _sp
        _logf = open("/root/polymarket_bot/auto_trade.log", "a")
        _sp.run(["/root/polymarket_bot/.venv-clob/bin/python",
                 "/root/polymarket_bot/auto_trade.py", "--execute"],
                cwd="/root/polymarket_bot", timeout=120,
                stdout=_logf, stderr=_sp.STDOUT)
        _logf.close()
        print("  ✓ 已触发自动下单")
    except Exception as _e7:
        print(f"  ⚠️ 自动下单触发异常(不影响主流程): {_e7}")
    # ========== Step 7: 报警检查 (2026-05-27, 挪到下单后) ==========
    try:
        import sys as _sys; _sys.stdout.flush()
        from alert import run_alerts
        run_alerts(pm_event_count=len(pm_events))
    except Exception as e:
        print(f"  ⚠️ 报警模块异常 (不影响主流程): {e}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        err = f"{e}\n\n{traceback.format_exc()}"
        print(f"[致命错误] {err}")
        try:
            send_error(err)
        except Exception:
            pass
        sys.exit(1)
