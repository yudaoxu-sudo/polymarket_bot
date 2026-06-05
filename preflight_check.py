#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Polymarket CLOB V2 连接自检 (只读,不下单)。私钥从环境变量读。"""
import os, sys
HOST="https://clob.polymarket.com"; CHAIN_ID=137
def main():
    pk=os.environ.get("PK"); dw=os.environ.get("DEPOSIT_WALLET")
    if not pk: print("✗ 未读到 PK"); sys.exit(1)
    if not dw: print("✗ 未读到 DEPOSIT_WALLET"); sys.exit(1)
    print(f"✓ 私钥末4位 ...{pk[-4:]} | deposit {dw[:6]}...{dw[-4:]}")
    try:
        from py_clob_client_v2 import ApiCreds, ClobClient, SignatureTypeV2
        from py_clob_client_v2.clob_types import BalanceAllowanceParams
        print("✓ py_clob_client_v2 导入成功")
    except Exception as e:
        print(f"✗ 导入失败: {e}"); sys.exit(1)
    try:
        c1=ClobClient(host=HOST,chain_id=CHAIN_ID,key=pk,signature_type=SignatureTypeV2.POLY_1271,funder=dw)
        creds=c1.create_or_derive_api_key()
        print(f"✓ 凭证派生成功 apiKey=...{creds.api_key[-6:]}")
    except Exception as e:
        print(f"✗ 凭证派生失败: {e}"); sys.exit(1)
    try:
        c=ClobClient(host=HOST,chain_id=CHAIN_ID,key=pk,creds=creds,signature_type=SignatureTypeV2.POLY_1271,funder=dw)
        print("✓ L2 client 初始化成功")
    except Exception as e:
        print(f"✗ client 初始化失败: {e}"); sys.exit(1)
    try:
        ba=c.get_balance_allowance(BalanceAllowanceParams(asset_type="COLLATERAL"))
        print(f"✓ 余额/授权查询成功, 原始返回:\n  {ba}")
    except Exception as e:
        print(f"✗ 余额/授权查询失败(可能未approve): {e}")
    try:
        o=c.get_open_orders(); print(f"✓ 当前挂单: {len(o) if o else 0} 个")
    except Exception as e:
        print(f"✗ 挂单查询失败(不致命): {e}")
    print("\n===== 自检完成(全程只读,未下单) =====")
if __name__=="__main__": main()
