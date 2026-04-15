"""Telegram 推送（B 款详细）"""
import requests
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

TELEGRAM_API = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}"
MAX_MSG_LEN = 4000  # Telegram 单条上限约 4096


def send(text, parse_mode="Markdown"):
    """主推送，自动分片"""
    for chunk in _split_text(text, MAX_MSG_LEN):
        _send_once(chunk, parse_mode)


def _send_once(text, parse_mode):
    url = f"{TELEGRAM_API}/sendMessage"
    r = requests.post(url, json={
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }, timeout=20)
    if not r.ok:
        # Markdown 解析失败时回退到纯文本
        try:
            requests.post(url, json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": text,
                "disable_web_page_preview": True,
            }, timeout=20)
        except Exception:
            pass


def _split_text(text, size):
    if len(text) <= size:
        return [text]
    chunks = []
    cur = ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > size:
            chunks.append(cur)
            cur = line
        else:
            cur = cur + "\n" + line if cur else line
    if cur:
        chunks.append(cur)
    return chunks


def send_error(err_msg):
    """错误推送（脚本级别异常）"""
    text = f"🚨 *脚本异常*\n\n```\n{err_msg[:3000]}\n```"
    send(text)


def _health_icon(status):
    return {
        "OK": "🟢",
        "WARN": "🟡",
        "FAIL": "🔴",
        "EXPIRED": "🔴",
        "未开始": "⚪",
    }.get(status, "⚪")


def _format_health_block(health):
    """格式化数据源健康状态区块"""
    if not health:
        return ""
    
    lines = ["📡 *数据源状态*"]
    
    # Polymarket
    p = health.get("polymarket", {})
    lines.append(f"{_health_icon(p.get('status'))} Polymarket: {p.get('detail', '?')}")
    
    # API-Tennis
    a = health.get("api_tennis", {})
    lines.append(f"{_health_icon(a.get('status'))} API-Tennis: {a.get('detail', '?')}")
    
    # Odds API
    o = health.get("odds_api", {})
    lines.append(f"{_health_icon(o.get('status'))} Odds API(NBA+兜底): {o.get('detail', '?')}")
    
    # 所有数据源全挂的警告
    all_fail = all(
        health.get(k, {}).get("status") in ("FAIL", "EXPIRED") 
        for k in ["api_tennis", "odds_api"]
    )
    if all_fail:
        lines.append("")
        lines.append("🚨🚨🚨 *警告：所有赔率 API 均失效！* 🚨🚨🚨")
        lines.append("今日无法进行 Edge 分析，请人工处理")
    
    # API-Tennis 到期特别提醒
    days_left = a.get("days_left")
    if isinstance(days_left, int):
        if days_left < 0:
            lines.append("")
            lines.append(f"🔴 *API-Tennis 已过期 {-days_left} 天* - 请尽快续费 contact@api-tennis.com")
        elif days_left <= 3:
            lines.append("")
            lines.append(f"⚠️ *API-Tennis 仅剩 {days_left} 天到期* - 请准备续费")
        elif days_left <= 7:
            lines.append(f"ℹ️ API-Tennis 还剩 {days_left} 天到期")
    
    return "\n".join(lines)


def format_report(result, bankroll, quota_info=None, health=None):
    """格式化执行报告（B 款详细 + 数据源状态）"""
    from datetime import datetime
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    out = [
        f"🎯 *Polymarket 每日分析* | {now}",
        f"本金 ${bankroll:.2f} | 数据源：API-Tennis + Pinnacle（去vig）",
        "",
    ]

    # 数据源健康状态（新增）
    if health:
        out.append(_format_health_block(health))
        out.append("")

    # 保留老版兼容：旧 Odds API 额度（如果 health 里有就不重复）
    if quota_info and not health:
        out.append(f"📊 Odds API 剩余额度：{quota_info.get('remaining', '?')}")
        out.append("")

    # 已执行标的
    approved = result["approved"]
    if approved:
        out.append(f"✅ *执行标的（{len(approved)} 个）*")
        out.append("")
        for i, t in enumerate(approved, 1):
            cents = int(t["price"] * 100)
            action = "错杀吸筹" if cents < 50 else "市价扫单"
            tier_zh = {"deep": "深水区", "mid": "核心区", "stable": "稳健区"}.get(t.get("tier", ""), "")
            src = t.get("p_source", "?")

            out.append(f"*#{i} {t['asset']}* ({t['sport']} · {tier_zh} · {cents}¢)")
            out.append(f"比赛：{t.get('event_title', '?')}")
            out.append(f"开赛：{_fmt_time(t.get('start_time'))}")
            out.append(f"• 数据来源：{src}")
            out.append(f"• 原始 p：{t['p_raw']:.3f}")
            out.append(f"• 校准后 p：{t['p_calibrated']:.3f}")
            out.append(f"• Edge：{t['edge']:.1%}")
            out.append(f"• 净 EV：{t['ev']:+.3f}")
            out.append(f"• 盈亏比：1 : {t['b']:.2f}")
            out.append(f"💰 *下注 ${t['bet_amount']:.2f} ({t['fraction']:.2%}) @ {cents}¢ {action}*")
            out.append("")

        out.append(f"🔪 总调动 ${result['total_bet']:.2f} / 敞口 {result['total_exposure']:.1%}")
        out.append("")
    else:
        out.append("📉 *本轮无标的通过三关*")
        out.append("")

    # 赔率缺失待审查（原"Pinnacle 未覆盖"）
    pending = result.get("pending_manual", [])
    if pending:
        out.append(f"🔍 *赔率缺失待审查（{len(pending)} 场）*")
        out.append("复制以下内容到 Claude Pro 账号让 AI 推演：")
        out.append("")
        out.append("```")
        for p in pending[:30]:
            cents = int(p["price"] * 100)
            out.append(f"{p['sport']} | {p['asset']} @ {cents}¢ | {p.get('event_title', '')}")
        if len(pending) > 30:
            out.append(f"...（还有 {len(pending) - 30} 场）")
        out.append("```")
        out.append("")

    # 被拦截
    rejected = result.get("rejected", [])
    if rejected:
        out.append(f"🚧 *被拦截（{len(rejected)} 个，按 Edge 排序）*")
        out.append("```")
        for r in sorted(rejected, key=lambda x: x.get("edge", -1), reverse=True)[:15]:
            cents = int(r["price"] * 100)
            src = r.get("p_source", "?")
            out.append(f"{r['asset'][:18]:<18} {cents:>2}¢ Edge={r['edge']:+.0%} [{r.get('gate','')}] {src}")
        out.append("```")

    return "\n".join(out)


def _fmt_time(dt):
    if not dt:
        return "?"
    try:
        return dt.strftime("%m-%d %H:%M UTC")
    except Exception:
        return str(dt)
