"""选手名模糊匹配 v2：修复短姓氏被过滤 + 姓氏优先匹配 + 别名兜底"""
from config import NAME_MATCH_THRESHOLD


# 已知名字别名（Polymarket 简称 → API-Tennis 全称的关键词）
# 当主匹配失败时，这里做兜底
ALIAS_HINTS = {
    "joao lucas da silva": ["reis da silva"],
    "juan carlos prado": ["prado angelo"],
}


def normalize_name(name):
    if not name:
        return ""
    s = name.lower().strip()
    for ch in [".", ",", "'"]:
        s = s.replace(ch, " ")
    return " ".join(s.split())


def get_full_words(name):
    """长度 ≥ 2 的词都算（修复 Li/Tu/Wu 这种短姓氏）"""
    norm = normalize_name(name)
    return [w for w in norm.split() if len(w) >= 2]


def get_last_word(name):
    """姓氏（最后一个词）"""
    words = get_full_words(name)
    return words[-1] if words else ""


def similarity(a, b):
    a_norm = normalize_name(a)
    b_norm = normalize_name(b)
    if not a_norm or not b_norm:
        return 0
    if a_norm == b_norm:
        return 100

    a_full = set(get_full_words(a))
    b_full = set(get_full_words(b))
    if not a_full or not b_full:
        return 0

    # 姓氏完全相同 → 强信号（针对 "Liam Draxl" vs "L. Draxl" 这种缩写）
    last_a = get_last_word(a)
    last_b = get_last_word(b)
    if last_a and last_a == last_b:
        # 姓氏一样，再看名字首字母或全名是否兼容
        # 例如 "Liam Draxl" vs "L. Draxl" → 姓 Draxl 相同，名 Liam 包含 L
        return 95

    common = a_full & b_full
    if common:
        if a_full.issubset(b_full) or b_full.issubset(a_full):
            return 95
        # 拉美双姓优先：如果共同词包含其中一方的姓氏，认为匹配
        # 例 "Juan Carlos Prado" 的姓 "prado" 出现在 "J. C. Prado Angelo" 词集里
        if last_a and last_a in common:
            return 88
        if last_b and last_b in common:
            return 88
        ratio = len(common) / min(len(a_full), len(b_full))
        return int(85 * ratio)

    # 别名兜底
    for hint_key, hint_values in ALIAS_HINTS.items():
        if hint_key in a_norm or hint_key in b_norm:
            for hv in hint_values:
                if hv in a_norm or hv in b_norm:
                    return 90

    # 前缀匹配
    for wa in a_full:
        for wb in b_full:
            if len(wa) == len(wb):
                continue
            shorter = wa if len(wa) < len(wb) else wb
            longer = wb if len(wa) < len(wb) else wa
            if len(shorter) >= 5 and longer.startswith(shorter):
                return 80
    return 0


MATCH_MAX_HOURS = 6   # 2026-09-29:匹配到的比赛,开赛时间和盘口差超过这个小时数就不认
                      # 起因:一场双打盘被配上了同赛事的单打赔率(差 3 小时),
                      # 原来的匹配器完全不看时间,只比名字。


def _hours_apart(game, market_start):
    """返回两场比赛开赛时间差几小时;任一方缺时间就返回 None(视为无法判断,放行)"""
    ct = game.get("commence_time")
    if not ct or not market_start:
        return None
    try:
        import datetime as _dt
        a, b = ct, market_start
        if a.tzinfo is None: a = a.replace(tzinfo=_dt.timezone.utc)
        if b.tzinfo is None: b = b.replace(tzinfo=_dt.timezone.utc)
        return abs((a - b).total_seconds()) / 3600.0
    except Exception:
        return None


def find_pinnacle_match(pm_asset_name, pinnacle_games, opponent_hint=None,
                        market_start=None, max_hours=MATCH_MAX_HOURS):
    best_score = 0
    best_prob = None
    best_game = None

    for game in pinnacle_games:
        outcomes = game.get("outcomes", {})
        outcome_names = list(outcomes.keys())

        # 开赛时间对不上就不是同一场(时间缺失则放行,不误杀)
        gap = _hours_apart(game, market_start)
        if gap is not None and gap > max_hours:
            continue

        if opponent_hint and len(outcome_names) >= 2:
            scores_self = [similarity(pm_asset_name, n) for n in outcome_names]
            scores_opp = [similarity(opponent_hint, n) for n in outcome_names]
            if max(scores_self) < NAME_MATCH_THRESHOLD or max(scores_opp) < NAME_MATCH_THRESHOLD:
                continue
            if scores_self.index(max(scores_self)) == scores_opp.index(max(scores_opp)):
                continue

        for pinn_name, prob in outcomes.items():
            score = similarity(pm_asset_name, pinn_name)
            if score > best_score:
                best_score = score
                best_prob = prob
                best_game = game

    if best_score >= NAME_MATCH_THRESHOLD:
        return best_prob, best_game
    return None, None


if __name__ == "__main__":
    tests = [
        # 原有测试
        ("Gabriel Diallo", "Diallo G.", True),
        ("Ben Shelton", "Shelton B.", True),
        ("Cameron Norrie", "Norrie C", True),
        ("Mattia Bellucci", "Bellucci M.", True),
        ("Gabriel Diallo", "Vitaliy Sachko", False),
        ("Jack Draper", "Tomas Etcheverry", False),
        ("Los Angeles Lakers", "Lakers", True),
        ("Diallo Gabriel", "Gabriel Diallo", True),
        # 新增测试：今天发现的 bug 场景
        ("Ann Li", "A. Li", True),                      # 短姓氏
        ("Li Tu", "L. Tu", True),                       # 全短词
        ("Keegan Smith", "K. Smith", True),
        ("Joao Lucas Da Silva", "J. Reis Da Silva", True),  # 别名兜底
        ("Juan Carlos Prado", "J. C. Prado Angelo", True),  # 别名兜底
        ("Ann Li", "Carol Lee", False),                 # 不匹配
    ]
    for a, b, should in tests:
        s = similarity(a, b)
        ok = (s >= NAME_MATCH_THRESHOLD) == should
        print(f"{'✓' if ok else '✗'} {a:<25} <-> {b:<25} = {s}  (期望:{'匹配' if should else '不匹配'})")
