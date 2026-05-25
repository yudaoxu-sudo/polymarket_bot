"""
settle_auto.py - 自动赛果回填
每天 09:00 / 17:00 / 23:00 由 cron 触发
从数据库读所有 PENDING 且比赛已结束超过 4 小时的记录
- 网球：通过 API-Tennis 的 get_fixtures 查 event_status + event_winner
- NBA：通过 The Odds API 的 /scores 端点查比分
写回 outcome = WIN / LOSS / REFUND / PENDING
"""
import sys
import requests
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import API_TENNIS_KEY, ODDS_API_KEY
from db_logger import _get_conn

TENNIS_API_BASE = "https://api.api-tennis.com/tennis/"
ODDS_API_BASE = "https://api.the-odds-api.com/v4/sports"

MIN_HOURS_AFTER_START = 4
FINISHED_STATUSES = {"Finished"}
REFUND_STATUSES = {"Walkover", "Cancelled", "Canceled", "W.O.", "Abandoned"}
RESOLVE_BY_POLYMARKET_STATUSES = {"Retired", "Interrupted"}


# ========== 轻量名字匹配 ==========
def _normalize_name(name):
    if not name:
        return ""
    s = name.lower()
    for ch in [".", "'", ","]:
        s = s.replace(ch, "")
    s = s.replace("-", " ")
    return " ".join(s.split())


def _expand_initials(name):
    """把 'F. Sun' / 'F Sun' / 'F.Sun' 展开成 ('f', 'sun') 这样的元组"""
    n = _normalize_name(name)
    parts = n.split()
    if not parts:
        return ()
    return tuple(parts)




def _name_similarity(a, b):
    """
    V3：支持双姓（西语/葡语常见）。
    规则：
    - 完全相同 / 子串：高分
    - 姓的集合有交集（至少 1 个姓词相同，长度 >=2）→ 结合首字母判断
    - 拉丁双姓场景：例如 "Ruth Roura" vs "R. Roura Llaverias"，Roura 在双方都出现 → 算同一人
    """
    na, nb = _normalize_name(a), _normalize_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return 0.92
    
    parts_a = _expand_initials(a)
    parts_b = _expand_initials(b)
    if not parts_a or not parts_b:
        return 0.0
    
    # 把"姓"定义为去掉首字母缩写之后的所有词
    # 首字母缩写 = 长度 1 或者 长度 2 且以 "." 结尾（但点已被 normalize 去掉，所以只看长度 1）
    def surnames(parts):
        return set(p for p in parts if len(p) >= 2)
    def initials(parts):
        return [p for p in parts if len(p) == 1]
    
    sur_a = surnames(parts_a)
    sur_b = surnames(parts_b)
    init_a = initials(parts_a)
    init_b = initials(parts_b)
    
    # 姓集合交集 —— 最关键的判断
    common = sur_a & sur_b
    if not common:
        # 兜底：退回旧逻辑（最后一个词相等）
        if parts_a[-1] == parts_b[-1] and len(parts_a[-1]) >= 2:
            common = {parts_a[-1]}
    
    if common:
        # 姓能对上 → 再看名/首字母
        # 构造"名"集合（排除 common 里的词）
        first_a_words = [p for p in parts_a if p not in common]
        first_b_words = [p for p in parts_b if p not in common]
        
        # 取首字母
        fa = "".join(p[0] for p in first_a_words if p)
        fb = "".join(p[0] for p in first_b_words if p)
        
        if not fa or not fb:
            return 0.88  # 一方只有姓
        if fa == fb:
            return 0.95
        if fa[0] == fb[0]:
            return 0.90
        # 首字母不一致 → 可能同姓不同人
        return 0.55
    
    # 词集合交集（兜底）
    words_a = set(parts_a)
    words_b = set(parts_b)
    inter = words_a & words_b
    if inter and any(len(w) >= 3 for w in inter):
        return 0.75
    return 0.0

