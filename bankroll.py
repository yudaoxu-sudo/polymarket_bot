# -*- coding: utf-8 -*-
"""按真实账户总资金动态定本金(2026-09-29)。

口径:总资金 = 钱包 USDC + 持仓市值。
  挂单锁定的钱不另算 —— Polymarket 的限价单不会把钱真的扣走,那还是同一笔现金。
  (2026-09-22 之前我把两者相加,把账户总额报成了 $462,实际只有 $237。)

为什么要动态:config 里写死 BANKROLL=300,而账户已经跌到 $181,
  等于一直在按 1.7 倍超额下注,单笔最大押到过本金的 16%。

取不到数就退回上次成功的值,再退回 config 里的默认值 —— 绝不因为接口抽风而放大下注。
"""
import json
import os
import subprocess
import time

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(BASE, ".bankroll_cache.json")
VENV_PY = os.path.join(BASE, ".venv-clob/bin/python")
MIN_BANKROLL = 20.0      # 低于这个数就不下单了(返回 0,引擎自然算出 0 金额)
MAX_GROWTH = 1.5         # 一次最多比上次高 50%,防接口异常把仓位放大
STALE_SEC = 3600         # 缓存超过这么久还取不到新值,就当缓存不可信

PROBE = r'''
import json, sys, requests
sys.path.insert(0, "%s")
cr = json.load(open("%s/.clob_creds"))
from py_clob_client_v2.client import ClobClient
from py_clob_client_v2.clob_types import ApiCreds, BalanceAllowanceParams, AssetType
c = ClobClient("https://clob.polymarket.com", key=cr["private_key"], chain_id=137,
               creds=ApiCreds(api_key=cr["api_key"], api_secret=cr["api_secret"],
                              api_passphrase=cr["api_passphrase"]),
               signature_type=cr.get("signature_type", 1), funder=cr.get("funder"))
cash = int(c.get_balance_allowance(params=BalanceAllowanceParams(asset_type=AssetType.COLLATERAL)).get("balance", 0)) / 1e6
v = requests.get("https://data-api.polymarket.com/value", params={"user": cr["funder"]}, timeout=20).json()
pos = float(v[0]["value"]) if v else 0.0
print(json.dumps({"cash": cash, "pos": pos}))
''' % (BASE, BASE)


def _read_cache():
    try:
        with open(CACHE) as f:
            d = json.load(f)
        return float(d["bankroll"]), float(d.get("ts", 0))
    except Exception:
        return None, 0


def _write_cache(v, cash, pos):
    try:
        with open(CACHE, "w") as f:
            json.dump({"bankroll": v, "cash": cash, "pos": pos, "ts": time.time()}, f)
    except Exception:
        pass


def _probe(timeout=45):
    out = subprocess.run([VENV_PY, "-c", PROBE], capture_output=True, timeout=timeout)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or b"")[-200:].decode("utf-8", "replace"))
    d = json.loads(out.stdout.decode().strip().splitlines()[-1])
    return float(d["cash"]), float(d["pos"])


def live_bankroll(default, verbose=True):
    """返回这一轮该用的本金。任何异常都不会放大仓位。"""
    cached, cached_ts = _read_cache()
    try:
        cash, pos = _probe()
        total = cash + pos
    except Exception as e:
        if cached is not None and time.time() - cached_ts < STALE_SEC:
            if verbose:
                print("  [本金] 查询失败(%s),沿用上次 $%.2f" % (str(e)[:60], cached))
            return cached
        if verbose:
            print("  [本金] 查询失败(%s)且无可用缓存,退回默认 $%.2f" % (str(e)[:60], default))
        return default
    if cached is not None and total > cached * MAX_GROWTH:
        capped = cached * MAX_GROWTH
        if verbose:
            print("  [本金] 实测 $%.2f 比上次 $%.2f 高太多,本轮先按 $%.2f 用" % (total, cached, capped))
        _write_cache(capped, cash, pos)
        return capped
    _write_cache(total, cash, pos)
    if total < MIN_BANKROLL:
        if verbose:
            print("  [本金] 总资金只剩 $%.2f,低于下限 $%.0f —— 本轮不下单" % (total, MIN_BANKROLL))
        return 0.0
    if verbose:
        print("  [本金] 现金 $%.2f + 持仓 $%.2f = $%.2f" % (cash, pos, total))
    return total


def current(default):
    """给 auto_trade 用:直接读缓存,不再查一次接口"""
    v, ts = _read_cache()
    if v is None or time.time() - ts > STALE_SEC:
        return default
    return v
