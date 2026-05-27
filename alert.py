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
        alerts += _check_api_tennis_quota()
    except Exception as e:
        print(f"  [alert D 异常] {e}")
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
