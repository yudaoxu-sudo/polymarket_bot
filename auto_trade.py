#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auto_trade.py — Polymarket CLOB 自动下单 (A方案: 照推送挂maker限价单)
- 默认 dry-run (只打印计划, 不下单)
- --execute 才真实下单
- 凭证从 .clob_creds 读 (权限600)
- A方案: limit=min(db_price, ask)按tick对齐, size=bet_amount/limit, 无drift/spread/熔断
"""
import argparse, json, sqlite3, sys, datetime

DB = "/root/polymarket_data/shadow_book.db"
CREDS = "/root/polymarket_bot/.clob_creds"
HOST = "https://clob.polymarket.com"
MIN_ORDER_USD = 5.0
TICK_BUMP_ENABLED = True  # 窄spread(0.01<=s<0.05)让1tick实验, 一键关
# ── 中价区闸门 (2026-08-21) ──────────────────────────────────────────────
# 剔除成交价落在 [0.35, 0.55) 的单。依据(全部基于 auto_orders ⋈ 下单时那行候选,
# 228 笔真实成交、已结算):
#   细分每 0.10 一档,亏损区是连续的,不是切出来的:
#     0.25-0.35 ROI +14.3% | 0.35-0.45 ROI -25.9% | 0.45-0.55 ROI -3.9% | 0.55-0.65 ROI +30.8%
#   回测剔除后: 盈亏 +$128.97 -> +$215.10 (+67%), ROI +5.5% -> +17.9%, 胜率 59% -> 69%
#   阈值稳健: 上限取 0.45/0.50/0.52/0.55/0.58/0.60 全部改善,是高原不是针尖
#   时间外检验: 前半段 +3.9%->+22.7%, 后半段 +7.0%->+13.0%, 两段都成立
#   显著性: 该档 n=101, ROI -7.5%, 对照随机同规模抽样 p=0.014
# 机制:0.50 附近是市场最不确定处,也是信息不对称代价最高处 —— 对手方最可能
#      知道你不知道的事。两端定价更机械。与"挂单方逆向选择"是同一现象的两面。
# 注意:这条规则是看着历史数据找出来的,存在选择偏差;时间外检验缓解但未消除。
#      它会砍掉约 44% 的下单量。若市场结构变化需重新验证。
# 关闭:把 MIDBAND_GATE_ENABLED 改为 False。
MIDBAND_GATE_ENABLED = True
MIDBAND_LO = 0.35
MIDBAND_HI = 0.55

MAX_SPREAD_REAL = 0.20  # spread门: 实时spread>=此值不下真实单(影子照记), 设 99 即关闭


def load_creds():
    with open(CREDS) as f:
        return json.load(f)


def build_client(cr):
    from py_clob_client_v2.client import ClobClient
    from py_clob_client_v2 import ApiCreds
    return ClobClient(
        host=HOST, chain_id=137, key=cr["private_key"],
        creds=ApiCreds(api_key=cr["api_key"], api_secret=cr["api_secret"],
                       api_passphrase=cr["api_passphrase"]),
        signature_type=cr["signature_type"], funder=cr["funder"],
    )


def load_latest_approved():
    con = sqlite3.connect(DB); con.row_factory = sqlite3.Row
    cur = con.cursor()
    cur.execute("SELECT MAX(run_timestamp) FROM candidates")
    latest = cur.fetchone()[0]
    cur.execute("""SELECT id,run_timestamp,sport,event_title,asset,token_id,price,
                   bet_amount,p_calibrated,ev,edge,tier,slug,start_time FROM candidates
                   WHERE run_timestamp=? AND status=\"APPROVED\" AND sport!=\"SOCCER\"
                   AND token_id IS NOT NULL AND token_id!=\"\" ORDER BY id""", (latest,))
    rows = cur.fetchall(); con.close()
    return latest, rows