def _name_similarity_OLD(a, b):
    """
    名字相似度，0~1。考虑首字母缩写：
    - "Fajing Sun" vs "F. Sun" → 高分（姓相同 + 名首字母相同）
    - "Li Tu" vs "L. Tu" → 高分
    - "Holger Rune" vs "Casper Ruud" → 低分
    """
    na, nb = _normalize_name(a), _normalize_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return 0.92
    
    parts_a = _expand_initials(a)
    parts_b = _expand_initials(b)
    if not parts_a or not parts_b:
        return 0.0
    
    # 取最后一个词作为"姓"（家族名）
    last_a, last_b = parts_a[-1], parts_b[-1]
    
    # 姓相同 → 大概率是同一人，再看名首字母
    if last_a == last_b and len(last_a) >= 2:
        # 取所有非姓的词的首字母组合
        first_letters_a = "".join(p[0] for p in parts_a[:-1] if p)
        first_letters_b = "".join(p[0] for p in parts_b[:-1] if p)
        if not first_letters_a or not first_letters_b:
            return 0.85  # 一边只有姓也算
        # 首字母任一方是另一方的前缀（"f" vs "fajing" 这种）
        if first_letters_a == first_letters_b:
            return 0.95
        if first_letters_a[0] == first_letters_b[0]:
            return 0.90
        return 0.55  # 姓相同但名完全不同（同姓不同人）
    
    # 词集合交集（兜底）
    words_a, words_b = set(parts_a), set(parts_b)
    if not words_a or not words_b:
        return 0.0
    return len(words_a & words_b) / max(len(words_a), len(words_b))


def _extract_opponent(event_title, asset):
    if not event_title:
        return None
    matchup = event_title.split(":", 1)[1].strip() if ":" in event_title else event_title
    for sep in [" vs ", " vs. ", " VS ", " v "]:
        if sep in matchup:
            a, b = [x.strip() for x in matchup.split(sep, 1)]
            return b if _name_similarity(asset, a) > _name_similarity(asset, b) else a
    return None


