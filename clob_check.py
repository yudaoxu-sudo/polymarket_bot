#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CLOB 连接自检(只读,不下单): 从.clob_creds读凭证, 验证能连、查余额、查盘口。"""
import json, sys
CREDS="/root/polymarket_bot/.clob_creds"
def main():
    try:
        cr=json.load(open(CREDS))
    except Exception as e:
        print("✗ 读凭证失败:", e); sys.exit(1)
    from py_clob_client_v2.client import ClobClient
    from py_clob_client_v2 import ApiCreds
    from py_clob_client_v2.clob_types import BalanceAllowanceParams
    c=ClobClient(host="https://clob.polymarket.com", chain_id=137,
        key=cr["private_key"],
        creds=ApiCreds(api_key=cr["api_key"], api_secret=cr["api_secret"], api_passphrase=cr["api_passphrase"]),
        signature_type=cr["signature_type"], funder=cr["funder"])
    print("✓ client 初始化成功 (从.clob_creds读, 未打印敏感内容)")
    # 1. 查余额
    ba=c.get_balance_allowance(BalanceAllowanceParams(asset_type="COLLATERAL"))
    bal=int(ba.get("balance","0"))/1e6
    print(f"✓ 可用余额: ${bal:.2f} pUSD")
    # 2. 查当前挂单
    try:
        o=c.get_open_orders(); print(f"✓ 当前挂单: {len(o) if o else 0} 个")
    except Exception as e:
        print(f"  挂单查询: {e}")
    # 3. 拿最近一轮 APPROVED 的 token 试查盘口(只读)
    import sqlite3
    db=sqlite3.connect("/root/polymarket_data/shadow_book.db");cur=db.cursor()
    cur.execute("SELECT token_id,event_title FROM candidates WHERE status=\"APPROVED\" AND token_id!=\"\" ORDER BY run_timestamp DESC LIMIT 1")
    r=cur.fetchone();db.close()
    if r:
        tk=str(r[0])
        try:
            bid=float(c.get_price(tk,"BUY")["price"]); ask=float(c.get_price(tk,"SELL")["price"])
            tick=float(c.get_tick_size(tk))
            print(f"✓ 盘口查询成功 ({r[1][:30]}): bid={bid} ask={ask} tick={tick}")
        except Exception as e:
            print(f"  盘口查询: {e}")
    else:
        print("  (当前无APPROVED, 跳过盘口测试)")
    print("\n✓ 连接自检完成, 全程只读未下单")
if __name__=="__main__": main()