def record_shadow(row, reason, **book):
    """把"本可下单、但被闸门拦下"的机会连同决策时刻的真实盘口一起记下来。

    为什么要这个(2026-08-21):
    中价区闸门砍掉约 44% 的下单量,于是那一档再也不产生新数据,
    "它到底行不行"这个问题会被永久冻结 —— 而要用真金白银去买这个答案,
    按精度推算需要 381 笔(±5 点)到 1059 笔(±3 点),代价太大。
    但其实不必真下单:结算结果本来就有(candidates.outcome),
    缺的只是决策那一刻的盘口。把它记下来,几个月后就能得到一批
    前瞻的、未被成交筛选污染的样本,零成本回答那个问题。

    注意:影子样本回答的是"当时市场怎么定价、最后谁赢了",
    不能回答"我们真挂单能否在该价位成交" —— 那是成交质量问题,
    只有真实下单才知道。所以它替代不了实盘,但足以先筛掉明显不该碰的档位。
    """
    try:
        con = sqlite3.connect(DB)
        con.execute("""CREATE TABLE IF NOT EXISTS shadow_orders(
            candidate_id INTEGER PRIMARY KEY, token_id TEXT, event_title TEXT, asset TEXT,
            decided_at TEXT, skip_reason TEXT,
            db_price REAL, intended_limit REAL, intended_size REAL, intended_amount REAL,
            book_ask REAL, book_bid REAL, book_spread REAL, tick REAL, tier TEXT)""")
        con.execute("INSERT OR REPLACE INTO shadow_orders VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            row["id"], str(row["token_id"]), row["event_title"], row["asset"],
            datetime.datetime.now().isoformat(), reason,
            row["price"], book.get("limit"), book.get("size"), row["bet_amount"],
            book.get("ask"), book.get("bid"), book.get("spread"), book.get("tick"), row["tier"]))
        con.commit(); con.close()
    except Exception as e:
        print("   [影子记录失败 %s: %s]" % (type(e).__name__, str(e)[:60]))


def build_plans(client, rows):
    plans, skips, seen = [], [], set()
    for row in rows:
        token = str(row["token_id"])
        if token in seen:
            skips.append((row, "duplicate token")); continue
        seen.add(token)
        amount = float(row["bet_amount"] or 0)
        if amount < MIN_ORDER_USD:
            skips.append((row, f"amount ${amount:.2f} < min ${MIN_ORDER_USD}")); continue
        db_price = float(row["price"])
        try:
            ask = float(client.get_price(token, "SELL")["price"])
            bid = float(client.get_price(token, "BUY")["price"])
            tick = float(client.get_tick_size(token))
            spread = ask - bid
        except Exception as e:
            skips.append((row, f"no book: {type(e).__name__}")); continue
        if spread >= MAX_SPREAD_REAL:
            r_ = "WIDE_SPREAD spread=%.3f>=%.2f tier=%s" % (spread, MAX_SPREAD_REAL, row["tier"])
            skips.append((row, r_))
            record_shadow(row, r_, ask=ask, bid=bid, spread=spread, tick=tick)
            continue
        # A方案: maker限价 = min(推送价, ask), tick对齐
        limit = min(db_price, ask)
        if tick > 0:
            limit = round(limit / tick) * tick
            if limit > ask:
                limit = int(ask / tick) * tick
            limit = round(limit, 6)
        if TICK_BUMP_ENABLED and 0.01 <= spread < 0.05 and tick > 0:
            bumped = round(limit + tick, 6)
            if bumped <= ask:
                print("[TICK_BUMP] %s spread=%.3f limit %.3f->%.3f (ask=%.3f)" % (token, spread, limit, bumped, ask))
                limit = bumped
        if limit <= 0:
            skips.append((row, "invalid limit")); continue
        # 中价区闸门:用最终成交价判断(不是 db_price),因为亏的是实际成交那个价位
        if MIDBAND_GATE_ENABLED and MIDBAND_LO <= limit < MIDBAND_HI:
            r_ = "MIDBAND limit=%.3f in [%.2f,%.2f) tier=%s" % (limit, MIDBAND_LO, MIDBAND_HI, row["tier"])
            skips.append((row, r_))
            # ★ 这一档被拦后不再产生实盘数据,靠影子样本保住学习能力
            record_shadow(row, r_, limit=limit, size=round(amount/limit, 2),
                          ask=ask, bid=bid, spread=spread, tick=tick)
            continue
        size = round(amount / limit, 2)
        exp, exp_why = compute_expiration(row)
        plans.append({"row": row, "token": token, "limit": limit, "size": size,
                      "ask": ask, "bid": bid, "spread": spread, "tick": tick, "amount": amount,
                      "expiration": exp, "exp_why": exp_why})
    return plans, skips


