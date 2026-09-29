"""
v9 引擎:校准 + 三关筛选 + Kelly 仓位
v9 升级: 双线打分 (prod + exp_v1),输出 exp_ 前缀的实验组字段
"""
from config import (FEE, MIN_EDGE, MAX_EXPOSURE, CALIBRATION, TIER_PARAMS,
                    EXPERIMENT_CALIBRATION, EXPV2_TENNIS_MIN_EV)


def analyze(candidates, bankroll):
    """
    每个 candidate 跑两次打分:
    - prod 线: 用全局 CALIBRATION (主字段不带前缀)
    - exp_v1 线: 用 EXPERIMENT_CALIBRATION (字段加 exp_ 前缀)
    
    敞口截断: prod 和 exp 各自独立按 30% 上限截断,互不影响
    """
    pending = []
    scored_pairs = []  # (prod_scored, exp_scored) 对应同一 candidate

    for c in candidates:
        if c["p_source"] == "missing":
            pending.append(c)
            continue
        prod_scored = _score_one(c, calibration_table=None)
        exp_scored  = _score_one(c, calibration_table=EXPERIMENT_CALIBRATION)
        ev2_override = EXPV2_TENNIS_MIN_EV if c["sport"] == "TENNIS" else None
        exp2_scored = _score_one(c, calibration_table=None, min_ev_override=ev2_override)
        scored_pairs.append((prod_scored, exp_scored, exp2_scored))

    # ===== prod 线: 排序 + Kelly 敞口截断 =====
    prod_approved_raw = sorted(
        [t[0] for t in scored_pairs if t[0]["status"] == "APPROVED"],
        key=lambda x: x["alpha"], reverse=True
    )
    prod_approved_ids = set()  # 记录哪些 candidate 在 prod 线被敞口截断后保留
    prod_total = 0
    for s in prod_approved_raw:
        if prod_total + s["fraction"] <= MAX_EXPOSURE:
            s["bet_amount"] = bankroll * s["fraction"]
            prod_approved_ids.add(id(s))
            prod_total += s["fraction"]
        else:
            # 被敞口截断的 prod 单降级为 REJECTED + G4 (新增"敞口截断"原因)
            s["status"] = "REJECTED"
            s["gate"] = "G4"
            s["reason"] = "30%% 敞口已满"
            s["fraction"] = 0
            s["bet_amount"] = 0

    # ===== exp 线: 独立排序 + Kelly 敞口截断 =====
    exp_approved_raw = sorted(
        [t[1] for t in scored_pairs if t[1]["status"] == "APPROVED"],
        key=lambda x: x["alpha"], reverse=True
    )
    exp_approved_ids = set()
    exp_total = 0
    for s in exp_approved_raw:
        if exp_total + s["fraction"] <= MAX_EXPOSURE:
            s["bet_amount"] = bankroll * s["fraction"]
            exp_approved_ids.add(id(s))
            exp_total += s["fraction"]
        else:
            s["status"] = "REJECTED"
            s["gate"] = "G4"
            s["reason"] = "30%% 敞口已满"
            s["fraction"] = 0
            s["bet_amount"] = 0

    # ===== exp_v2 线: 独立排序 + Kelly 敞口截断 =====
    exp2_approved_raw = sorted(
        [t[2] for t in scored_pairs if t[2]["status"] == "APPROVED"],
        key=lambda x: x["alpha"], reverse=True
    )
    exp2_total = 0
    for s in exp2_approved_raw:
        if exp2_total + s["fraction"] <= MAX_EXPOSURE:
            s["bet_amount"] = bankroll * s["fraction"]
            exp2_total += s["fraction"]
        else:
            s["status"] = "REJECTED"
            s["gate"] = "G4"
            s["reason"] = "30%% 敞口已满"
            s["fraction"] = 0
            s["bet_amount"] = 0

    # ===== 合并 prod + exp 到同一 candidate dict =====
    # prod 字段保留原名,exp 字段加 exp_ 前缀
    merged_all = []
    for prod, exp, exp2 in scored_pairs:
        m = {**prod}
        m["exp_p_calibrated"] = exp.get("p_calibrated")
        m["exp_edge"]         = exp.get("edge")
        m["exp_ev"]           = exp.get("ev")
        m["exp_tier"]         = exp.get("tier")
        m["exp_status"]       = exp.get("status")
        m["exp_gate"]         = exp.get("gate")
        m["exp_fraction"]     = exp.get("fraction") or 0
        m["exp_bet_amount"]   = exp.get("bet_amount") or 0
        m["exp_alpha"]        = exp.get("alpha") or 0
        m["exp2_status"]      = exp2.get("status")
        m["exp2_gate"]        = exp2.get("gate")
        m["exp2_ev"]          = exp2.get("ev")
        m["exp2_fraction"]    = exp2.get("fraction") or 0
        m["exp2_bet_amount"]  = exp2.get("bet_amount") or 0
        merged_all.append(m)

    # 返回值跟旧版兼容:approved/rejected 用 prod 线划分(真实下单看这个)
    approved = [m for m in merged_all if m["status"] == "APPROVED"]
    rejected = [m for m in merged_all if m["status"] == "REJECTED"]

    # 实验组的 APPROVED 单也单独返回一份,推送时用
    exp_approved = [m for m in merged_all if m["exp_status"] == "APPROVED"]
    
    return {
        "approved": approved,
        "rejected": rejected,
        "pending_manual": pending,
        "total_exposure": prod_total,
        "total_bet": bankroll * prod_total,
        # v9 新增字段
        "exp_approved": exp_approved,
        "exp_total_exposure": exp_total,
        "exp_total_bet": bankroll * exp_total,
    }


