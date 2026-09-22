#!/bin/bash
# cron 每 5 分钟调一次 main.py。上一轮没跑完,这一轮直接跳过 —— 绝不让两轮同时跑。
# 2026-09-22 21:10 起 API-Tennis 变慢(赛程接口 58 秒才返回),一轮拖到 6-7 分钟,
# 出现两轮 main.py 并行,有重复下单风险。锁由内核持有,进程退出(包括崩溃)自动释放。
cd /root/polymarket_bot
exec 9>/tmp/polymarket_main.lock
if ! flock -n 9; then
  echo "[$(date '+%F %T')] 上一轮还没跑完,本轮跳过" >> run.log
  exit 0
fi
# 双保险:不经过本脚本启动的 main.py(手动跑的、换锁前老 cron 起的)也算在跑
if pgrep -f "^/usr/bin/python3 main.py" >/dev/null; then
  echo "[$(date '+%F %T')] 已有 main.py 在跑,本轮跳过" >> run.log
  exit 0
fi
/usr/bin/python3 main.py >> run.log 2>&1
