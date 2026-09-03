"""
Pinnacle 赔率抓取（通过 The Odds API）
免费档 500 次/月，每天跑一次最多用 3-5 次
"""
import requests
from config import ODDS_API_KEY

# 2026-09-03 备用 key 池:当前 key 额度耗尽(401/429)自动切换到下一把。
# 由徐宇凡提供,均已实测有效。用完可继续追加。
ODDS_KEY_POOL = [
    ODDS_API_KEY,
    "6b4c679ec912fbb2a32fdf0f690bad26",
    "c000cc3e5017cc3dd685888ae8e932da",
    "00d958a552c047157146e01ff97886e8",
]
_key_idx = 0


def _current_key():
    return ODDS_KEY_POOL[_key_idx % len(ODDS_KEY_POOL)]


def _rotate_key():
    global _key_idx
    _key_idx += 1
    print("   [Odds API] 额度耗尽,切换到第 %d 把 key" % (_key_idx + 1))
    return _current_key()
import datetime as _dtmod


ODDS_API_BASE = "https://api.the-odds-api.com/v4/sports"

# 运动代码映射（The Odds API 的命名）
# v8.9: The Odds API 的 tennis 是按赛事分别 key,旧的 _singles 已不存在
# 列出所有可能的 tennis key,运行时由 _resolve_active_keys 过滤出当前活跃的
TENNIS_ATP_CANDIDATES = [
    "tennis_atp_italian_open", "tennis_atp_french_open", "tennis_atp_madrid_open",
    "tennis_atp_monte_carlo_masters", "tennis_atp_miami_open", "tennis_atp_indian_wells",
    "tennis_atp_canadian_open", "tennis_atp_cincinnati_open", "tennis_atp_us_open",
    "tennis_atp_china_open", "tennis_atp_shanghai_masters", "tennis_atp_paris_masters",
    "tennis_atp_aus_open_singles", "tennis_atp_wimbledon",
    "tennis_atp_dubai", "tennis_atp_qatar_open", "tennis_atp_munich",
    "tennis_atp_barcelona_open",
]
TENNIS_WTA_CANDIDATES = [
    "tennis_wta_italian_open", "tennis_wta_french_open", "tennis_wta_madrid_open",
    "tennis_wta_miami_open", "tennis_wta_indian_wells", "tennis_wta_charleston_open",
    "tennis_wta_canadian_open", "tennis_wta_cincinnati_open", "tennis_wta_us_open",
    "tennis_wta_china_open", "tennis_wta_wuhan_open",
    "tennis_wta_aus_open_singles", "tennis_wta_wimbledon",
    "tennis_wta_dubai", "tennis_wta_qatar_open", "tennis_wta_stuttgart_open",
]

_active_keys_cache = None

def _resolve_active_keys():
    """调一次 sports list,返回当前赛季活跃的 sport_key 集合"""
    global _active_keys_cache
    if _active_keys_cache is not None:
        return _active_keys_cache
    try:
        r = requests.get(f"{ODDS_API_BASE}", 
                         params={"apiKey": ODDS_API_KEY, "all": "false"}, timeout=20)
        if r.status_code == 200:
            _active_keys_cache = {s["key"] for s in r.json() if s.get("active")}
            return _active_keys_cache
    except Exception as e:
        print(f"[警告] sports list 拉取失败: {e}")
    _active_keys_cache = set()
    return _active_keys_cache

def _get_sport_keys(sport):
    """返回当前活跃的 sport_key 列表"""
    if sport == "NBA":
        return ["basketball_nba"]
    if sport == "TENNIS":
        active = _resolve_active_keys()
        if not active:
            return []
        candidates = TENNIS_ATP_CANDIDATES + TENNIS_WTA_CANDIDATES
        return [k for k in candidates if k in active]
    return []

# 老 SPORT_KEYS 保留只为向后兼容,新代码不再使用
SPORT_KEYS = {
    "TENNIS": [],  # 改用 _get_sport_keys("TENNIS")
    "NBA": ["basketball_nba"],
}


