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




# ===== 重复推送检测（v8.6 新增）=====
def _check_prior_push(asset, event_title):
    """
    查询这个标的过去 72 小时内是否被 APPROVED 推送过。
    返回 (has_prior, prior_info_dict) 或 (False, None)
    """
    import sqlite3
    from datetime import datetime, timezone, timedelta
    try:
        conn = sqlite3.connect("/root/polymarket_data/shadow_book.db", timeout=5.0)
        cur = conn.cursor()
        # 时间窗口：过去 72 小时内，但排除最近 5 分钟（避开本次推送自己）
        # 注：run_timestamp 在数据库里是服务器本地时间（北京时间）的 naive 字符串
        from datetime import datetime as _dt
        now_local = _dt.now()
        cutoff_old = (now_local - timedelta(hours=72)).isoformat(timespec="seconds")
        cutoff_recent = (now_local - timedelta(minutes=5)).isoformat(timespec="seconds")
        row = cur.execute("""
            SELECT run_timestamp, price, edge
            FROM candidates
            WHERE asset = ? AND event_title = ?
              AND status = 'APPROVED'
              AND run_timestamp >= ?
              AND run_timestamp <= ?
            ORDER BY run_timestamp DESC LIMIT 1
        """, (asset, event_title, cutoff_old, cutoff_recent)).fetchone()
        conn.close()
        if row:
            return True, {"run_ts": row[0], "price": row[1], "edge": row[2]}
    except Exception:
        pass
    return False, None


