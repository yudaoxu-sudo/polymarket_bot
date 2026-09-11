#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stop_loss.py — 赛中止损 (2026-09-08)

原则(徐宇凡 2026-09-08 定):
  * 只止损,不止盈
  * 不管流动性 —— 没买盘也照挂,可能突然有人接单
  * 卖出方式 = 挂 GTC 限价卖单等人接,不是吃现有买盘
  * 当前阶段:RECORD 只记录不卖,攒够数据再开实盘

阈值按入场价分档,依据历史回测(注:来自赛前数据,赛中反弹率大概率更低,
即现阈值偏保守;jsonl 日志攒够赛中样本后可校准):
  入场>=0.65  跌到<=0.20 反弹27.8% > 卖价19%   -> 高位要给翻盘空间,阈值 0.12
  入场0.50-0.65 跌到<=0.15 反弹 6.7% < 卖价14.2% -> 最该卖,阈值 0.15
  入场<0.50   跌到<=0.15 反弹10.0% < 卖价14.2% -> 该卖,阈值放宽 0.18

用法:
  python3 stop_loss.py            # RECORD 只记录(cron 用这个)
  python3 stop_loss.py --execute  # 真实挂卖单
"""
import json, sys, sqlite3, datetime, argparse
import requests

BASE = "/root/polymarket_bot"
DB = "/root/polymarket_data/shadow_book.db"
CREDS = BASE + "/.clob_creds"
LOG = BASE + "/stop_loss_events.jsonl"
STATE = BASE + "/.stop_loss_fired.json"   # 已触发过的 token,避免重复挂单
LASTBID = BASE + "/.stop_loss_lastbid.json"  # 上次记录的 bid,只在变化时才写日志
# 2026-09-09: 原来每分钟给同一标的记一条,一天 1.6MB,99%是重复的 bid=0.000。
# 改成只在 bid 变化时记 —— 轨迹信息一点不丢,体积降两个数量级。

THRESHOLDS = [(0.65, 1.01, 0.12),
              (0.50, 0.65, 0.15),
              (0.00, 0.50, 0.18)]


def thr_for(buy):
    for lo, hi, t in THRESHOLDS:
        if lo <= buy < hi:
            return t
    return None


def book(tk):
    try:
        b = requests.get("https://clob.polymarket.com/book",
                         params={"token_id": tk}, timeout=10).json()
        bids = sorted(((float(x["price"]), float(x["size"]))
                       for x in (b.get("bids") or [])), reverse=True)
        asks = sorted((float(x["price"]) for x in (b.get("asks") or [])))
        return bids, (asks[0] if asks else None)
    except Exception:
        return [], None


def notify(text):
    try:
        sys.path.insert(0, BASE)
        from telegram_push import send
        send(text)
    except Exception as e:
        print("   (通知失败: %s)" % e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true", help="真实挂卖单(默认只记录)")
    a = ap.parse_args()
    live = a.execute
    now = datetime.datetime.now(datetime.timezone.utc)

    try:
        fired = set(json.load(open(STATE)))
    except Exception:
        fired = set()

    cr = json.load(open(CREDS))
    try:
        pos = requests.get("https://data-api.polymarket.com/positions",
                           params={"user": cr.get("funder")}, timeout=20).json()
    except Exception as e:
        print("[stop_loss] 取持仓失败: %s" % str(e)[:120]); return
    # 2026-09-11 修:data-api 偶尔返回字符串(错误信息)而非列表,
    # 原来直接 p.get() 会抛 AttributeError 导致整轮跳过。
    # 止损窗口只有几分钟,漏一轮就可能错过唯一能卖的时刻,所以必须防住。
    if not isinstance(pos, list):
        print("[stop_loss] 持仓接口返回异常(%s): %s" % (type(pos).__name__, str(pos)[:160]))
        return
    alive = []
    for p in pos:
        if not isinstance(p, dict):
            continue
        try:
            if float(p.get("size") or 0) > 0.01:
                alive.append(p)
        except (TypeError, ValueError):
            continue
    con = sqlite3.connect(DB); con.row_factory = sqlite3.Row

    client = None
    if live:
        from py_clob_client_v2.client import ClobClient
        from py_clob_client_v2.clob_types import ApiCreds
        client = ClobClient("https://clob.polymarket.com", key=cr["private_key"], chain_id=137,
                            creds=ApiCreds(api_key=cr["api_key"], api_secret=cr["api_secret"],
                                           api_passphrase=cr["api_passphrase"]),
                            signature_type=cr.get("signature_type", 1), funder=cr.get("funder"))

    hits, checked = [], 0
    for p in alive:
        tk = str(p.get("asset")); size = float(p.get("size") or 0)
        title = str(p.get("title") or "")[:46]
        r = con.execute("""SELECT a.limit_price bp, c.start_time st
                           FROM auto_orders a LEFT JOIN candidates c ON c.id = a.candidate_id
                           WHERE a.token_id=? ORDER BY a.placed_at DESC LIMIT 1""", (tk,)).fetchone()
        if not r or r["bp"] is None:
            continue
        buy = float(r["bp"])
        mins_in = None
        if r["st"]:
            try:
                s = datetime.datetime.fromisoformat(str(r["st"]).replace("Z", "+00:00"))
                mins_in = (now - s).total_seconds() / 60.0
            except Exception:
                pass
        if mins_in is None or mins_in < 0:      # 未开赛,不碰
            continue
        checked += 1
        th = thr_for(buy)
        if th is None:
            continue
        bids, ask = book(tk)
        top = bids[0][0] if bids else 0.0
        if top > th:
            continue
        # ── 触发 ──(不管有没有买盘,照记照挂)
        rec = dict(ts=now.isoformat(), token=tk, title=title, size=size, buy=buy,
                   threshold=th, top_bid=top, best_ask=ask,
                   bid_depth=sum(q for _, q in bids), mins_into_match=round(mins_in, 1),
                   cost=round(size * buy, 2), mode="EXECUTE" if live else "RECORD",
                   placed=False)
        tag = "已挂过" if tk in fired else "★触发"
        print("  %s %-46s 买%.3f bid%.3f(阈值%.2f) %.1f股 成本$%.2f 开赛后%.0f分 买盘%.0f"
              % (tag, title, buy, top, th, size, size * buy, mins_in, rec["bid_depth"]))
        if live and tk not in fired:
            try:
                from py_clob_client_v2.clob_types import OrderArgs, OrderType, PartialCreateOrderOptions
                from py_clob_client_v2.order_builder.constants import SELL
                # 2026-09-09 实测结论:限价挂单没用。8个触发标的里7个触发后价格
                # 一路向下再没回来,买盘 46%~100% 的时间为 0。唯一能卖的窗口是触发
                # 那一瞬间。所以改成市价:挂在最差买档之下,确保立即吃穿现有买盘。
                if not bids:
                    raise RuntimeError("无买盘,市价单无法成交")
                worst = bids[-1][0]
                px = max(round(worst - 0.01, 2), 0.01)
                tick = "0.01"
                resp = client.create_and_post_order(
                    order_args=OrderArgs(token_id=tk, price=px, size=round(size, 2), side=SELL),
                    options=PartialCreateOrderOptions(tick_size=tick),
                    order_type=OrderType.GTC)
                rec["placed"] = True; rec["sell_px"] = px; rec["resp"] = str(resp)[:300]
                fired.add(tk)
                print("     >>> 已挂卖单 %.1f股 @%.2f: %s" % (size, px, str(resp)[:140]))
                notify("🔻 *赛中止损挂单*\n%s\n买入 %.3f → 现 bid %.3f\n挂卖 %.1f 股 @%.2f (成本 $%.2f)"
                       % (title, buy, top, size, px, size * buy))
            except Exception as e:
                rec["error"] = str(e)[:300]
                print("     ✗ 挂单失败: %s" % str(e)[:180])
        hits.append(rec)

    if hits:
        try:
            lastb = json.load(open(LASTBID))
        except Exception:
            lastb = {}
        wrote = 0
        with open(LOG, "a") as f:
            for rec in hits:
                k = rec["token"]
                if lastb.get(k) != rec["top_bid"]:      # 只在 bid 变化时记
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    lastb[k] = rec["top_bid"]
                    wrote += 1
        try:
            json.dump(lastb, open(LASTBID, "w"))
        except Exception:
            pass
        if wrote:
            print("  (写入 %d 条新记录, %d 条 bid 未变已跳过)" % (wrote, len(hits) - wrote))
    if live:
        try:
            json.dump(sorted(fired), open(STATE, "w"))
        except Exception:
            pass
    if hits or checked:
        print("[stop_loss] %s | 已开赛持仓 %d | 触发 %d"
              % ("EXECUTE" if live else "RECORD", checked, len(hits)))


if __name__ == "__main__":
    main()
