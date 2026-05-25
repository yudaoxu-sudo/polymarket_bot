"""
backfill_refund_audit.py - 历史 REFUND 回填脚本
扫描所有 outcome=REFUND 的标的,用 Polymarket gamma API 重判。
默认 dry-run,加 --commit 才真写 DB。
用法:
    python3 backfill_refund_audit.py            # dry-run,只打印
    python3 backfill_refund_audit.py --commit   # 真写 DB
"""
import sys
import json
import time
import requests
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from db_logger import _get_conn

COMMIT = "--commit" in sys.argv

def check_polymarket(token_id, asset_name):
    """复用 settle_auto 的逻辑(轻量复刻,避免循环依赖)"""
    if not token_id or not asset_name:
        return None
    try:
        url = f"https://gamma-api.polymarket.com/markets?clob_token_ids={token_id}&closed=true"
        r = requests.get(url, timeout=10)
        data = r.json()
    except Exception as e:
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

def main():
    mode = "🔥 COMMIT 模式(将真写 DB)" if COMMIT else "👀 DRY-RUN 模式(只打印)"
    print(f"========== 回填扫描开始 {mode} ==========\n")
    conn = _get_conn()
    cur = conn.cursor()
    rows = cur.execute("""
        SELECT id, asset, sport, tier, price, token_id, note, run_timestamp
        FROM candidates
        WHERE status='APPROVED' AND outcome='REFUND' AND token_id IS NOT NULL
        ORDER BY run_timestamp
    """).fetchall()
    print(f"扫描标的总数: {len(rows)}\n")
    will_change_win = []
    will_change_loss = []
    keep_refund = []
    poly_unreachable = []
    for i, row in enumerate(rows, 1):
        rid, asset, sport, tier, price, token_id, old_note, ts = row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7]
        print(f"[{i}/{len(rows)}] id={rid} {asset} ({tier}/{price}) {ts[:10]} ... ", end="", flush=True)
        verified = check_polymarket(token_id, asset)
        if verified == "WIN":
            will_change_win.append((rid, asset, ts, price, old_note))
            print(f"✨ 改判 WIN")
        elif verified == "LOSS":
            will_change_loss.append((rid, asset, ts, price, old_note))
            print(f"❌ 改判 LOSS")
        elif verified == "REFUND":
            keep_refund.append((rid, asset, ts))
            print(f"✅ 真50-50 保持 REFUND")
        else:
            poly_unreachable.append((rid, asset, ts, old_note))
            print(f"⚠️ Polymarket 查不到 保持 REFUND")
        time.sleep(0.2)  # 防止打爆 Polymarket API
    print("\n========== 扫描汇总 ==========")
    print(f"将改判 WIN:    {len(will_change_win)} 单")
    print(f"将改判 LOSS:   {len(will_change_loss)} 单")
    print(f"真 50-50 保持: {len(keep_refund)} 单")
    print(f"查不到 保持:   {len(poly_unreachable)} 单")
    print(f"━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print(f"总计:          {len(rows)} 单\n")
    if will_change_win:
        print("【将改判 WIN 的标的】")
        for rid, asset, ts, price, old_note in will_change_win:
            print(f"  id={rid} | {asset} | {ts[:10]} | price={price} | 旧 note: {old_note}")
        print()
    if will_change_loss:
        print("【将改判 LOSS 的标的】")
        for rid, asset, ts, price, old_note in will_change_loss:
            print(f"  id={rid} | {asset} | {ts[:10]} | price={price} | 旧 note: {old_note}")
        print()
    if not COMMIT:
        print("👀 当前为 DRY-RUN,DB 未改动。")
        print("如果上述结果符合预期,跑:")
        print("   sudo python3 /root/polymarket_bot/backfill_refund_audit.py --commit")
        conn.close()
        return
    print("🔥 开始写入 DB...")
    for rid, asset, ts, price, old_note in will_change_win:
        cur.execute("UPDATE candidates SET outcome=?, note=? WHERE id=?",
                    ("WIN", f"BACKFILL_2026_05_25_POLYMARKET_VERIFIED_WIN | OLD:{old_note}", rid))
    for rid, asset, ts, price, old_note in will_change_loss:
        cur.execute("UPDATE candidates SET outcome=?, note=? WHERE id=?",
                    ("LOSS", f"BACKFILL_2026_05_25_POLYMARKET_VERIFIED_LOSS | OLD:{old_note}", rid))
    conn.commit()
    conn.close()
    print(f"✅ 已回填: WIN {len(will_change_win)} 单 + LOSS {len(will_change_loss)} 单")
    print(f"   保持 REFUND: {len(keep_refund) + len(poly_unreachable)} 单")

if __name__ == "__main__":
    main()