def _fmt_prior_time(run_ts_str):
    """
    智能时间格式（北京时间显示）：
    - <60 分钟：'X 分钟前'
    - 60 分钟 ~ 4 小时：'X 小时前'
    - 当日（北京时间）：'今日 HH:MM'
    - 其他：'MM-DD HH:MM'
    
    注：run_timestamp 在数据库里是无时区 naive 字符串（datetime.now().isoformat()），
    实际代表的是服务器本地时间（Asia/Shanghai = 北京时间）。
    """
    from datetime import datetime, timezone, timedelta
    try:
        # 数据库里存的 run_timestamp 就是北京时间的 naive 字符串
        run_cn_naive = datetime.fromisoformat(run_ts_str)
        CN_TZ = timezone(timedelta(hours=8))
        # 绑定上北京时区
        run_cn = run_cn_naive.replace(tzinfo=CN_TZ)
        now_cn = datetime.now(CN_TZ)
        delta = now_cn - run_cn
        total_min = delta.total_seconds() / 60
        if 0 < total_min < 60:
            return f"{int(total_min)}分钟前"
        if 60 <= total_min < 240:
            return f"{int(total_min/60)}小时前"
        if run_cn.date() == now_cn.date():
            return f"今日 {run_cn.strftime('%H:%M')}"
        return run_cn.strftime("%m-%d %H:%M")
    except Exception:
        return run_ts_str[:16]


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

            _ico = {"TENNIS":"🎾","NBA":"🏀","SOCCER":"⚽"}.get(t.get('sport',''),"")
            out.append(f"*#{i} {_ico} {t['asset']}* ({t['sport']} · {tier_zh} · {cents}¢)")
            # 检测是否重复推送
            has_prior, prior = _check_prior_push(t['asset'], t.get('event_title', ''))
            if has_prior and prior:
                prior_cents = int(prior['price'] * 100)
                prior_edge_str = f"{prior['edge']:.1%}" if prior['edge'] is not None else "?"
                out.append(f"🔁 _上次推送：{_fmt_prior_time(prior['run_ts'])} @ {prior_cents}¢ (Edge {prior_edge_str})_")
            out.append(f"比赛：{t.get('event_title', '?')}")
            out.append(f"开赛：{_fmt_time(t.get('start_time'))}")
            # v8.9: Polymarket 直达链接
            slug = t.get("slug", "")
            if slug:
                out.append(f"🔗 [Polymarket 直达](https://polymarket.com/event/{slug})")
            out.append(f"• 数据来源：{src}")
            out.append(f"• 原始 p：{t['p_raw']:.3f}")
            out.append(f"• 校准后 p：{t['p_calibrated']:.3f}")
            out.append(f"• Edge：{t['edge']:.1%}")
            out.append(f"• 净 EV：{t['ev']:+.3f}")
            out.append(f"• 盈亏比：1 : {t['b']:.2f}")
            # 流动性信息（v8.8 新增）
            ba = t.get("best_ask"); bb = t.get("best_bid"); sp = t.get("spread"); lq = t.get("liquidity")
            if ba is not None and bb is not None:
                ba_c = int(ba * 100); bb_c = int(bb * 100)
                sp_c = int(sp * 100) if sp is not None else (ba_c - bb_c)
                lq_str = f"${int(lq):,}" if lq is not None else "?"
                # 流动性级别
                if sp_c <= 5:
                    flag = "🟢"  # 主流深市，挂进容易
                elif sp_c <= 10:
                    flag = "🟡"  # 中等流动性，挂限价单可能等砸盘
                elif sp_c <= 20:
                    flag = "🟠"  # 边缘市场，挂单需耐心
                else:
                    flag = "🔴"  # 极薄流动性，挂单大概率不成交
                out.append(f"• 流动性：{flag} bestBid={bb_c}¢ / bestAsk={ba_c}¢ / spread={sp_c}¢ / 池={lq_str}")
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

    # ============ v9 实验组对比 ============
    exp_approved = result.get("exp_approved", [])
    if approved or exp_approved:
        # 计算重叠和分歧
        prod_titles = {(a.get("event_title"), a.get("asset")) for a in approved}
        exp_titles = {(a.get("event_title"), a.get("asset")) for a in exp_approved}
        only_prod = prod_titles - exp_titles
        only_exp = exp_titles - prod_titles
        both = prod_titles & exp_titles
        
        out.append("")
        out.append("🧪 *实验组对比 (exp_v1)*")
        out.append(f"两线都过: {len(both)} 单 | 只 prod 通过: {len(only_prod)} 单 | 只 exp 通过: {len(only_exp)} 单")
        out.append(f"exp 总调动: ${result.get('exp_total_bet', 0):.2f} / 敞口 {result.get('exp_total_exposure', 0):.1%}")
        
        # 列出 exp 独有的标的(prod 拦了但 exp 通过)
        only_exp_items = [a for a in exp_approved if (a.get("event_title"), a.get("asset")) in only_exp]
        if only_exp_items:
            out.append("")
            out.append("✨ exp 新发现 (prod 拦截):")
            for t in only_exp_items[:5]:
                cents = int(t["price"] * 100)
                exp_amount = t.get("exp_bet_amount", 0)
                exp_edge = t.get("exp_edge", 0)
                exp_ev = t.get("exp_ev", 0)
                out.append(f"  • {t['asset']} ({t.get('tier', '?')} · {cents}¢) "
                           f"exp_edge={exp_edge:.1%} exp_ev={exp_ev:+.3f} "
                           f"模拟下注 ${exp_amount:.2f}")
        
        # 列出 prod 独有的标的(prod 过了但 exp 拦截)
        only_prod_items = [a for a in approved if (a.get("event_title"), a.get("asset")) in only_prod]
        if only_prod_items:
            out.append("")
            out.append("⚠️ exp 拦截 (prod 通过):")
            for t in only_prod_items[:5]:
                cents = int(t["price"] * 100)
                exp_gate = t.get("exp_gate", "?")
                exp_ev = t.get("exp_ev", 0)
                out.append(f"  • {t['asset']} ({t.get('tier', '?')} · {cents}¢) "
                           f"exp 在 {exp_gate} 被拦 (exp_ev={exp_ev:+.3f})")

    return "\n".join(out)


def _fmt_time(dt):
    if not dt:
        return "?"
    try:
        return dt.strftime("%m-%d %H:%M UTC")
    except Exception:
        return str(dt)
