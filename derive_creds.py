#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""邮箱/Magic账户: signer=私钥EOA, funder=Poly proxy地址, signature_type=1(代理)。"""
import os, sys
HOST="https://clob.polymarket.com"; CHAIN_ID=137
FUNDER="0x1039D34fcb3BD1a83622B7D3C590509cBbDF2914"  # Poly proxy钱包(钱在这)
pk=os.environ.get("PK")
if not pk:
    print("✗ 未读到 PK"); sys.exit(1)
try:
    from py_clob_client_v2.client import ClobClient
    from py_clob_client_v2.clob_types import BalanceAllowanceParams
    c=ClobClient(host=HOST, chain_id=CHAIN_ID, key=pk, signature_type=1, funder=FUNDER)
    creds=c.create_or_derive_api_key()
    print("===== 凭证派生成功(保存,勿发任何人) =====")
    print("API_KEY    =", creds.api_key)
    print("API_SECRET =", creds.api_secret)
    print("PASSPHRASE =", creds.api_passphrase)
    c2=ClobClient(host=HOST, chain_id=CHAIN_ID, key=pk, creds=creds, signature_type=1, funder=FUNDER)
    try:
        ba=c2.get_balance_allowance(BalanceAllowanceParams(asset_type="COLLATERAL"))
        print("\n===== pUSD 余额/授权 =====")
        print(ba)
    except Exception as e:
        print("\n✗ 余额查询失败:", e)
    print("\n===== 完成,请 unset PK =====")
except Exception as e:
    print("✗ 失败:", type(e).__name__, e)
