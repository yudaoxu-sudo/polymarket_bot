#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stop_loss.py — 赛中止损 v4.1 (2026-09-15)

原则(徐宇凡定):只止损不止盈;市价卖出;先只记录,攒够数据再开实盘。

v4 相对 v3 的改动:
  1. 「是否在打」改用 gamma 数据,不再用库里的排程时间(比赛改期后库里时间会过期)。
     v4.1(09-15):gamma 的 live 标记只覆盖部分赛事,ITF 和部分挑战赛(Rennes/Tiburon)从不标,
     v4 上线后 3 个赛中暴跌漏掉 2 个。改为:live=真,或 gamma 开赛时间后 6 小时内且未结束 -> 在打。
     超过 6 小时仍未结束 -> UNKNOWN 不动(疑似延期/取消,可能按 50-50 结算,不能砍)。
     只有在打才会卖;未开赛/已结束/查不到一律不动。
  2. 入场价改用持仓接口的 avgPrice(真实平均成交价),不再查库里的挂单价。
  3. 卖出用 FAK:只和当下现有买盘成交,吃不完的部分立即作废,不留挂单。
     实测触发后买盘几十分钟内归零,若用 GTC 残单挂在低价,可能在空盘时被人以 1 分钱接走。
     每分钟重新评估,还在跌破区就再卖。
  4. 卖出底价 SELL_FLOOR:买盘低于此价不卖(剩余价值已不足一两块钱,不值得冒逆转被砍的险)。
  5. 数量按链上实际余额向下取整到 0.01 股;低于盘口最小下单量不下。
  6. 同一标的 COOLDOWN 秒内不重复下单。
  7. 开关:存在文件 STOP_LOSS_LIVE 或加 --execute 即实盘;--record 强制只记录。

阈值按入场价分档(依据历史回测,赛中数据攒够后再校准):
  入场>=0.65 -> bid<=0.12 ; 0.50-0.65 -> <=0.15 ; <0.50 -> <=0.18
