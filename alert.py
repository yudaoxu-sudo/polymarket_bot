"""
alert.py - 2026-05-27 创建
4 类报警:
  A. 数据源死亡 (run.log 出现 "Please make the payment" / "403 Forbidden")
  B. Polymarket 空载 (本次 cron Polymarket 拉到 0 场)
  C. APPROVED 长期 0 (连续 24h 无 APPROVED)
  D. API-Tennis 配额预警 (剩余天数 < 5 天)
不抑制重复 - 每次触发都发 TG。
"""
import re
import sys
from pathlib import Path
from datetime import datetime, timedelta
sys.path.insert(0, str(Path(__file__).resolve().parent))
from telegram_push import send
from db_logger import _get_conn

LOG_PATH = "/root/polymarket_bot/run.log"

def _check_data_source_dead(log_path=LOG_PATH, lookback_hours=1):
    """A. 扫 run.log 最近 N 小时内的内容,出现支付提示/403 就报警"""
    import re
    alerts = []
    try:
        with open(log_path, "r") as f:
            all_lines = f.readlines()
    except Exception as e:
        return alerts
    cutoff = datetime.now() - timedelta(hours=lookback_hours)
    ts_pattern = re.compile(r"\[(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})")
    recent_lines = []
    keep = False
    for ln in all_lines:
        m = ts_pattern.search(ln)
        if m:
            try:
                ts_str = m.group(1).replace("T", " ")
                ln_time = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
                keep = ln_time >= cutoff
            except Exception:
                pass
        if keep:
            recent_lines.append(ln)
    payment_keyword = "Please make the payment"
    forbidden_keyword = "403"
    has_payment = any(payment_keyword in ln for ln in recent_lines)
    has_403 = any(forbidden_keyword in ln and "Forbidden" in ln for ln in recent_lines)
    if has_payment:
        alerts.append("🔴 *报警 A: API-Tennis Key 失效*\n"
                      "run.log 检测到 `Please make the payment`\n"
                      "立即续新 Key,白嫖路线已成功 3 次")
    if has_403:
        alerts.append("🟡 *报警 A: Polymarket 403 Forbidden*\n"
                      "run.log 检测到 403,可能是限频或封 IP\n"
                      "等 5-10 分钟自动恢复,持续报错则检查 IP")
    return alerts

# ── 2026-08-28 追加:区分「真故障」和「远期盘还没开盘」──────────────────
# 起因:08-28 23:00 报警,候选 214 覆盖 16%。拆开看:12h 内开赛的盘覆盖 89%,
#      36h 以外的 174 个(美网正赛,08-30 才打)覆盖 0% —— 博彩商还没开盘,
#      加上 api_tennis_fetcher 本来就只抓 today/tomorrow 两天,后天的根本取不到。
# 对照:06-23 和 07-10 两次表面相似的报警,近期盘覆盖是 0% 和 2%,且整天不恢复
#      —— 那才是真故障(07-10 那次 API-Tennis 挂了三天,当时没报警没人发现)。
# 所以判据改成:全量覆盖低时,再看近期盘。近期盘健康 => 远期未开盘,不报。
# 只会抑制误报,不会掩盖真故障:真故障时近期盘同样取不到赔率。
NEAR_HOURS  = 12   # 只看这么多小时内开赛的盘
NEAR_MIN_N  = 10   # 近期盘少于这么多个,样本不足,照旧报警
NEAR_OK_PCT = 60   # 近期盘覆盖率达到这个数,判定数据源健康


def _near_term_coverage(hours=NEAR_HOURS):
    """最后一跑里,hours 小时内开赛的候选的赔率覆盖。

    返回 (n, covered, pct);任何异常或无样本时 pct 为 None,调用方据此放弃抑制。
    注意 start_time 存的是带时区的 UTC(2026-08-30T15:00:00+00:00),
    run_timestamp 是服务器本地 CST,两者不能直接比 —— 用 datetime() 归一到 UTC。
    """
    try:
        cur = _get_conn().cursor()
        row = cur.execute(
            "SELECT COUNT(*), SUM(p_raw IS NOT NULL) FROM candidates "
            "WHERE run_timestamp=(SELECT MAX(run_timestamp) FROM candidates) "
            "AND start_time IS NOT NULL "
            "AND datetime(start_time) < datetime('now', ?)",
            ("+%d hours" % hours,)).fetchone()
        n = int(row[0] or 0)
        k = int(row[1] or 0)
        return n, k, (int(round(k * 100.0 / n)) if n else None)
    except Exception:
        return 0, 0, None