def fetch_pinnacle_odds(sport):
    """
    抓取指定运动的所有比赛的 Pinnacle 赔率
    返回格式：
    [
        {
            "home": "Gabriel Diallo",
            "away": "Vitaliy Sachko",
            "commence_time": "...",
            "home_prob": 0.73,    # 去 vig 后的真实概率
            "away_prob": 0.27,
        }, ...
    ]
    """
    # ── 2026-08-20 额度门控 ──────────────────────────────────────────────
    # the-odds-api 免费版 500 次/月。原先 main.py 每跑必调,逼得 cron 只能跑
    # 17 次/天(CST 01:00-07:00 是抓取盲区,7 小时不看盘)。
    # 但实测近 30 天 p_source=pinnacle 只贡献 6/512 条 APPROVED(1.2%),
    # 为这 1.2% 牺牲 7 小时覆盖不划算。
    # ⚠️ credit 按 sport_key × region 计费,不是每请求算 1 次。当前活跃 key =
    # 2 个网球(Cincinnati ATP+WTA)+ 1 个 NBA = 每跑 3 credits(日志实测 197→194→191)。
    # 每 2 小时会是 12 跑/天 × 3 = 1080/月,爆额度;每 6 小时 = 4 跑/天 × 3 = 360/月,
    # 同时 cron 可以铺满 24 小时,盲区消失。
    # 恢复原样:把 EVERY_N_HOURS 改回 1,并把 cron 改回 17 行。
    # 2026-09-03 v2:改成「按需抓」——Poly 扫到新盘且没赔率时才调,
    # 跟上盘节奏同步,不再拍脑袋定固定间隔。两道保险:
    #   1) 距上次真实调用 < MIN_GAP_MIN 分钟 -> 跳过(防暴烧)
    #   2) 本轮新 token 数 < NEW_TOKEN_TRIGGER -> 跳过(没新盘就不用刷)
    # 额度耗尽自动轮换到下一把 key。
    MIN_GAP_MIN = 30
    NEW_TOKEN_TRIGGER = 10
    _stamp = "/root/polymarket_bot/.pinnacle_last_call"
    import time as _t
    try:
        with open(_stamp) as _f:
            _last = float(_f.read().strip())
    except Exception:
        _last = 0.0
    if _t.time() - _last < MIN_GAP_MIN * 60:
        return [], None
    # 本轮有多少个 Polymarket token 是库里没见过的新盘
    try:
        import sqlite3 as _sq, os as _os
        _newtok = int(_os.environ.get("PM_NEW_TOKENS", "-1"))
    except Exception:
        _newtok = -1
    if _newtok >= 0 and _newtok < NEW_TOKEN_TRIGGER:
        return [], None
    try:
        with open(_stamp, "w") as _f:
            _f.write(str(_t.time()))
    except Exception:
        pass
    # ─────────────────────────────────────────────────────────────────────
    sport_keys = _get_sport_keys(sport)
    if not sport_keys:
        return [], None

    all_games = []
    r = None
    for key in sport_keys:
        url = f"{ODDS_API_BASE}/{key}/odds"
        games = None
        # 2026-09-03: 401/429 不再直接 raise,改为轮换到下一把 key 重试,
        # 池里全部用尽才放弃(返回已抓到的部分,不中断主流程)。
        for _attempt in range(len(ODDS_KEY_POOL)):
            params = {
                "apiKey": _current_key(),
                "regions": "eu",            # Pinnacle 在 eu 区域
                "markets": "h2h",           # 胜负盘
                "oddsFormat": "decimal",
                "bookmakers": "pinnacle",   # 只要 Pinnacle
            }
            try:
                r = requests.get(url, params=params, timeout=30)
                if r.status_code in (401, 429):
                    _rotate_key()
                    continue
                r.raise_for_status()
                games = r.json()
                break
            except Exception as e:
                print(f"[警告] {key} 抓取失败: {e}")
                break
        if games is None:
            continue

        for g in games:
            parsed = _parse_game(g)
            if parsed:
                all_games.append(parsed)

    # 检查剩余额度
    remaining = _check_quota(r) if r else None
    return all_games, remaining


def _parse_game(game):
    """从 Odds API 返回解析单场比赛的 Pinnacle 概率"""
    bookmakers = game.get("bookmakers", [])
    pinn = next((b for b in bookmakers if b.get("key") == "pinnacle"), None)
    if not pinn:
        return None

    markets = pinn.get("markets", [])
    h2h = next((m for m in markets if m.get("key") == "h2h"), None)
    if not h2h:
        return None

    outcomes = h2h.get("outcomes", [])
    if len(outcomes) != 2:
        return None

    try:
        decimal_a = float(outcomes[0]["price"])
        decimal_b = float(outcomes[1]["price"])
    except (KeyError, ValueError, TypeError):
        return None

    # 去 vig：两边概率归一化
    prob_a_raw = 1 / decimal_a
    prob_b_raw = 1 / decimal_b
    total = prob_a_raw + prob_b_raw
    prob_a = prob_a_raw / total
    prob_b = prob_b_raw / total

    return {
        "home": game.get("home_team", ""),
        "away": game.get("away_team", ""),
        "commence_time": game.get("commence_time", ""),
        "outcomes": {
            outcomes[0]["name"]: prob_a,
            outcomes[1]["name"]: prob_b,
        },
        "vig": total - 1,  # vig 大小参考
    }


def _check_quota(response):
    """从响应头读取剩余额度"""
    try:
        return {
            "remaining": int(response.headers.get("x-requests-remaining", 0)),
            "used": int(response.headers.get("x-requests-used", 0)),
        }
    except Exception:
        return None


if __name__ == "__main__":
    for sport in ["TENNIS", "NBA"]:
        print(f"\n=== {sport} ===")
        games, quota = fetch_pinnacle_odds(sport)
        print(f"抓到 {len(games)} 场")
        for g in games[:3]:
            print(f"  {g['home']} vs {g['away']}")
            for name, p in g["outcomes"].items():
                print(f"    {name}: {p:.3f}")
        if quota:
            print(f"额度：已用 {quota['used']}，剩余 {quota['remaining']}")
