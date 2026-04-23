#!/bin/bash
cd /root/polymarket_bot

# 步骤 1：复制最新数据库到项目目录
if [ -f /root/polymarket_data/shadow_book.db ]; then
    cp /root/polymarket_data/shadow_book.db /root/polymarket_bot/shadow_book.db
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] 数据库已复制到项目目录"
fi

# 步骤 2：git 同步
git checkout main 2>/dev/null || git checkout master 2>/dev/null
git add .

if git diff --cached --quiet; then
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] 无改动，跳过 push"
    exit 0
fi

git commit -m "auto backup $(date '+%Y-%m-%d %H:%M')"
git push origin HEAD 2>&1
echo "[$(date '+%Y-%m-%d %H:%M:%S')] 推送完成"
