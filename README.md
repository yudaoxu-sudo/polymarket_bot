# shadow_book 数据库备份

孤儿分支,**每次强推重建,只保留最新一份**,不累积历史。不要合并进 main。

- 备份时间: 2026-11-14T23:08:59+08:00
- 文件: shadow_book.sql.gz (443M),切成 10 块(shadow_book.sql.gz.part00、part01…),sha256 见 SHA256SUMS
- 行数: candidates 3167781 / auto_orders 947 / real_fills 13265

## 恢复
```bash
git fetch origin db-backup
mkdir -p /tmp/restore && git archive origin/db-backup | tar -x -C /tmp/restore
cd /tmp/restore && cat shadow_book.sql.gz.part* > shadow_book.sql.gz && sha256sum -c SHA256SUMS
gzip -dc shadow_book.sql.gz | sqlite3 /path/to/restored.db
sqlite3 /path/to/restored.db "PRAGMA integrity_check;"
```