def _score_one(c, calibration_table=None, min_ev_override=None):
    """
    打分单一 candidate
    calibration_table=None 时用全局 CALIBRATION (prod 线)
    calibration_table=EXPERIMENT_CALIBRATION 时用 tier-level 校准 (exp 线)
    """
    sport = c["sport"]
    price = c["price"]
    p_raw = c["p_raw"]

    # 先确定 tier (G1 之前就要,因为 exp 校准查表用 tier)
    tier_name, tier = _get_tier(sport, price)

    # 校准: 用对应表
    if calibration_table is not None:
        # exp 线: 按 (sport, tier) 查表,找不到回退到全局
        penalty = calibration_table.get((sport, tier_name), CALIBRATION.get(sport, -0.03))
    else:
        # prod 线: 全局 CALIBRATION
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
        "tier": tier_name,
        "fraction": 0,
        "alpha": 0,
    }

    # G0a 赔率疑似安在对手头上(2026-09-29 新增)
    # 判据:源给的概率,离"对手的市场价"比离"我们这个人的市场价"更近。
    # 实测 340 笔成交里 44 笔命中,那 44 笔投入 $430 亏 $221(胜率 24%,正常单 63%),
    # 前后两段都亏;安慰剂检验:随机挡 44 笔跑 2 万次,只有 3 次能达到这个效果(P=0.0001);
    # 而且它们按市场价算该赢 16.7 场、实际只赢 10 场(P=0.022)—— 是买在了错的一侧,不只是没优势。
    # 代价:会误伤约 24% 的赢单(历史上少赚 $110),但省下 $327,净 +$221。
    # FLIP_MARGIN 调大= 更保守(只挡最明显的):0.05 挡31笔净+167,0.25 挡5笔净+52。
    if p_raw is not None and 0 < price < 1:
        if abs(p_raw - (1 - price)) + FLIP_MARGIN < abs(p_raw - price):
            return {**base, "status": "REJECTED", "gate": "G0",
                    "reason": f"赔率疑似对手的(源{p_raw:.2f} vs 盘口{price:.2f})"}

    # G0b 双打不碰(2026-09-29 新增)
    # 赔率源故意跳过双打,池子里只有单打;而匹配器只比名字,
    # 会把"两人的单打对决"配给"两人各自的双打组合"(2026-09-29 当场抓到一例)。
    # 双打候选批准率 48.6%,单打只有 1.32% —— 它在批量制造假信号。
    # 历史只成交过 1 笔(亏 $9.46),跳过的代价接近零。
    if "doubles" in str(c.get("event_title", "")).lower() or "/" in str(c.get("asset", "")):
        return {**base, "status": "REJECTED", "gate": "G0",
                "reason": "双打盘,赔率源无双打数据"}

    # G1 价格范围
    if not (0.15 <= price < 0.82):
        return {**base, "status": "REJECTED", "gate": "G1",
                "reason": f"{int(price*100)}¢ 超出 [15, 82)"}

    # G2 Edge
    if edge < MIN_EDGE:
        return {**base, "status": "REJECTED", "gate": "G2",
                "reason": f"Edge {edge:.1%} < {int(MIN_EDGE*100)}%"}

    # G3 EV (exp_v2 可覆盖 min_ev; prod/exp_v1 不传 override 时行为不变)
    eff_min_ev = tier["min_ev"] if tier else 999
    if min_ev_override and tier_name in min_ev_override:
        eff_min_ev = min_ev_override[tier_name]
    if not tier or ev < eff_min_ev:
        return {**base, "status": "REJECTED", "gate": "G3",
                "reason": f"EV {ev:+.3f} < 门槛 {eff_min_ev}"}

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


FLIP_MARGIN = 0.0   # 见 G0a:0=最严(历史净+221),0.05=保守(净+167)


def _get_tier(sport, price):
    params = TIER_PARAMS.get(sport, TIER_PARAMS["TENNIS"])
    for name, t in params.items():
        if t["lo"] <= price < t["hi"]:
            return name, t
    return None, {"min_ev": 999, "k": 0, "cap": 0}
