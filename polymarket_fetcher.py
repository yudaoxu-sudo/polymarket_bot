"""Polymarket 赛程抓取 v5"""
import requests
import json
from datetime import datetime, timezone, timedelta
from config import MIN_MINUTES_BEFORE_START, MIN_POLYMARKET_VOLUME

GAMMA_API = "https://gamma-api.polymarket.com/events"
ET_TZ = timezone(timedelta(hours=-4))

SPORT_TAGS = {
    "TENNIS_ATP": ("tag_id", 864),
    "TENNIS_WTA": ("tag_id", 102123),
    "NBA": ("tag_id", 745),
    "TENNIS_ATP_SERIES": ("series_id", 10365),
    "TENNIS_WTA_SERIES": ("series_id", 10366),
    "NBA_SERIES": ("series_id", 10345),
}

SEASONAL_KEYWORDS = ["champion", "mvp", "draft", "rookie of the year",
    "winner", "playoffs", "all-star", "western conference",
    "eastern conference", "defensive player", "sixth man",
    "most improved", "clutch player"]


def _polymarket_today_window_utc():
    """从当前时刻往后看 48 小时(平衡:覆盖 NBA 季后赛隔天比赛 + 控制样本膨胀)"""
    now_utc = datetime.now(timezone.utc)
    end_utc = now_utc + timedelta(hours=48)
    return now_utc, end_utc


def _is_real_match(title):
    if not title:
        return False
    t = title.lower()
    if " vs" not in t and " vs." not in t and " at " not in t:
        return False
    for kw in SEASONAL_KEYWORDS:
        if kw in t:
            return False
    return True


def _parse_time(time_str):
    if not time_str:
        return None
    try:
        return datetime.fromisoformat(time_str.replace("Z", "+00:00"))
    except Exception:
        return None


def _is_overunder_market(outcomes):
    """判断是否为大小分/总分盘（非胜负盘）"""
    names = [str(o).lower().strip() for o in outcomes]
    for n in names:
        if n.startswith("over") or n.startswith("under"):
            return True
        if n in {"yes", "no"}:
            return True
    return False


def _is_moneyline_question(question, event_title):
    """
    判断这个 market 是不是纯胜负盘（moneyline），而非让分/大小分/半场/球员数据
    
    规则：
    - question 里包含 spread/1h/first half/second half/o/u/points/rebounds/assists → 不是
    - 首选：question 严格等于 event_title（或 event_title + ":" 这种简单变体）
    - 次选：question 是 event_title 的子串 且 不含以下关键词
    """
    if not question:
        return False
    q = question.lower().strip()
    title = (event_title or "").lower().strip()
    
    # 黑名单关键词：出现任一就绝对不是胜负盘
    BLACKLIST = [
        "spread", "1h ", "1h:", "1st half", "2nd half", "first half", "second half",
        "o/u", "over/under", "points", "rebounds", "assists", "steals", "blocks",
        "double-double", "triple-double", "threes", "3-pointer", "first to",
        "margin of victory", "will ", "correct score", "handicap", "quarter",
    ]
    for kw in BLACKLIST:
        if kw in q:
            return False
    
    # 首选：question == title (或 "title:" 这种)
    if q == title or q == title + ":" or q.rstrip(":") == title:
        return True
    
    # 次选：没有黑名单关键词 + question 基本就是 title（简短）
    if title and title in q and len(q) <= len(title) + 5:
        return True
    
    return False


