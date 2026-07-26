#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""spread 门审计(只读)— 2026-07-26 上线的 MAX_SPREAD_REAL=0.20 定期复核。
用法: sudo /usr/bin/python3 /root/polymarket_bot/gate_audit.py
输出: 1)门拦截记录+被拦候选影子结局(门拦对了吗) 2)机器人时代三表更新(tier/spread/mid月度)
判定铁律: n>=30 才可下结论; 全程只读(ro 模式), 不写任何东西。"""
import re, sqlite3

LOG = "/root/polymarket_bot/auto_trade.log"
GATE = "2026-07-26 17:13"
cur = None; gated = []
for ln in open(LOG, encoding="utf-8", errors="replace"):
    m = re.search(r"AUTO TRADE.*?(\d{4}-\d\d-\d\d \d\d:\d\d)", ln)
    if m: cur = m.group(1)
    m = re.search(r"- (.+?): WIDE_SPREAD spread=([\d.]+)", ln)
    if m and cur and cur >= GATE:
        gated.append((cur, m.group(1), float(m.group(2))))

c = sqlite3.connect("file:/root/polymarket_data/shadow_book.db?mode=ro", uri=True).cursor()
print("== 1. 门拦截审计 ==")
print("  拦截次数:", len(gated))
w = l = p = 0; pnl = cost = 0.0
for t, asset, sp in gated:
    r = c.execute("""SELECT outcome, price FROM candidates
        WHERE asset=? AND status='APPROVED' AND run_timestamp LIKE ?
        ORDER BY id DESC LIMIT 1""", (asset, t[:13] + "%")).fetchone()
    if not r or r[0] not in ("WIN", "LOSS"):
        p += 1; continue
    pr = float(r[1] or 0); cost += pr
    if r[0] == "WIN": w += 1; pnl += (1 - pr)
    else: l += 1; pnl -= pr
print("  被拦候选影子结局: %d胜 %d负 %d未结算 | 影子单位ROI %+.1f%% | %s"
      % (w, l, p, 100.0 * pnl / cost if cost else 0.0,
         "n>=30 可判" if (w + l) >= 30 else "<30 继续攒"))
print("  (影子ROI 越差 = 门拦得越对; 若显著为正且 n>=30, 门应受审)")

tok = {}
for tk, f, st, sp, ti, ss, rp, rt in c.execute("""
    SELECT ca.token_id, rf.filled_amount, rf.recommended_stake, rf.spread, rf.tier,
           rf.settle_status, rf.real_pnl, rf.run_timestamp
    FROM real_fills rf JOIN candidates ca ON rf.candidate_id=ca.id
    WHERE rf.run_timestamp >= '2026-06-05'"""):
    d = tok.setdefault(str(tk), {"f": 0.0, "sp": sp, "ti": ti, "ss": "pending", "pnl": None, "m": rt[:7]})
    d["f"] = max(d["f"], f or 0.0)
    if ss != "pending" and d["ss"] == "pending": d["ss"], d["pnl"] = ss, rp
    if rt[:7] > d["m"]: d["m"] = rt[:7]

def line(name, g):
    if not g: return
    fl = [x for x in g if x["f"] > 0]; res = [x for x in fl if x["ss"] in ("win", "loss")]
    wn = sum(1 for x in res if x["ss"] == "win")
    cs = sum(x["f"] for x in res); pn = sum(x["pnl"] or 0.0 for x in res)
    print("  %-14s | token %4d | 成交 %3d | 结算 %3d: %d胜%d负 | ROI %+7.1f%% | %s"
          % (name, len(g), len(fl), len(res), wn, len(res) - wn,
             100.0 * pn / cs if cs else 0.0, "OK" if len(res) >= 30 else "<30"))

v = list(tok.values())
print("== 2. 机器人时代三表更新(>=06-05) ==")
for t in ("deep", "mid", "stable"): line(t, [x for x in v if x["ti"] == t])
for lo, hi in [(0, .05), (.05, .20), (.20, 9)]:
    line("spread %.2f-%.2f" % (lo, hi), [x for x in v if x["sp"] is not None and lo <= x["sp"] < hi])
for m in ("2026-06", "2026-07", "2026-08"): line("mid " + m, [x for x in v if x["ti"] == "mid" and x["m"] == m])
c.close()
print()
print("完成, 全程只读。三悬案判定: 0.05-0.20 带 n>=30 后定归属; mid 持续收敛则观察解除; 门槛调整需本表 n>=30 支撑。")
