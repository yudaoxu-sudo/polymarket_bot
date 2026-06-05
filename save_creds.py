#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""派生凭证并写入权限600文件 .clob_creds (不打印到屏幕)。私钥从环境变量PK读。"""
import os, sys, json, stat
HOST="https://clob.polymarket.com"; CHAIN_ID=137
FUNDER="0x1039D34fcb3BD1a83622B7D3C590509cBbDF2914"
SIG_TYPE=1
CREDS_FILE="/root/polymarket_bot/.clob_creds"
pk=os.environ.get("PK")
if not pk:
    print("✗ 未读到 PK"); sys.exit(1)
try:
    from py_clob_client_v2.client import ClobClient
    c=ClobClient(host=HOST, chain_id=CHAIN_ID, key=pk, signature_type=SIG_TYPE, funder=FUNDER)
    creds=c.create_or_derive_api_key()
    data={
        "api_key": creds.api_key,
        "api_secret": creds.api_secret,
        "api_passphrase": creds.api_passphrase,
        "funder": FUNDER,
        "signature_type": SIG_TYPE,
        "private_key": pk,   # 下单签名需要; 文件权限600保护
    }
    with open(CREDS_FILE,"w") as f:
        json.dump(data,f)
    os.chmod(CREDS_FILE, stat.S_IRUSR|stat.S_IWUSR)  # 600 仅root读写
    print(f"✓ 凭证+私钥已写入 {CREDS_FILE} (权限600)")
    print(f"  apiKey 末6位 ...{creds.api_key[-6:]} (完整内容已在文件,未打印)")
    import subprocess; print("  权限确认:"); subprocess.run(["ls","-l",CREDS_FILE])
except Exception as e:
    print("✗ 失败:", type(e).__name__, e)