def _check_odds_coverage(log_path=LOG_PATH, min_pct=30):
    """F. 赔率覆盖率过低就报警 —— 查结果,不查原因。

    为什么要有这条:2026-08-20 一天里瞎了三跑,
      08:00/09:00  API-Tennis key 欠费  -> 覆盖 2%
      13:00        Connection refused    -> 覆盖 0%
    报警 A 只 grep "Please make the payment" 和 "403",
    所以只抓到了第一种,网络故障那次静默通过 —— 90 个候选全成睁眼瞎,
    而 Telegram 照常推、"执行 0 个"照常显示,跟行情平淡长得一模一样。
    枚举已知失败话术永远追不上新的失败方式,所以这条改为测量结果:
    不管什么原因,只要这一跑的赔率覆盖率掉下去了,就喊。
    """
    alerts = []
    try:
        with open(log_path, "r") as f:
            lines = f.readlines()
    except Exception:
        return alerts
    if not lines:
        return alerts

    # 2026-09-20:对端 502 抽一下,单跑覆盖就归零,一天为此响了 4 次。
    # 改成连续两跑都低才报 —— 真故障会持续,抖动下一跑自愈。抓取端也已加重试。
    starts = []
    for i in range(len(lines) - 1, -1, -1):
        if "开始执行" in lines[i]:
            starts.append(i)
            if len(starts) == 2:
                break
    if not starts:
        return alerts
    tail = lines[starts[0]:]

    def _cov(block):
        mm = None
        for ln in block:
            g = re.search(r"候选\s*(\d+)\s*个.*?赔率覆盖\s*(\d+)\s*个.*?(\d+)%", ln)
            if g:
                mm = g
        if not mm:
            return None
        return int(mm.group(1)), int(mm.group(2)), int(mm.group(3))

    cur = _cov(tail)
    if cur is None:
        return alerts
    total, covered, pct = cur
    if total == 0 or pct >= min_pct:
        return alerts

    if len(starts) > 1:
        prev = _cov(lines[starts[1]:starts[0]])
        if prev is not None and prev[2] >= min_pct:
            print("[报警F] 这一跑覆盖 %d%%(%d/%d)偏低,但上一跑 %d%% 正常"
                  " -> 判定为数据源抖动,连续两跑都低才报警"
                  % (pct, covered, total, prev[2]))
            return alerts

    # 全量覆盖低,但近期盘健康 -> 是远期盘未开盘,不是故障
    near_n, near_k, near_pct = _near_term_coverage()
    if near_n >= NEAR_MIN_N and near_pct is not None and near_pct >= NEAR_OK_PCT:
        print("[报警F] 全量覆盖 %d%%(%d/%d)偏低,但 %dh 内开赛的盘覆盖 %d%%(%d/%d)正常"
              " -> 判定为远期盘尚未开盘,不报警"
              % (pct, covered, total, NEAR_HOURS, near_pct, near_k, near_n))
        return alerts

    # 能判断原因就带上,判断不了也照样报
    why = "原因未知"
    blob = "".join(tail)
    if "Please make the payment" in blob:
        why = "API-Tennis key 已欠费失效 -> 换 key: sudo bash /root/polymarket_bot/rotate_api_key.sh <新key>"
    elif "Connection refused" in blob or "Max retries exceeded" in blob:
        why = "网络层失败(Connection refused / 重试耗尽),多为对端抖动,通常下一跑自愈"
    elif "Timeout" in blob or "timed out" in blob:
        why = "请求超时"
    elif re.search(r"API-Tennis:\s*0\s*场", blob):
        why = "API-Tennis 返回 0 场(非欠费、非网络,需人工看 run.log)"

    if near_pct is None:
        near_txt = "%dh 内开赛的盘: 一个都没有,无法判断是不是真故障" % (NEAR_HOURS,)
    elif near_n < NEAR_MIN_N:
        near_txt = "%dh 内开赛的盘: 只有 %d 个(%d 个有赔率),不足 %d 个,样本太小无法判断" % (
            NEAR_HOURS, near_n, near_k, NEAR_MIN_N)
    else:
        near_txt = "%dh 内开赛的盘: %d/%d (%d%%) <- 这个也低才是真故障" % (
            NEAR_HOURS, near_k, near_n, near_pct)
    alerts.append("🔴 *报警 F: 这一跑赔率覆盖率异常低*\n"
                  "候选 %d 个,只有 %d 个有赔率(%d%% < %d%%)\n"
                  "%s\n"
                  "%s\n"
                  "⚠️ 覆盖率低时引擎判不了,会把候选全推进人工审查,"
                  "表现和\"今天行情平淡\"一模一样,别误判。"
                  % (total, covered, pct, min_pct, near_txt, why))
    return alerts


