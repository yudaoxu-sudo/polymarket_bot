"""
v7.2 引擎：校准 + 三关筛选 + Kelly 仓位
"""
from config import FEE, MIN_EDGE, MAX_EXPOSURE, CALIBRATION, TIER_PARAMS


def analyze(candidates, bankroll):
    """
    输入：候选列表
    candidates = [
        {
            "asset": "Gabriel Diallo",
            "sport": "TENNIS",
            "price": 0.61,
            "p_source": "pinnacle" or "missing",
            "p_raw": 0.73,     # 原始概率（Pinnacle 或 None）
            "event_title": "...",
            "start_time": datetime,
        }, ...
    ]

    返回：
    {
        "approved": [...],       # 通过的，按 alpha 降序，已按敞口上限截断
        "rejected": [...],       # 被拦截的
        "pending_manual": [...], # Pinnacle 没覆盖，需要人工审查
    }
    """
    results = []
    pending = []

    for c in candidates:
        if c["p_source"] == "missing":
            pending.append(c)
            continue

        scored = _score_one(c)
        results.append(scored)

    approved_raw = sorted(
        [s for s in results if s["status"] == "APPROVED"],
        key=lambda x: x["alpha"], reverse=True
    )
    rejected = [s for s in results if s["status"] == "REJECTED"]

    # 按 30% 总敞口上限截断
    approved = []
    total = 0
    for s in approved_raw:
        if total + s["fraction"] <= MAX_EXPOSURE:
            s["bet_amount"] = bankroll * s["fraction"]
            approved.append(s)
            total += s["fraction"]

    return {
        "approved": approved,
        "rejected": rejected,
        "pending_manual": pending,
        "total_exposure": total,
        "total_bet": bankroll * total,
    }


def _score_one(c):
    sport = c["sport"]
    price = c["price"]
    p_raw = c["p_raw"]

    # 校准
    penalty = CALIBRATION.get(sport, -0.03)
    p = max(0.05, min(0.95, p_raw + penalty))

    # 基础数据
    cost = price * (1 + FEE)
    ev = p * (1 - cost) - (1 - p) * cost
    edge = (p - price) / price if price > 0 else 0
    b = (1 - cost) / cost if cost > 0 else 0

    base = {
        **c,
        "p_calibrated": p,
        "ev": ev,
        "edge": edge,
        "b": b,
        "fraction": 0,
        "alpha": 0,
    }

    # G1 价格范围
    if not (0.15 <= price < 0.82):
        return {**base, "status": "REJECTED", "gate": "G1",
                "reason": f"{int(price*100)}¢ 超出 [15, 82)"}

    # 确定档位
    tier_name, tier = _get_tier(sport, price)
    base["tier"] = tier_name

    # G2 Edge
    if edge < MIN_EDGE:
        return {**base, "status": "REJECTED", "gate": "G2",
                "reason": f"Edge {edge:.1%} < {int(MIN_EDGE*100)}%"}

    # G3 EV
    if ev < tier["min_ev"]:
        return {**base, "status": "REJECTED", "gate": "G3",
                "reason": f"EV {ev:+.3f} < 门槛 {tier['min_ev']}"}

    # Kelly 仓位
    if b <= 0:
        return {**base, "status": "REJECTED", "gate": "G3",
                "reason": "赔率无效"}
    f = max(0, (p * b - (1 - p)) / b)
    fraction = min(f * tier["k"], tier["cap"])

    if fraction <= 0:
        return {**base, "status": "REJECTED", "gate": "G3",
                "reason": "Kelly = 0"}

    alpha = ev * fraction * edge * (1.08 if p > 0.65 else 1.0)

    return {**base, "status": "APPROVED", "gate": None, "reason": None,
            "fraction": fraction, "alpha": alpha}


def _get_tier(sport, price):
    params = TIER_PARAMS.get(sport, TIER_PARAMS["TENNIS"])
    for name, t in params.items():
        if t["lo"] <= price < t["hi"]:
            return name, t
    return None, {"min_ev": 999, "k": 0, "cap": 0}
