"""
API-Tennis 赔率抓取（主力赔率源）
覆盖 ATP/WTA 主巡 + Challenger + ITF
单次调用返回当日全部比赛 + 9家 bookmaker 赔率
按 BOOKMAKER_PRIORITY 优先级取价 -> 去 vig -> 真实概率
"""
import re
import time
import requests
from datetime import datetime, timezone, timedelta
from config import API_TENNIS_KEY, API_TENNIS_EXPIRES, BOOKMAKER_PRIORITY

API_BASE = "https://api.api-tennis.com/tennis/"

# 2026-09-20:对端 502 抽一下就让整轮瞎跑(当天 3 轮覆盖 0%、32 轮低于 30%,还响了 4 次报警 F)
RETRY_STATUS = (429, 500, 502, 503, 504)
# 09-22 晚:对端变慢,赛程接口 58 秒才返回,原来 30 秒超时 x 3 次 = 必败且一轮拖 6-7 分钟。
# 改为读超时 90 秒、最多 2 次;main.py 另有 flock,慢了只会跳过下一轮,不会两轮并行。
MAX_TRIES = 2
TIMEOUT = (30, 90)   # (连接含 TLS 握手, 读取) 秒;09-22 晚握手就要 10 秒以上,连接别低于旧值 30
BACKOFF_SEC = (2, 5)


def _mask(s):
    """往日志和异常里走的文本一律先把 key 抹掉(502 报错会把整条 URL 打出来)"""
    return re.sub(r"(APIkey=)[A-Za-z0-9]+", r"\1***", str(s))

# 用于调用方查询
def get_expiry_days_left():
    """返回 API-Tennis 试用/订阅到期还剩多少天（负数=已过期）"""
    try:
        expiry = datetime.strptime(API_TENNIS_EXPIRES, "%Y-%m-%d")
        today = datetime.now()
        return (expiry - today).days
    except Exception:
        return None


def _fetch_raw(method, date_start, date_stop):
    """统一的 API 调用，返回 result 字段；失败 raise"""
    params = {
        "method": method,
        "APIkey": API_TENNIS_KEY,
        "date_start": date_start,
        "date_stop": date_stop,
    }
    last_err = None
    for attempt in range(1, MAX_TRIES + 1):
        try:
            r = requests.get(API_BASE, params=params, timeout=TIMEOUT)
            if r.status_code in RETRY_STATUS:
                raise requests.HTTPError("HTTP %d %s" % (r.status_code, r.reason))
            if 400 <= r.status_code < 500:
                # 401/403 这类是确定性拒绝,重试没用;带上 HTTP 403 字样让报警 A 能认出来
                raise RuntimeError("API-Tennis %s 被拒绝(HTTP %d),不重试: %s"
                                   % (method, r.status_code, _mask(r.text)[:120]))
            r.raise_for_status()
            data = r.json()
            if data.get("success") != 1:
                # 2026-09-03 补上真正的额度/订阅失效检测。
                # config.py 里注明「以 cod=1006 实时检测为准」,但代码里从来没实现过。
                _res = str(data.get("result") or "")
                _cod = str(data.get("cod") or data.get("code") or "")
                if "1006" in _cod or "1006" in _res or any(
                        k in _res.lower() for k in ("limit", "quota", "subscription", "expired", "payment")):
                    # 确定性错误:重试没用,直接抛给报警 A
                    raise RuntimeError("API-Tennis 额度/订阅失效(cod=%s): %s" % (_cod, _res[:120]))
                raise RuntimeError("API-Tennis %s 失败: %s" % (method, _mask(data)[:200]))
            return data.get("result")
        except (requests.RequestException, ValueError) as e:
            # 网络层抖动/5xx/JSON 解析失败 -> 可重试
            last_err = e
            if attempt < MAX_TRIES:
                wait = BACKOFF_SEC[attempt - 1]
                print("  [API-Tennis] %s 第 %d 次失败(%s),%d 秒后重试"
                      % (method, attempt, _mask(e)[:90], wait))
                time.sleep(wait)
    raise RuntimeError("API-Tennis %s 连续 %d 次失败: %s"
                       % (method, MAX_TRIES, _mask(last_err)[:160]))


def _pick_bookmaker_prices(home_odds, away_odds):
    """
    按优先级从多家 bookmaker 中取 (home_price, away_price, source_name)
    必须两边都有该 bookmaker 的报价才算有效
    返回 (home_decimal, away_decimal, source_name) 或 (None, None, None)
    """
    for bm in BOOKMAKER_PRIORITY:
        h = home_odds.get(bm)
        a = away_odds.get(bm)
        if h and a:
            try:
                hf = float(h)
                af = float(a)
                if hf > 1.0 and af > 1.0:
                    return hf, af, bm
            except (ValueError, TypeError):
                continue
    return None, None, None


def _devig(home_decimal, away_decimal):
    """两边归一化去 vig，返回 (prob_home, prob_away, vig)"""
    ph_raw = 1.0 / home_decimal
    pa_raw = 1.0 / away_decimal
    total = ph_raw + pa_raw
    return ph_raw / total, pa_raw / total, total - 1.0