# ── GTD(到期自动失效单)参数 ─────────────────────────────────────────────
# 目的:挂单时就设定"开赛即失效",不依赖每 10 分钟轮询的 cancel_started,
#      也不依赖那个认证有问题的 DELETE 撤单接口。
# 官方口径(docs.polymarket.com/trading/orders/create,已独立核对原文):
#   "GTD orders expire one minute before their stated expiration as a security threshold."
#   "To set an effective lifetime of N seconds, use now + 60 + N."
#   "the expiration must be at least 3 minutes in the future"
#   expiration 单位是 Unix 秒(不是毫秒)。
#
# ★ 所以 +60 不是"开赛后 60 秒失效",而是恰好抵消服务端的 -60 安全阈值:
#     我们设 expiration = 开赛 + 60  ->  服务端在 (开赛+60)-60 = 开赛那一刻失效。
#   要让单子活到 T 时刻,就设 expiration = T + 60。
#
# ⚠️ 已知偏差,选参数时必须知道:
#   2026-08-19 实测 176 场,Polymarket 的 start_time 与真实开赛偏差
#   中位 +25 分钟、95 分位 +240 分钟,即 Poly 报的时间普遍"早于"真实开赛。
#   所以 expiration=start+60 会在真实开赛前约 24 分钟就把单子作废,
#   牺牲掉一小段赛前窗口(赛前成交是赚钱的那一批)。
#   这是刻意选的保守方向:早撤只损失一点上行,晚撤会吃到赛中被砸穿那批(-5.6%)。
#   精确判据仍由 cancel_started v5 承担(它用 gamma 的实时 live 标志),
#   GTD 在这里是兜底——轮询挂了/认证坏了/机器宕了它照样生效。
GTD_ENABLED = True
GTD_BUFFER_SEC = 60       # 抵消服务端 -60 安全阈值 -> 实际在"开赛时刻"失效
GTD_MIN_LEAD_SEC = 180    # 官方硬性要求:expiration 距当前不足 180 秒会被 400 拒
                          # ({"error": "invalid expiration"}),故不足则退回 GTC


def compute_expiration(row):
    """返回 (unix秒, 说明)。返回 (0, 原因) 表示这单退回 GTC 无到期。"""
    if not GTD_ENABLED:
        return 0, "GTD 已关闭"
    st = None
    try:
        st = row["start_time"]
    except Exception:
        return 0, "行内无 start_time 字段"
    if not st:
        return 0, "start_time 为空"
    try:
        d = datetime.datetime.fromisoformat(str(st).strip().replace("Z", "+00:00"))
    except Exception:
        return 0, "start_time 解析失败(%s)" % str(st)[:24]
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    exp = int(d.timestamp()) + GTD_BUFFER_SEC
    now = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    lead = exp - now
    if lead < GTD_MIN_LEAD_SEC:
        # 距开赛太近(或已过),服务端会拒;退回 GTC 保持原行为不变
        return 0, "距到期仅 %ds < %ds,退回 GTC" % (lead, GTD_MIN_LEAD_SEC)
    return exp, "GTD 到期 %s UTC(距今 %.1fh)" % (
        datetime.datetime.fromtimestamp(exp, datetime.timezone.utc).strftime("%m-%d %H:%M"),
        lead / 3600.0)


def place_order(client, plan):
    from py_clob_client_v2 import OrderArgs, OrderType, PartialCreateOrderOptions, Side
    exp = int(plan.get("expiration") or 0)
    args = OrderArgs(token_id=plan["token"], price=plan["limit"],
                     size=plan["size"], side=Side.BUY,
                     expiration=exp)
    return client.create_and_post_order(
        order_args=args,
        options=PartialCreateOrderOptions(tick_size=str(plan["tick"])),
        order_type=OrderType.GTD if exp else OrderType.GTC)


def already_ordered(token):
    con = sqlite3.connect(DB)
    r = con.execute("SELECT 1 FROM auto_orders WHERE token_id=?", (str(token),)).fetchone()
    con.close()
    return r is not None


def _ensure_book_cols(con):
    """2026-08-21 新增:落库下单那一刻的真实盘口。

    为什么需要:candidates 里的 best_bid/best_ask 取自 gamma 的 market 对象,
    只对应第 0 个 outcome —— 实测 20562 场比赛两个 outcome 共用同一组值,
    也就是一半的历史盘口数据是对手方的,没法用来回测"主动吃价"这类问题。
    fetcher 侧已修(按 outcome 翻面),但历史数据救不回来。
    这里把 auto_trade 下单时从 CLOB 实时取到的、逐 token 准确的盘口存下来,
    几周后就能用干净数据回测吃价策略。纯新增列,不影响任何既有读取。
    """
    cols = [r[1] for r in con.execute("PRAGMA table_info(auto_orders)").fetchall()]
    for c, t in (("book_ask", "REAL"), ("book_bid", "REAL"), ("book_spread", "REAL")):
        if c not in cols:
            con.execute("ALTER TABLE auto_orders ADD COLUMN %s %s" % (c, t))


