"""
分步测试脚本 - 验证每个模块是否正常工作
用法：
  python3 test.py telegram    # 测 Telegram
  python3 test.py polymarket  # 测 Polymarket
  python3 test.py pinnacle    # 测 Pinnacle
  python3 test.py all         # 跑完整流程
"""
import sys
import traceback


def test_telegram():
    from telegram_push import send
    print("发送测试消息到 Telegram...")
    send("✅ *Telegram 测试成功*\n\n如果你看到这条消息，说明 Bot 配置正确。")
    print("完成，查看手机 Telegram")


def test_polymarket():
    from polymarket_fetcher import fetch_polymarket_events
    print("抓 Polymarket 赛程...")
    events = fetch_polymarket_events()
    print(f"\n共抓到 {len(events)} 场未开赛比赛:\n")
    tennis = [e for e in events if e["sport"] == "TENNIS"]
    nba = [e for e in events if e["sport"] == "NBA"]
    print(f"  网球: {len(tennis)} 场")
    print(f"  NBA: {len(nba)} 场")
    print("\n前 5 场示例：")
    for e in events[:5]:
        print(f"  [{e['sport']}] {e['title']}")
        for m in e["markets"]:
            print(f"    - {m['asset']}: {int(m['price']*100)}¢")


def test_pinnacle():
    from pinnacle_fetcher import fetch_pinnacle_odds
    print("抓 Pinnacle 赔率...")
    for sport in ["TENNIS", "NBA"]:
        print(f"\n=== {sport} ===")
        games, quota = fetch_pinnacle_odds(sport)
        print(f"共 {len(games)} 场")
        for g in games[:3]:
            print(f"  {g['home']} vs {g['away']}")
            for name, p in g["outcomes"].items():
                print(f"    {name}: {p:.3f}")
        if quota:
            print(f"\nOdds API 额度: 已用 {quota['used']} / 剩 {quota['remaining']}")
            break  # 只报一次额度




def test_debug_polymarket():
    """调试模式：抓取 Polymarket 原始数据并保存，用于诊断字段差异"""
    import requests, json
    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone.utc)
    end = now + timedelta(hours=16)
    params = {
        "closed": "false",
        "active": "true",
        "limit": 50,
        "start_date_min": now.isoformat(),
        "start_date_max": end.isoformat(),
    }
    r = requests.get("https://gamma-api.polymarket.com/events", params=params, timeout=30)
    data = r.json()
    print(f"Status: {r.status_code}")
    print(f"返回 {len(data) if isinstance(data, list) else '?'} 条")
    # 保存前 5 条原始 JSON
    with open('debug_raw.json', 'w') as f:
        json.dump(data[:5] if isinstance(data, list) else data, f, indent=2, ensure_ascii=False, default=str)
    print(f"已保存前 5 条到 debug_raw.json")
    # 打印第一条的结构
    if isinstance(data, list) and data:
        ev = data[0]
        print(f"\n第一条 event 字段：")
        for k, v in ev.items():
            vs = str(v)[:80]
            print(f"  {k}: {vs}")


def test_all():
    """跑完整流程（会发 Telegram）"""
    from main import main
    main()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    action = sys.argv[1]
    try:
        if action == "telegram":
            test_telegram()
        elif action == "polymarket":
            test_polymarket()
        elif action == "pinnacle":
            test_pinnacle()
        elif action == "all":
            test_all()
        elif action == "debug":
            test_debug_polymarket()
        else:
            print(f"未知命令: {action}")
            print(__doc__)
    except Exception as e:
        print(f"\n❌ 测试失败: {e}")
        traceback.print_exc()
        sys.exit(1)
