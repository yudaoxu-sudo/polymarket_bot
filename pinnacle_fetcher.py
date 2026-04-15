"""
Pinnacle 赔率抓取（通过 The Odds API）
免费档 500 次/月，每天跑一次最多用 3-5 次
"""
import requests
from config import ODDS_API_KEY


ODDS_API_BASE = "https://api.the-odds-api.com/v4/sports"

# 运动代码映射（The Odds API 的命名）
SPORT_KEYS = {
    "TENNIS": ["tennis_atp_singles", "tennis_wta_singles"],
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
    sport_keys = SPORT_KEYS.get(sport, [])
    if not sport_keys:
        return []

    all_games = []
    for key in sport_keys:
        url = f"{ODDS_API_BASE}/{key}/odds"
        params = {
            "apiKey": ODDS_API_KEY,
            "regions": "eu",            # Pinnacle 在 eu 区域
            "markets": "h2h",           # 胜负盘
            "oddsFormat": "decimal",
            "bookmakers": "pinnacle",   # 只要 Pinnacle
        }
        try:
            r = requests.get(url, params=params, timeout=30)
            if r.status_code == 401:
                raise RuntimeError(f"Odds API Key 无效或已过期")
            if r.status_code == 429:
                raise RuntimeError(f"Odds API 配额用尽")
            r.raise_for_status()
            games = r.json()
        except RuntimeError:
            raise
        except Exception as e:
            # 某个 sport_key 请求失败不影响其他
            print(f"[警告] {key} 抓取失败: {e}")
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