"""
import json, os, sys, math, time, datetime, argparse
import requests

BASE = "/root/polymarket_bot"
CREDS = BASE + "/.clob_creds"
LOG = BASE + "/stop_loss_events.jsonl"
LASTBID = BASE + "/.stop_loss_lastbid.json"
ATTEMPTS = BASE + "/.stop_loss_attempts.json"
LIVE_SWITCH = BASE + "/STOP_LOSS_LIVE"
GAMMA = "https://gamma-api.polymarket.com/events"
BOOK = "https://clob.polymarket.com/book"
POSITIONS = "https://data-api.polymarket.com/positions"

THRESHOLDS = [(0.65, 1.01, 0.12), (0.50, 0.65, 0.15), (0.00, 0.50, 0.18)]
SELL_FLOOR = 0.03
COOLDOWN = 120
LIVE_WINDOW_H = 6
DEFAULT_MIN_SIZE = 5.0


def thr_for(buy):
    for lo, hi, t in THRESHOLDS:
        if lo <= buy < hi:
            return t
    return None


def floor2(x):
    return math.floor(x * 100 + 1e-9) / 100.0


def _load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, obj):
    try:
        with open(path, "w") as f:
            json.dump(obj, f)
    except Exception:
        pass


def fetch_positions(funder):
    try:
        pos = requests.get(POSITIONS, params={"user": funder, "limit": 500}, timeout=20).json()
    except Exception as e:
        print("[stop_loss] 取持仓失败: %s" % str(e)[:120])
        return None
    if not isinstance(pos, list):
        print("[stop_loss] 持仓接口返回异常(%s): %s" % (type(pos).__name__, str(pos)[:160]))
        return None
    return pos


def _pt(s):
    if not s:
        return None
    try:
        s = str(s).replace("Z", "+00:00").replace(" ", "T")
        if s.endswith("+00"):
            s += ":00"
        t = datetime.datetime.fromisoformat(s)
        return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def classify(ev, now):
    """纯函数。gamma 的 live 只覆盖部分赛事(ITF、部分挑战赛从不标),
    没标 live 时用 gamma 自己的开赛时间兜底:开赛后 LIVE_WINDOW_H 小时内且未结束,视为在打。"""
    live, ended, closed = ev.get("live"), ev.get("ended"), ev.get("closed")
    period, score = ev.get("period"), ev.get("score")
    if live:
        return ("LIVE", "正在打(%s,比分 %s)" % (period, score))
    if ended or closed:
        return ("OVER", "已结束(%s,比分 %s)" % (period, score))
    gs = _pt((ev.get("markets") or [{}])[0].get("gameStartTime") or ev.get("startTime"))
    if gs is None:
        return ("NOT_STARTED", "未在打,且无开赛时间")
    mins = (now - gs).total_seconds() / 60
    if mins < 0:
        return ("NOT_STARTED", "未开打(距开赛 %.0f 分)" % -mins)
    if mins <= LIVE_WINDOW_H * 60:
        return ("LIVE", "已开赛 %.0f 分(gamma 未标 live,按开赛时间判断)" % mins)
    return ("UNKNOWN", "开赛时间已过 %.1f 小时仍未结束,疑似延期/取消" % (mins / 60))


def gamma_state(slug, cache, now=None):
    """返回 (LIVE/OVER/NOT_STARTED/UNKNOWN, 详情),判据见 classify"""
    if slug in cache:
        return cache[slug]
    try:
        r = requests.get(GAMMA, params={"slug": slug}, timeout=20)
        r.raise_for_status()
        d = r.json()
        evs = d if isinstance(d, list) else d.get("events", [])
        ev = evs[0] if evs else None
    except Exception as e:
        cache[slug] = ("UNKNOWN", "gamma 查询失败: %s" % type(e).__name__)
        return cache[slug]
    if not ev:
        cache[slug] = ("UNKNOWN", "gamma 查不到该 slug")
        return cache[slug]
    cache[slug] = classify(ev, now or datetime.datetime.now(datetime.timezone.utc))
    return cache[slug]


def book(tk):
    """返回 (bids[(价,量)]降序, best_ask, min_order_size)"""
    try:
        b = requests.get(BOOK, params={"token_id": tk}, timeout=10).json()
        bids = sorted(((float(x["price"]), float(x["size"])) for x in (b.get("bids") or [])), reverse=True)
        asks = sorted(float(x["price"]) for x in (b.get("asks") or []))
        mos = b.get("min_order_size")
        return bids, (asks[0] if asks else None), (float(mos) if mos else DEFAULT_MIN_SIZE)
    except Exception:
        return [], None, DEFAULT_MIN_SIZE


def evaluate(positions, state_of, book_of):
    """纯判断,不下单。先看盘口(便宜),只有跌破阈值才查 gamma 状态。"""
    out = []
    for p in positions:
        if not isinstance(p, dict):
            continue
        try:
            size = float(p.get("size") or 0)
            buy = float(p.get("avgPrice"))
        except (TypeError, ValueError):
            continue
        if size <= 0.01:
            continue
        tk = str(p.get("asset") or "")
        d = dict(token=tk, title=str(p.get("title") or "")[:46], outcome=p.get("outcome"),
                 size=round(size, 4), buy=round(buy, 4), cost=round(size * buy, 2))
        if p.get("redeemable"):
            d["action"] = "SKIP_REDEEMABLE"; out.append(d); continue
        th = thr_for(buy)
        slug = p.get("eventSlug") or p.get("slug")
        d["threshold"] = th
        if th is None or not tk or not slug:
            d["action"] = "SKIP_NOINFO"; out.append(d); continue
        bids, ask, mos = book_of(tk)
        top = bids[0][0] if bids else 0.0
        d.update(top_bid=top, best_ask=ask, bid_depth=round(sum(q for _, q in bids), 2), min_size=mos)
        if top > th:
            d["action"] = "HOLD"; out.append(d); continue
        st, detail = state_of(slug)
        d.update(state=st, state_detail=detail)
        if st != "LIVE":
            d["action"] = "SKIP_" + st
        elif top < SELL_FLOOR:
            d["action"] = "BELOW_FLOOR"
        else:
            d["action"] = "SELL"
        out.append(d)
    return out


def get_client(cr):
    from py_clob_client_v2.client import ClobClient
    from py_clob_client_v2.clob_types import ApiCreds
    return ClobClient("https://clob.polymarket.com", key=cr["private_key"], chain_id=137,
                      creds=ApiCreds(api_key=cr["api_key"], api_secret=cr["api_secret"],
                                     api_passphrase=cr["api_passphrase"]),
                      signature_type=cr.get("signature_type", 1), funder=cr.get("funder"))


def conditional_balance(client, tk):
    from py_clob_client_v2.clob_types import BalanceAllowanceParams, AssetType
    b = client.get_balance_allowance(params=BalanceAllowanceParams(asset_type=AssetType.CONDITIONAL, token_id=tk))
    return int(b.get("balance", 0)) / 1e6


def sell_fak(client, tk, qty):
    from py_clob_client_v2 import OrderArgs, OrderType, PartialCreateOrderOptions, Side
    tick_s = str(client.get_tick_size(tk))
    tick = float(tick_s)
    px = round(math.ceil(SELL_FLOOR / tick - 1e-9) * tick, 4)
    resp = client.create_and_post_order(
        order_args=OrderArgs(token_id=tk, price=px, size=qty, side=Side.SELL),
        options=PartialCreateOrderOptions(tick_size=tick_s),
        order_type=OrderType.FAK)
    return resp, px


def notify(text):
    try:
        sys.path.insert(0, BASE)
        from telegram_push import send
        send(text)
    except Exception as e:
        print("   (通知失败: %s)" % e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true", help="实盘卖出")
    ap.add_argument("--record", action="store_true", help="强制只记录(优先级最高)")
    a = ap.parse_args()
    live = (a.execute or os.path.exists(LIVE_SWITCH)) and not a.record
    mode = "EXECUTE" if live else "RECORD"
    now = datetime.datetime.now(datetime.timezone.utc)

    cr = _load(CREDS, {})
    positions = fetch_positions(cr.get("funder"))
    if positions is None:
        return
    cache = {}
    decisions = evaluate(positions, lambda s: gamma_state(s, cache), book)

    attempts = _load(ATTEMPTS, {})
    client = None
    for d in decisions:
        d["ts"] = now.isoformat()
        d["mode"] = mode
        d["placed"] = False
        if d["action"] != "SELL":
            continue
        print("  ★SELL %-46s 入场%.3f bid%.3f(阈值%.2f) %.2f股 成本$%.2f | %s"
              % (d["title"], d["buy"], d["top_bid"], d["threshold"], d["size"], d["cost"], d.get("state_detail", "")))
        if not live:
            continue
        tk = d["token"]
        if time.time() - float(attempts.get(tk, 0)) < COOLDOWN:
            d["note"] = "冷却中"; continue
        attempts[tk] = time.time()
        try:
            client = client or get_client(cr)
            bal = conditional_balance(client, tk)
            qty = floor2(min(d["size"], bal))
            if qty < (d.get("min_size") or DEFAULT_MIN_SIZE):
                d["note"] = "可卖数量 %.2f 低于最小下单量" % qty; continue
            resp, px = sell_fak(client, tk, qty)
            d.update(placed=True, sell_qty=qty, floor_px=px, resp=str(resp)[:300])
            print("     >>> FAK 卖出 %.2f 股(底价 %.2f): %s" % (qty, px, str(resp)[:140]))
            notify("🔻 *赛中止损*\n%s\n入场 %.3f → 买盘 %.3f(阈值 %.2f)\n市价卖出 %.2f 股,预计收回约 $%.2f\n%s"
                   % (d["title"], d["buy"], d["top_bid"], d["threshold"], qty, qty * d["top_bid"], d.get("state_detail", "")))
        except Exception as e:
            d["error"] = str(e)[:300]
            print("     ✗ 卖出失败: %s" % str(e)[:200])
    if live:
        _save(ATTEMPTS, attempts)

    # 只记跌破阈值的情况,且(bid,状态,动作)变化时才写,避免每分钟重复
    lastb = _load(LASTBID, {})
    wrote = 0
    with open(LOG, "a") as f:
        for d in decisions:
            if d["action"] in ("HOLD", "SKIP_REDEEMABLE", "SKIP_NOINFO"):
                continue
            key = "%s|%s|%s" % (d.get("top_bid"), d.get("state"), d["action"])
            if lastb.get(d["token"]) != key or d.get("placed") or d.get("error"):
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
                lastb[d["token"]] = key
                wrote += 1
    _save(LASTBID, lastb)

    held = sum(1 for d in decisions if d["action"] != "SKIP_REDEEMABLE")
    below = [d for d in decisions if d["action"] not in ("HOLD", "SKIP_REDEEMABLE", "SKIP_NOINFO")]
    sells = [d for d in decisions if d["action"] == "SELL"]
    print("[stop_loss] %s | 持仓 %d | 跌破阈值 %d(其中在打 %d) | 新记录 %d"
          % (mode, held, len(below), len(sells), wrote))


if __name__ == "__main__":
    main()
