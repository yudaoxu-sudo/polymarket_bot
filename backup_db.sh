#!/bin/bash
# shadow_book.db 备份。两层:
#   L1 本地滚动压缩快照(防误删/损坏/迁移事故)
#   L2 推到 GitHub 的孤儿分支 db-backup(防整机丢失)
#
# 为什么不直接 cp 库文件:库在被 cron 任务持续写入,cp 可能抓到撕裂的中间态。
# 用 sqlite3 .backup(在线备份 API,加锁一致快照)先落一份,再从快照导出。
#
# 为什么用 .dump 而不是 gzip 整库:
#   .dump|gzip = 29.5MB,gzip 整库 = 38.1MB;且 .dump 是纯 SQL 文本,
#   不依赖 SQLite 版本/页格式,几年后照样能恢复。
#
# 为什么推孤儿分支而不是提交进 main:
#   历史上就是因为把 149MB 的库提交进 main,过了 GitHub 单文件 100MB 上限,
#   备份才被静默放弃,还留下 1GB 的 .git 死重量。
#   孤儿分支每次强推重建,远端只保留最新一份,不累积历史。
set -euo pipefail

DB=/root/polymarket_data/shadow_book.db
DIR=/root/polymarket_backups
REPO=/root/polymarket_bot
KEEP_DAILY=7
BRANCH=db-backup
TS=$(date +%Y%m%d_%H%M%S)
DAY=$(date +%Y%m%d)

mkdir -p "$DIR"
SNAP="$DIR/.snap_$$.db"
OUT="$DIR/shadow_book_${DAY}.sql.gz"
trap 'rm -f "$SNAP" "$SNAP-wal" "$SNAP-shm"' EXIT

echo "[1/5] 在线一致快照..."
sqlite3 "$DB" ".backup '$SNAP'"

echo "[2/5] 完整性校验..."
IC=$(sqlite3 "$SNAP" "PRAGMA integrity_check;" | head -1)
if [ "$IC" != "ok" ]; then
  echo "  ❌ 快照完整性校验失败: $IC —— 中止,不生成备份"
  exit 1
fi
echo "  ok"

echo "[3/5] 导出并压缩..."
sqlite3 "$SNAP" .dump | gzip -9 > "$OUT.tmp"
mv "$OUT.tmp" "$OUT"
SZ=$(du -h "$OUT" | cut -f1)

echo "[4/5] 回读验证(真的能恢复吗)..."
# 必须和【快照】比,不能和实时库比 —— 快照是某一刻拍的,而 cron 每小时还在往
# 实时库写数据。2026-08-22 夜里就是因为拿还原库对实时库,差了 50 条被误判为失败,
# 导致备份中止、异地推送没执行。快照才是这份备份真正的源。
VDB="$DIR/.verify_$$.db"
gzip -dc "$OUT" | sqlite3 "$VDB"
SRC_C=$(sqlite3 "$SNAP" "SELECT COUNT(*) FROM candidates;")
DST_C=$(sqlite3 "$VDB"  "SELECT COUNT(*) FROM candidates;")
SRC_O=$(sqlite3 "$SNAP" "SELECT COUNT(*) FROM auto_orders;")
DST_O=$(sqlite3 "$VDB"  "SELECT COUNT(*) FROM auto_orders;")
SRC_F=$(sqlite3 "$SNAP" "SELECT COUNT(*) FROM real_fills;")
DST_F=$(sqlite3 "$VDB"  "SELECT COUNT(*) FROM real_fills;")
LIVE_C=$(sqlite3 "$DB" "SELECT COUNT(*) FROM candidates;")
rm -f "$VDB"
echo "  candidates  快照 $SRC_C / 还原 $DST_C   (实时库此刻 $LIVE_C,持续写入属正常)"
echo "  auto_orders 快照 $SRC_O / 还原 $DST_O"
echo "  real_fills  快照 $SRC_F / 还原 $DST_F"
if [ "$DST_C" -ne "$SRC_C" ] || [ "$DST_O" -ne "$SRC_O" ] || [ "$DST_F" -ne "$SRC_F" ]; then
  echo "  ❌ 回读行数对不上 —— 备份不可信,已保留文件供人工检查"
  exit 1
fi
echo "  ✅ 可恢复,行数一致 ($SZ)"

echo "[5/5] 本地滚动 + 推送远端..."
ls -1t "$DIR"/shadow_book_*.sql.gz 2>/dev/null | tail -n +$((KEEP_DAILY+1)) | xargs -r rm -f
echo "  本地保留 $(ls -1 "$DIR"/shadow_book_*.sql.gz 2>/dev/null | wc -l) 份,共 $(du -sh "$DIR" | cut -f1)"

if [ "${1:-}" = "--local-only" ]; then
  echo "  (--local-only,跳过远端推送)"
  exit 0
fi

# 清理历史残留的 worktree(旧版本失败时会留下)
git -C "$REPO" worktree prune 2>/dev/null || true
for d in $(git -C "$REPO" worktree list --porcelain 2>/dev/null | awk '/^worktree \/tmp\//{print $2}'); do
  git -C "$REPO" worktree remove --force "$d" 2>/dev/null || true
done

WT=$(mktemp -d)
TMPBR="bkpush-$$"
trap 'rm -f "$SNAP" "$SNAP-wal" "$SNAP-shm"; cd "$REPO" 2>/dev/null; git worktree remove --force "$WT" 2>/dev/null; git branch -D "$TMPBR" 2>/dev/null; rm -rf "$WT"' EXIT

cd "$REPO"
git worktree add --detach "$WT" >/dev/null 2>&1
cd "$WT"
# 用一次性临时分支名,避免 "branch already exists" —— 旧版本正是死在这一步,
# 导致第一次之后的所有异地推送静默失败(本地备份却正常,极难察觉)。
git checkout --orphan "$TMPBR" >/dev/null 2>&1
git rm -rf . >/dev/null 2>&1 || true
cp "$OUT" "$WT/shadow_book.sql.gz"
cat > "$WT/README.md" <<EOF
# shadow_book 数据库备份

孤儿分支,**每次强推重建,只保留最新一份**,不累积历史。不要合并进 main。

- 备份时间: $(date -Is)
- 文件: shadow_book.sql.gz ($SZ)
- 行数: candidates $SRC_C / auto_orders $SRC_O / real_fills $SRC_F

## 恢复
\`\`\`bash
git fetch origin $BRANCH
git show origin/$BRANCH:shadow_book.sql.gz > /tmp/b.sql.gz
gzip -dc /tmp/b.sql.gz | sqlite3 /path/to/restored.db
sqlite3 /path/to/restored.db "PRAGMA integrity_check;"
\`\`\`
EOF
git add -A >/dev/null
git -c user.name=backup -c user.email=backup@local commit -q -m "db backup $TS ($SZ)"
echo "  推送到 origin/$BRANCH ..."
if git push -f origin "HEAD:refs/heads/$BRANCH" 2>&1 | tail -2 | sed 's/^/    /'; then
  cd "$REPO"
  git fetch -q origin "$BRANCH" 2>/dev/null
  REMOTE_TS=$(git log -1 --format=%ct "origin/$BRANCH" 2>/dev/null || echo 0)
  NOW=$(date +%s)
  if [ $((NOW - REMOTE_TS)) -lt 600 ]; then
    echo "  ✅ 异地备份已更新(远端提交时间距今 $((NOW - REMOTE_TS)) 秒)"
  else
    echo "  ❌ 推送后远端未更新,异地备份可能失败 —— 请人工检查"
    exit 1
  fi
else
  echo "  ❌ 推送失败"
  exit 1
fi