def _parse_commence_time(event_date, event_time):
    """
    API-Tennis 的时间是 UTC（已通过实测验证：
    Alcaraz 4-14 Barcelona 16:10 API-Tennis = Polymarket 14:00 UTC 开始的对应时间，
    但实际测试中发现 API 时间与赛程公告时间差异小于 1 小时，视为 UTC 处理）
    
    更安全的做法：把它当 UTC 解析，下游再和 Polymarket 的 UTC 时间对比容错
    """
    try:
        dt_str = f"{event_date}T{event_time}:00"
        dt = datetime.fromisoformat(dt_str)
        return dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def fetch_odds(sport):
    """
    主入口，签名兼容原 pinnacle_fetcher.fetch_pinnacle_odds()
    
    参数：sport = "TENNIS" | "NBA"
    返回：(games_list, quota_info)
        games_list = [
            {
                "home": "Gabriel Diallo",
                "away": "Vitaliy Sachko",
                "commence_time": datetime (UTC),
                "outcomes": {"Gabriel Diallo": 0.73, "Vitaliy Sachko": 0.27},
                "vig": 0.03,
                "source_bookmaker": "Pncl",
                "tournament": "Busan",
            },
            ...
        ]
        quota_info = {"remaining": "∞ (API-Tennis)", "used": "?", "days_left": 14}
    
    NBA：API-Tennis 只有网球，NBA 直接返回 [] -> 由老 pinnacle_fetcher 兜底
    """
    if sport != "TENNIS":
        return [], {"remaining": "N/A", "used": 0, "days_left": None, "note": "API-Tennis 只有网球"}
    
    # 查今天和明天两天，防止时区边界漏场
    today_utc = datetime.now(timezone.utc).date()
    tomorrow_utc = today_utc + timedelta(days=1)
    
    all_games = []
    seen_event_keys = set()
    
    for date_obj in [today_utc, tomorrow_utc]:
        date_str = date_obj.strftime("%Y-%m-%d")
        try:
            fixtures_raw = _fetch_raw("get_fixtures", date_str, date_str) or []
            odds_raw = _fetch_raw("get_odds", date_str, date_str) or {}
        except Exception as e:
            # 某一天失败不影响另一天
            print(f"[警告] API-Tennis {date_str} 失败: {e}")
            continue
        
        fixtures_map = {}
        for f in fixtures_raw:
            # 跳过双打
            if "Doubles" in str(f.get("event_type_type", "")):
                continue
            fixtures_map[str(f.get("event_key", ""))] = f
        
        for match_id, o in odds_raw.items():
            match_id = str(match_id)
            if match_id in seen_event_keys:
                continue
            fx = fixtures_map.get(match_id)
            if not fx:
                continue
            
            ha = o.get("Home/Away", {})
            home_odds = ha.get("Home", {})
            away_odds = ha.get("Away", {})
            if not home_odds or not away_odds:
                continue
            
            hf, af, source = _pick_bookmaker_prices(home_odds, away_odds)
            if hf is None:
                continue
            
            prob_h, prob_a, vig = _devig(hf, af)
            
            game = {
                "home": fx.get("event_first_player", ""),
                "away": fx.get("event_second_player", ""),
                "commence_time": _parse_commence_time(fx.get("event_date"), fx.get("event_time")),
                "outcomes": {
                    fx.get("event_first_player", ""): prob_h,
                    fx.get("event_second_player", ""): prob_a,
                },
                "vig": vig,
                "source_bookmaker": source,
                "tournament": fx.get("tournament_name", ""),
            }
            all_games.append(game)
            seen_event_keys.add(match_id)
    
    quota_info = {
        "remaining": "∞ (API-Tennis 按账号配额)",
        "used": 0,
        "days_left": get_expiry_days_left(),
    }
    return all_games, quota_info


if __name__ == "__main__":
    print("=" * 70)
    print(f"API-Tennis 到期剩余: {get_expiry_days_left()} 天")
    print("=" * 70)
    
    games, quota = fetch_odds("TENNIS")
    print(f"\n抓到 {len(games)} 场网球比赛（带赔率 + 去 vig 概率）")
    
    # 按 bookmaker 来源分布
    from collections import Counter
    src_counter = Counter(g["source_bookmaker"] for g in games)
    print(f"\nBookmaker 来源分布:")
    for src, cnt in src_counter.most_common():
        print(f"  {src:15s} {cnt} 场")
    
    # 按赛事分布
    tour_counter = Counter(g["tournament"] for g in games)
    print(f"\n赛事分布（前 15）:")
    for tn, cnt in tour_counter.most_common(15):
        print(f"  {tn:30s} {cnt} 场")
    
    # 展示 5 场
    print(f"\n示例（前 5 场）:")
    for g in games[:5]:
        print(f"\n  [{g['tournament']}] {g['home']} vs {g['away']}")
        print(f"    开赛（UTC）: {g['commence_time']}")
        print(f"    来源: {g['source_bookmaker']} (vig={g['vig']:.1%})")
        for name, prob in g["outcomes"].items():
            print(f"    {name}: {prob:.1%}")