# ========== 数据库 ==========
def _fetch_pending_rows():
    """
    捞所有 PENDING 记录，在 Python 层用 datetime 对象过滤 start_time。
    原本用 SQL 字符串比较 start_time，字符串里带时区/小数秒时排序不可靠，
    会漏掉本该回填的记录。改用 datetime 对象比较，100% 可靠。
    """
    conn = _get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, sport, event_title, asset, start_time, token_id
        FROM candidates
        WHERE outcome = 'PENDING'
          AND start_time IS NOT NULL
    """)
    all_rows = cur.fetchall()
    conn.close()
    
    cutoff_dt = datetime.now(timezone.utc) - timedelta(hours=MIN_HOURS_AFTER_START)
    rows = []
    for r in all_rows:
        try:
            st_dt = datetime.fromisoformat(r[4].replace("Z", "+00:00"))
            if st_dt < cutoff_dt:
                rows.append({"id": r[0], "sport": r[1], "event_title": r[2],
                             "asset": r[3], "start_time": r[4], "token_id": r[5]})
        except Exception:
            continue
    rows.sort(key=lambda x: x["start_time"])
    return rows


def _update_outcome(row_id, outcome, note=None):
    conn = _get_conn()
    cur = conn.cursor()
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cur.execute("""
        UPDATE candidates
        SET outcome = ?, settle_time = ?, note = COALESCE(?, note)
        WHERE id = ?
    """, (outcome, now_iso, note, row_id))
    conn.commit()
    conn.close()


# ========== 网球 ==========
def _collect_tennis_fixtures(dates):
    all_fx = []
    for date_str in sorted(set(dates)):
        params = {"method": "get_fixtures", "APIkey": API_TENNIS_KEY,
                  "date_start": date_str, "date_stop": date_str}
        try:
            r = requests.get(TENNIS_API_BASE, params=params, timeout=30)
            r.raise_for_status()
            data = r.json()
            if data.get("success") != 1:
                continue
            for fx in (data.get("result") or []):
                if "Doubles" in str(fx.get("event_type_type", "")):
                    continue
                all_fx.append(fx)
        except Exception as e:
            print(f"  ⚠️ API-Tennis {date_str}: {e}")
    return all_fx


def _find_tennis_match(asset, opponent, fixtures):
    best, best_score = None, 0
    for fx in fixtures:
        first = fx.get("event_first_player", "")
        second = fx.get("event_second_player", "")
        sim_first = _name_similarity(asset, first)
        sim_second = _name_similarity(asset, second)
        if sim_first >= sim_second:
            asset_sim, is_first = sim_first, True
            opp_sim = _name_similarity(opponent, second) if opponent else 0
        else:
            asset_sim, is_first = sim_second, False
            opp_sim = _name_similarity(opponent, first) if opponent else 0
        if asset_sim < 0.7:
            continue
        if opponent:
            total = asset_sim + opp_sim
            if total < 1.4:
                continue
        else:
            if asset_sim < 0.95:
                continue
            total = asset_sim * 2
        if total > best_score:
            best_score = total
            best = (fx, is_first)
    return best if best else (None, None)


def settle_tennis(rows):
    if not rows:
        return {"settled": 0, "refund": 0, "still": 0}
    dates = set()
    for r in rows:
        try:
            dt = datetime.fromisoformat(r["start_time"].replace("Z", "+00:00"))
            for offset in [-1, 0, 1]:
                dates.add((dt.date() + timedelta(days=offset)).strftime("%Y-%m-%d"))
        except Exception:
            continue
    print(f"  [网球] 待回填 {len(rows)} 条，查询 {len(dates)} 天 fixtures")
    fixtures = _collect_tennis_fixtures(dates)
    print(f"  [网球] 拉到 {len(fixtures)} 场比赛")

    settled = refund = still = 0
    for row in rows:
        opponent = _extract_opponent(row["event_title"], row["asset"])
        fx, is_first = _find_tennis_match(row["asset"], opponent, fixtures)
        if not fx:
            still += 1
            continue
        status = fx.get("event_status", "") or ""
        winner = fx.get("event_winner")
        if status in REFUND_STATUSES:
            _update_outcome(row["id"], "REFUND", note=f"status={status}")
            refund += 1
            continue
        if status in RESOLVE_BY_POLYMARKET_STATUSES:
            verified = _check_polymarket_resolution(row["token_id"], row["asset"])
            if verified in ("WIN", "LOSS"):
                _update_outcome(row["id"], verified,
                                note=f"POLYMARKET_RESOLVED_{status}_TO_{verified}")
                settled += 1
                continue
            elif verified == "REFUND":
                _update_outcome(row["id"], "REFUND",
                                note=f"POLYMARKET_50_50_{status}")
                refund += 1
                continue
            _update_outcome(row["id"], "REFUND",
                            note=f"status={status}_POLYMARKET_UNREACHABLE")
            refund += 1
            continue
        if status not in FINISHED_STATUSES or not winner:
            still += 1
            continue
        asset_won = ((is_first and winner == "First Player") or
                     (not is_first and winner == "Second Player"))
        outcome = "WIN" if asset_won else "LOSS"
        score = fx.get("event_final_result", "")
        _update_outcome(row["id"], outcome, note=f"score={score}")
        settled += 1
    return {"settled": settled, "refund": refund, "still": still}


# ========== NBA ==========
def _fetch_nba_scores(days_from=3):
    url = f"{ODDS_API_BASE}/basketball_nba/scores"
    params = {"apiKey": ODDS_API_KEY, "daysFrom": days_from}
    try:
        r = requests.get(url, params=params, timeout=30)
        r.raise_for_status()
        return r.json() or []
    except Exception as e:
        print(f"  ⚠️ Odds API scores: {e}")
        return []


def settle_nba(rows):
    if not rows:
        return {"settled": 0, "refund": 0, "still": 0}
    print(f"  [NBA] 待回填 {len(rows)} 条")
    games = _fetch_nba_scores(days_from=3)
    print(f"  [NBA] 拉到 {len(games)} 场比赛")

    settled = refund = still = 0
    for row in rows:
        asset = row["asset"]
        opponent = _extract_opponent(row["event_title"], asset)
        best, best_score = None, 0
        for g in games:
            home = g.get("home_team", "")
            away = g.get("away_team", "")
            s1 = _name_similarity(asset, home) + (_name_similarity(opponent, away) if opponent else 0)
            s2 = _name_similarity(asset, away) + (_name_similarity(opponent, home) if opponent else 0)
            cur = max(s1, s2)
            if cur > best_score and cur >= 1.4:
                best_score, best = cur, g
        if not best:
            still += 1
            continue
        if not best.get("completed"):
            still += 1
            continue
        score_list = best.get("scores") or []
        if len(score_list) != 2:
            still += 1
            continue
        try:
            team_scores = {s["name"]: int(s["score"]) for s in score_list}
        except Exception:
            still += 1
            continue
        asset_team = max(team_scores.keys(), key=lambda n: _name_similarity(asset, n))
        if _name_similarity(asset, asset_team) < 0.7:
            still += 1
            continue
        other_team = [n for n in team_scores if n != asset_team][0]
        if team_scores[asset_team] > team_scores[other_team]:
            outcome = "WIN"
        elif team_scores[asset_team] < team_scores[other_team]:
            outcome = "LOSS"
        else:
            _update_outcome(row["id"], "REFUND", note="Tie")
            refund += 1
            continue
        score_str = f"{team_scores[asset_team]}-{team_scores[other_team]}"
        _update_outcome(row["id"], outcome, note=f"score={score_str}")
        settled += 1
    return {"settled": settled, "refund": refund, "still": still}



# ========== Polymarket 二次校验(48h 兜底前) ==========
def _check_polymarket_resolution(token_id, asset_name):
    """
    用 token_id 查 Polymarket gamma API,判断真实结算。
    返回: "WIN" / "LOSS" / "REFUND" / None
    None = 查不到/还没结算/失败,调用方走原兜底逻辑
    """
    if not token_id or not asset_name:
        return None
    try:
        url = f"https://gamma-api.polymarket.com/markets?clob_token_ids={token_id}&closed=true"
        r = requests.get(url, timeout=10)
        data = r.json()
    except Exception as e:
        print(f"    [Polymarket] 网络/解析失败 token={token_id[:20]}... err={e}")
        return None
    if not data or len(data) == 0:
        return None
    market = data[0]
    if not market.get("closed"):
        return None
    try:
        outcomes = json.loads(market.get("outcomes", "[]"))
        prices = json.loads(market.get("outcomePrices", "[]"))
    except Exception:
        return None
    if len(outcomes) != 2 or len(prices) != 2:
        return None
    if prices[0] == "0.5" and prices[1] == "0.5":
        return "REFUND"
    asset_lower = asset_name.lower().strip()
    idx = None
    for i, name in enumerate(outcomes):
        name_lower = (name or "").lower().strip()
        if not name_lower:
            continue
        if asset_lower in name_lower or name_lower in asset_lower:
            idx = i
            break
    if idx is None:
        return None
    return "WIN" if prices[idx] == "1" else "LOSS"

# ========== 48 小时兜底：长期 PENDING 标 REFUND(已加 Polymarket 校验) ==========
def settle_timeout_pending():
    """
    PENDING 记录如果开赛已超过 48h,先用 Polymarket 二次校验;
    Polymarket 已结算 → 按真实结果判 WIN/LOSS/REFUND;
    Polymarket 没结算/查不到 → 走原 REFUND 兜底。
    """
    cutoff_dt = datetime.now(timezone.utc) - timedelta(hours=48)
    cutoff_iso = cutoff_dt.isoformat()
    conn = _get_conn()
    cur = conn.cursor()
    rows = cur.execute("""
        SELECT id, sport, asset, event_title, start_time, token_id
        FROM candidates
        WHERE outcome = 'PENDING'
          AND start_time IS NOT NULL
          AND start_time < ?
    """, (cutoff_iso,)).fetchall()
    conn.close()
    if not rows:
        return 0
    print(f"  [兜底] 发现 {len(rows)} 条开赛超48h仍 PENDING")
    poly_win = poly_loss = poly_refund = timeout_refund = 0
    for row in rows:
        rid, sport, asset, event_title, start_time, token_id = row[0], row[1], row[2], row[3], row[4], row[5]
        verified = _check_polymarket_resolution(token_id, asset)
        if verified == "WIN":
            _update_outcome(rid, "WIN", note="POLYMARKET_VERIFIED_WIN_PRE_48H")
            poly_win += 1
        elif verified == "LOSS":
            _update_outcome(rid, "LOSS", note="POLYMARKET_VERIFIED_LOSS_PRE_48H")
            poly_loss += 1
        elif verified == "REFUND":
            _update_outcome(rid, "REFUND", note="POLYMARKET_VERIFIED_50_50")
            poly_refund += 1
        else:
            _update_outcome(rid, "REFUND", note="AUTO_REFUND_TIMEOUT_48H")
            timeout_refund += 1
    print(f"    Polymarket 救回: WIN {poly_win} | LOSS {poly_loss} | 真50-50 {poly_refund} | 兜底REFUND {timeout_refund}")
    return len(rows)


# ========== 主流程 ==========
def main():
    start = datetime.now()
    print(f"[{start.isoformat(timespec='seconds')}] 赛果回填开始")
    rows = _fetch_pending_rows()
    if not rows:
        print("  无待回填记录")
        return
    tennis_rows = [r for r in rows if r["sport"] == "TENNIS"]
    nba_rows = [r for r in rows if r["sport"] == "NBA"]
    print(f"  待回填总数 {len(rows)}: 网球 {len(tennis_rows)}, NBA {len(nba_rows)}")
    t = settle_tennis(tennis_rows)
    n = settle_nba(nba_rows)
    timeout_count = settle_timeout_pending()
    elapsed = (datetime.now() - start).total_seconds()
    print(f"[完成] 耗时 {elapsed:.1f}s")
    print(f"  网球: WIN/LOSS {t['settled']} | REFUND {t['refund']} | 仍 PENDING {t['still']}")
    print(f"  NBA:  WIN/LOSS {n['settled']} | REFUND {n['refund']} | 仍 PENDING {n['still']}")
    print(f"  兜底: 超48h强制 REFUND {timeout_count} 条")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        print(f"[致命错误] {e}\n{traceback.format_exc()}")
        sys.exit(1)