def _check_polymarket_empty(pm_event_count):
    """B. 本次 cron Polymarket 拉到 0 场"""
    if pm_event_count == 0:
        return ["🔴 *报警 B: Polymarket 空载*\n"
                "本次 cron 拉到 0 场比赛\n"
                "可能原因: Polymarket tag/series 又改了 / API 限频 / fetcher 出 bug"]
    return []

def _check_no_approved_24h():
    """C. 连续 24h 无 APPROVED"""
    cutoff_iso = (datetime.utcnow() - timedelta(hours=24)).isoformat()
    conn = _get_conn()
    cur = conn.cursor()
    row = cur.execute("""
        SELECT COUNT(*) FROM candidates
        WHERE status='APPROVED' AND run_timestamp >= ?
    """, (cutoff_iso,)).fetchone()
    conn.close()
    approved_24h = row[0] if row else 0
    if approved_24h == 0:
        return [f"⚠️ *报警 C: 连续 24h 无 APPROVED*\n"
                f"过去 24h 系统空转,无任何下单建议\n"
                f"可能原因: 法网期间机会少 / 数据源缺失 / 校准过严"]
    return []

def _check_odds_api(remaining_threshold=50):
    """E. the-odds-api fallback source health: active probe, 401 or low quota"""
    try:
        from config import ODDS_API_KEY
        import requests
        r = requests.get("https://api.the-odds-api.com/v4/sports/?apiKey="+ODDS_API_KEY, timeout=20)
        if r.status_code == 401:
            return ["\U0001F534 *\u62a5\u8b66 E: the-odds-api Key \u5931\u6548*\n"
                    "\u5151\u5e95\u6e90(Pinnacle/NBA/\u4e16\u754c\u676f)\u5df2\u65ad! status=401\n"
                    "\u7acb\u5373\u6362\u65b0 key (the-odds-api.com \u65b0\u90ae\u7bb1\u514d\u8d39\u9886, 32\u4f4d)"]
        rem = r.headers.get("x-requests-remaining")
        if rem is not None and int(float(rem)) < remaining_threshold:
            return ["\U0001F7E1 *\u62a5\u8b66 E: the-odds-api \u914d\u989d\u544a\u6025*\n"
                    "\u5151\u5e95\u6e90\u5269\u4f59 %s \u6b21 (<%d), \u6708\u521d\u91cd\u7f6e\n"
                    "\u5feb\u8017\u5c3d\u524d\u6362 key \u6216\u5347\u7ea7\u4ed8\u8d39\u7248" % (rem, remaining_threshold)]
    except Exception as e:
        return ["\U0001F534 *\u62a5\u8b66 E: the-odds-api \u63a2\u6d3b\u5931\u8d25*\n\u8fde\u63a5\u5931\u8d25: %s" % type(e).__name__]
    return []