def _extract_markets(ev):
    """
    提取胜负盘 (moneyline)，严格排除让分/大小分/球员数据盘
    用 question 字段 + event_title 匹配判断
    """
    event_title = ev.get("title", "") or ""
    moneyline_markets = []      # 明确是 moneyline 的
    fallback_markets = []       # 只通过 outcomes 过滤的（次选）
    
    for m in ev.get("markets", []):
        question = m.get("question", "") or ""
        outcomes_str = m.get("outcomes", "[]") or "[]"
        prices_str = m.get("outcomePrices", "[]") or "[]"
        token_ids_str = m.get("clobTokenIds", "[]") or "[]"
        try:
            outcomes = json.loads(outcomes_str) if isinstance(outcomes_str, str) else outcomes_str
            prices = json.loads(prices_str) if isinstance(prices_str, str) else prices_str
            token_ids = json.loads(token_ids_str) if isinstance(token_ids_str, str) else token_ids_str
        except Exception:
            continue
        if len(outcomes) != 2 or len(prices) != 2:
            continue
        if _is_overunder_market(outcomes):
            continue
        # 过滤：market 累计交易量 ≤ 阈值视为纯空气市场
        try:
            mvol = float(m.get("volumeNum") or m.get("volume") or 0)
            if mvol <= MIN_POLYMARKET_VOLUME:
                continue
        except (ValueError, TypeError):
            continue
        
        # 抓流动性字段（v8.8 新增）
        try:
            best_bid = float(m.get("bestBid")) if m.get("bestBid") is not None else None
            best_ask = float(m.get("bestAsk")) if m.get("bestAsk") is not None else None
            mkt_spread = float(m.get("spread")) if m.get("spread") is not None else None
            mkt_liquidity = float(m.get("liquidity")) if m.get("liquidity") is not None else None
        except (ValueError, TypeError):
            best_bid = best_ask = mkt_spread = mkt_liquidity = None
        
        pair = []
        for i, (name, price) in enumerate(zip(outcomes, prices)):
            try:
                p = float(price)
                if 0.02 < p < 0.98:
                    # ── 2026-08-21 修正:盘口价必须按 outcome 翻面 ──────────────
                    # gamma 的 bestBid/bestAsk 挂在 market 对象上,只对应第 0 个
                    # outcome。原代码把同一组值写给了两个 outcome,导致其中一个
                    # 的盘口价完全是对手方的。实测 20562 场比赛两个 outcome 的
                    # best_ask 完全相同,0 场不同 —— 也就是一半的候选盘口价是错的。
                    # 例:Dominko price 0.605 bid 0.60 ask 0.61 (对)
                    #    La Vela price 0.395 bid 0.60 ask 0.61 (错,应为 0.39/0.40)
                    # outcome 1 的盘口 = 1 减去 outcome 0 的另一侧。
                    # 注:此字段仅用于分析与推送展示;engine 不读它,auto_trade 下单
                    #    用的是实时 CLOB 的 client.get_price(token),不受影响。
                    if i == 0:
                        o_bid, o_ask = best_bid, best_ask
                    else:
                        o_bid = (1.0 - best_ask) if best_ask is not None else None
                        o_ask = (1.0 - best_bid) if best_bid is not None else None
                    pair.append({
                        "asset": name.strip(),
                        "price": p,
                        "token_id": token_ids[i] if i < len(token_ids) else "",
                        "best_bid": o_bid,
                        "best_ask": o_ask,
                        "spread": mkt_spread,
                        "liquidity": mkt_liquidity,
                    })
            except (ValueError, TypeError):
                continue
        if len(pair) != 2:
            continue
        
        # 关键判断：这个 market 是不是真正的胜负盘
        if _is_moneyline_question(question, event_title):
            moneyline_markets.append(pair)
        else:
            fallback_markets.append(pair)
    
    # 严格优先：只有明确是 moneyline 的才返回
    if moneyline_markets:
        return moneyline_markets[0]
    
    # 如果完全找不到 moneyline，整个 event 跳过（返回空）
    # 不再 fallback 到 spread / player props —— 避免错误信号
    return []


def _fetch_one_sport(query_param):
    param_type, param_value = query_param
    params = {param_type: param_value, "active": "true", "closed": "false", "limit": 500}
    try:
        r = requests.get(GAMMA_API, params=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        events = data if isinstance(data, list) else data.get("events", [])
        # v8.9: 过滤已结束/进行中的比赛(2026-05-07 事故修复)
        events = [e for e in events if not e.get("ended") and not e.get("live")]
        return events
    except Exception as e:
        raise RuntimeError(f"{param_type}={param_value} 请求失败: {e}")


def fetch_polymarket_events():
    now = datetime.now(timezone.utc)
    _, end_window = _polymarket_today_window_utc()

    raw_events = []
    for sport_label, query_param in SPORT_TAGS.items():
        sport = "TENNIS" if sport_label.startswith("TENNIS") else "NBA"
        events = _fetch_one_sport(query_param)
        for ev in events:
            ev["_sport"] = sport
        raw_events.extend(events)

    results = []
    seen_ids = set()
    for ev in raw_events:
        ev_id = ev.get("id")
        if ev_id in seen_ids:
            continue
        seen_ids.add(ev_id)
        title = ev.get("title", "") or ""
        if not _is_real_match(title):
            continue
        markets_list = ev.get("markets", [])
        game_start = None
        if markets_list:
            gst = markets_list[0].get("gameStartTime") or ""
            if gst.endswith("+00"):
                gst = gst + ":00"
            game_start = gst
        start = _parse_time(game_start or ev.get("startTime") or ev.get("startDate"))
        if not start:
            continue
        minutes_to_start = (start - now).total_seconds() / 60
        if minutes_to_start < MIN_MINUTES_BEFORE_START:
            continue
        if start > end_window:
            continue
        markets = _extract_markets(ev)
        if len(markets) < 2:
            continue
        results.append({
            "event_id": ev_id,
            "title": title,
            "sport": ev.get("_sport", "TENNIS"),
            "start_time": start,
            "markets": markets,
            "slug": ev.get("slug", ""),
        })

    results.sort(key=lambda x: x["start_time"])
    return results


if __name__ == "__main__":
    events = fetch_polymarket_events()
    print(f"抓到 {len(events)} 场未开赛比赛")
    tennis = [e for e in events if e["sport"] == "TENNIS"]
    nba = [e for e in events if e["sport"] == "NBA"]
    print(f"  网球: {len(tennis)} 场")
    print(f"  NBA: {len(nba)} 场")
    print()
    for e in events[:15]:
        print(f"[{e['sport']}] {e['title']}")
        print(f"    {e['start_time']}")
        for m in e["markets"]:
            print(f"    {m['asset']}: {int(m['price']*100)}¢")
        print()
