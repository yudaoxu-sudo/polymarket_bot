#!/bin/bash
cd /root/polymarket_bot

# 步骤 1：复制最新数据库到项目目录
# 2026-08-20 移除:这里曾每天把 149MB 的库复制进项目目录,
# 但 .gitignore 第 4 行就是 shadow_book.db,git 从来没收过它 ——
# 备份其实早就停了(库长过 GitHub 单文件 100MB 上限那天起),
# 只剩下每天白占 149MB 磁盘。真备份改由 backup_db.sh 承担
# (.dump|gzip 29MB -> 本地滚动 + 推 origin/db-backup 孤儿分支)。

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