def _check_api_tennis_quota(log_path=LOG_PATH, lookback_lines=200, threshold_days=5):
    """D. 扫 run.log 最近 API-Tennis 剩余天数,< 5 天报警"""
    try:
        with open(log_path, "r") as f:
            lines = f.readlines()[-lookback_lines:]
    except Exception:
        return []
    pattern = re.compile(r"到期剩\s*(\d+)\s*天")
    last_days = None
    for ln in reversed(lines):
        m = pattern.search(ln)
        if m:
            last_days = int(m.group(1))
            break
    if last_days is not None and last_days < threshold_days:
        return [f"🟡 *报警 D: API-Tennis 配额告急*\n"
                f"run.log 显示剩余 {last_days} 天 (阈值 {threshold_days} 天)\n"
                f"立即注册新账号续 Key (白嫖路线 4 月已成功 3 次)"]
    return []

def run_alerts(pm_event_count):
    """主入口,main.py 末尾调用"""
    alerts = []
    try:
        alerts += _check_data_source_dead()
    except Exception as e:
        print(f"  [alert A 异常] {e}")
    try:
        alerts += _check_polymarket_empty(pm_event_count)
    except Exception as e:
        print(f"  [alert B 异常] {e}")
    try:
        alerts += _check_no_approved_24h()
    except Exception as e:
        print(f"  [alert C 异常] {e}")
    try:
        # 2026-09-14 按徐宇凡要求关闭报警D:它倒数的是 config 里猜的到期日,
        # 不是真实额度,会在 key 还能用时误报。真失效由报警A 实时检测
        # ("Please make the payment" / cod=1006),09-05 那次已验证能准确报出。
        # 恢复:去掉下一行的 "pass  # "。
        pass  # alerts += _check_api_tennis_quota()
    except Exception as e:
        print(f"  [alert D 异常] {e}")
    try:
        alerts += _check_odds_api()
    except Exception as e:
        print("  [alert E error]", e)
    try:
        alerts += _check_odds_coverage()
    except Exception as e:
        print("  [alert F 异常]", e)
    # ── 2026-09-05 报警节流 ───────────────────────────────────────────────
    # cron 从每小时改成每5分钟后,同一个报警一小时会发 12 条。
    # 原设计"不抑制重复"在每小时跑批时合理,现在是垃圾信息。
    # 规则:同一类报警(按标题首行区分) THROTTLE_MIN 分钟内只发一次。
    #      状态从"有"变"无"再变"有"不受影响 —— 因为记录的是发送时间,不是状态。
    # 关掉节流:把 THROTTLE_MIN 设为 0。
    THROTTLE_MIN = 60
    _STATE = "/root/polymarket_bot/.alert_last_sent.json"
    if THROTTLE_MIN > 0 and alerts:
        import json as _j, time as _t, os as _os, re as _re
        try:
            _last = _j.load(open(_STATE)) if _os.path.exists(_STATE) else {}
        except Exception:
            _last = {}
        _now = _t.time()
        _keep, _skipped = [], []
        for _a in alerts:
            _key = _re.sub(r"[^\u4e00-\u9fffA-Za-z ]", "", _a.split("\n")[0])[:40]
            if _now - float(_last.get(_key, 0)) >= THROTTLE_MIN * 60:
                _keep.append(_a); _last[_key] = _now
            else:
                _skipped.append(_key)
        if _skipped:
            print("  [alert] 节流跳过 %d 条(%d分钟内已发过): %s"
                  % (len(_skipped), THROTTLE_MIN, ", ".join(_skipped[:3])))
        try:
            _j.dump(_last, open(_STATE, "w"))
        except Exception:
            pass
        alerts = _keep
    # ─────────────────────────────────────────────────────────────────────

    if not alerts:
        return
    msg = "🚨 *系统警报* 🚨\n" + ("\n\n".join(alerts))
    try:
        send(msg)
        print(f"  [alert] 发出 {len(alerts)} 条报警")
    except Exception as e:
        print(f"  [alert 发送失败] {e}")

if __name__ == "__main__":
    # 手动测试入口
    run_alerts(pm_event_count=0)  # 强制触发 B 报警测试