def record_order(plan, order_id, status):
    r = plan["row"]
    con = sqlite3.connect(DB)
    _ensure_book_cols(con)
    con.execute("INSERT OR IGNORE INTO auto_orders "
        "(token_id,candidate_id,event_title,asset,limit_price,size,amount,order_id,placed_at,status,"
        " book_ask,book_bid,book_spread) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (plan["token"], r["id"], r["event_title"], r["asset"],
         plan["limit"], plan["size"], plan["amount"], str(order_id),
         datetime.datetime.now().isoformat(), status,
         plan.get("ask"), plan.get("bid"), plan.get("spread")))
    con.commit(); con.close()


def notify(text):
    sys.path.insert(0, "/root/polymarket_bot")
    try:
        from telegram_push import send
        send(text)
    except Exception as e:
        print("   (\u901a\u77e5\u53d1\u9001\u5931\u8d25: %s)" % e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true", help="真实下单(默认dry-run)")
    args = ap.parse_args()
    mode = "EXECUTE 真实下单" if args.execute else "DRY-RUN 只计划不下单"
    print(f"=== AUTO TRADE [{mode}] {datetime.datetime.now():%Y-%m-%d %H:%M} ===")

    cr = load_creds()
    client = build_client(cr)
    latest, rows = load_latest_approved()
    print("latest_run: %s" % latest)
    print("approved rows: %d" % len(rows))
    plans, skips = build_plans(client, rows)
    print("plans: %d | skips: %d" % (len(plans), len(skips)))
    print("execute: %s" % ("true" if args.execute else "false"))

    placed_summary = []  # 本轮成功下单的摘要(用于推送)
    for i, p in enumerate(plans, 1):
        r = p["row"]
        asset = r["asset"]; sport = r["sport"]; tier = r["tier"]
        ev_title = r["event_title"][:34]; dbp = float(r["price"]); ev = float(r["ev"])
        print("\n#%d %s | %s/%s | %s" % (i, asset, sport, tier, ev_title))
        print("   db_price=%.3f ask=%.3f -> limit=%.3f" % (dbp, p["ask"], p["limit"]))
        print("   BUY size=%s @ %.3f = $%.2f | ev=%+.3f" % (p["size"], p["limit"], p["amount"], ev))
        print("   %s %s" % ("[GTD]" if p.get("expiration") else "[GTC]", p.get("exp_why", "")))
        # 去重: 下过永不重下
        if already_ordered(p["token"]):
            print("   (\u5df2\u4e0b\u8fc7\u6b64\u6807\u7684, \u8df3\u8fc7\u4e0d\u91cd\u590d)")
            continue
        if args.execute:
            try:
                resp = place_order(client, p)
                oid = ""
                try:
                    oid = resp.get("orderID") or resp.get("orderId") or resp.get("id") or str(resp)
                except Exception:
                    oid = str(resp)
                print("   >>> \u5df2\u63d0\u4ea4: %s" % resp)
                record_order(p, oid, "PLACED")
                placed_summary.append("%s @ %.3f $%.2f" % (asset, p["limit"], p["amount"]))
            except Exception as e:
                print("   >>> \u4e0b\u5355\u5931\u8d25: %s: %s" % (type(e).__name__, e))
        else:
            print("   (dry-run, \u672a\u63d0\u4ea4)")

    # 下单通知: 本轮下了哪些单
    if args.execute and placed_summary:
        msg = "\U0001f3af \u672c\u8f6e\u5df2\u4e0b\u5355 %d \u4e2a:\n" % len(placed_summary)
        msg += "\n".join("\u2022 " + s for s in placed_summary)
        notify(msg)
        print("\n\u2713 \u5df2\u63a8\u9001\u4e0b\u5355\u901a\u77e5")

    if skips:
        print("\n=== SKIPS ===")
        for r, why in skips:
            print("- %s: %s" % (r["asset"], why))
    if not args.execute:
        print("\n[DRY-RUN] 加 --execute 才真实下单")


if __name__ == "__main__":
    main()
