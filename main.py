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
from db_logger import log_run, init_db
from telegram_push import send, send_error, format_report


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
        print(f"  API-Tennis: {len(tennis_odds)} 场网球（到期剩 {days_left} 天）")
        
        if days_left is not None and days_left < 0:
            health["api_tennis"] = {"status": "EXPIRED", "detail": f"已过期 {-days_left} 天", "days_left": days_left}
        elif days_left is not None and days_left <= 3:
            health["api_tennis"] = {"status": "WARN", "detail": f"{len(tennis_odds)} 场 | ⚠️ 到期仅剩 {days_left} 天", "days_left": days_left}
        else:
            health["api_tennis"] = {"status": "OK", "detail": f"{len(tennis_odds)} 场 | 到期剩 {days_left} 天", "days_left": days_left}
    except Exception as e:
        health["api_tennis"] = {"status": "FAIL", "detail": str(e)[:200], "days_left": get_expiry_days_left()}
        print(f"  ⚠️ API-Tennis 失败: {e}")
        # 不 return，继续走 NBA + 人工审查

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
        p_a, game_a = find_pinnacle_match(asset_a["asset"], odds_pool, asset_b["asset"])
        p_b, game_b = find_pinnacle_match(asset_b["asset"], odds_pool, asset_a["asset"])

        for asset, p_pinn, matched_game in [(asset_a, p_a, game_a), (asset_b, p_b, game_b)]:
            src = "missing"
            if p_pinn is not None and matched_game:
                src = matched_game.get("source_bookmaker", "pinnacle") or "pinnacle"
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
            })

    covered = sum(1 for c in candidates if c["p_source"] != "missing")
    print(f"  候选 {len(candidates)} 个，其中赔率覆盖 {covered} 个（{covered*100//max(len(candidates),1)}%）")

    # ========== Step 4: v7.2 引擎 ==========
    print("Step 4: v7.2 引擎分析...")
    result = analyze(candidates, BANKROLL)

    # ========== Step 4.5: 写入影子账本 ==========
    try:
        init_db()
        written = log_run(result)
        print(f"  影子账本: 已记录 {written} 条")
    except Exception as e:
        print(f"  ⚠️ 影子账本写入失败（不影响推送）: {e}")

    # ========== Step 5: 推送 ==========
    print("Step 5: 推送 Telegram...")
    report = format_report(result, BANKROLL, odds_quota, health=health)
    send(report)

    elapsed = (datetime.now() - start_time).total_seconds()
    print(f"[完成] 耗时 {elapsed:.1f}s")
    print(f"  执行 {len(result['approved'])} 个 | "
          f"拦截 {len(result['rejected'])} 个 | "
          f"人工审查 {len(result['pending_manual'])} 个")
    # ========== Step 6: 报警检查 (2026-05-27) ==========
    try:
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
