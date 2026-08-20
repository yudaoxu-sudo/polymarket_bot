#!/bin/bash
# 一条命令换 API-Tennis key。用法:
#   sudo bash /root/polymarket_bot/rotate_api_key.sh <新key>
# 流程(任一步失败即中止,绝不留下半吊子状态):
#   ① 校验格式 ② 单测新 key ③ 备份 config ④ 精准替换 ⑤ 回读 + 走真实取数路径复验
set -euo pipefail
NEW="${1:-}"
CFG=/root/polymarket_bot/config.py
API=https://api.api-tennis.com/tennis/

if [ -z "$NEW" ]; then echo "用法: sudo bash $0 <新key>"; exit 1; fi
if ! [[ "$NEW" =~ ^[a-f0-9]{64}$ ]]; then
  echo "❌ key 格式不对(应为 64 位小写十六进制)。收到 ${#NEW} 位。"; exit 1
fi

D=$(date -u +%Y-%m-%d)
echo "① 单测新 key(不碰 config)..."
R=$(curl -s --max-time 25 "${API}?method=get_fixtures&APIkey=${NEW}&date_start=${D}&date_stop=${D}" || true)
if ! echo "$R" | grep -q '"success":1'; then
  echo "❌ 新 key 不可用,已中止,config 未改动。"
  echo "   返回: $(echo "$R" | head -c 200)"; exit 1
fi
echo "   ✅ 通过,返回 $(echo "$R" | grep -o event_key | wc -l) 场"

TS=$(date +%Y%m%d_%H%M%S)
cp "$CFG" "${CFG}.bak_${TS}"
echo "② 已备份: ${CFG}.bak_${TS}"

echo "③ 精准替换..."
python3 - "$NEW" <<'PY'
import re, sys
new = sys.argv[1]; p = '/root/polymarket_bot/config.py'
s = open(p).read()
pat = re.compile(r'(API_TENNIS_KEY\s*=\s*["\'])([a-f0-9]{64})(["\'])')
m = pat.search(s)
assert m, "config.py 里没找到 API_TENNIS_KEY"
old = m.group(2)
if old == new:
    print("   新旧 key 相同,无需替换"); raise SystemExit(0)
s2 = pat.sub(lambda mm: mm.group(1) + new + mm.group(3), s, count=1)
assert s2.count(new) == 1, "替换次数异常,已中止"
open(p, 'w').write(s2)
print("   ...%s -> ...%s" % (old[-8:], new[-8:]))
PY

echo "④ 回读 + 真实路径复验..."
python3 - <<'PY'
import sys, os
sys.path.insert(0, '/root/polymarket_bot'); os.chdir('/root/polymarket_bot')
import importlib, config, api_tennis_fetcher as F
importlib.reload(config); importlib.reload(F)
assert config.API_TENNIS_KEY == open('/root/polymarket_bot/config.py').read().split('API_TENNIS_KEY')[1].split('"')[1]
rows, meta = F.fetch_odds('TENNIS')
print("   ✅ 取到 %d 场网球赔率,key 尾号 ...%s" % (len(rows), config.API_TENNIS_KEY[-8:]))
PY

echo ""
echo "🎉 换 key 完成。下一跑 main.py(每小时整点)会自动用新 key。"
echo "   回滚: sudo cp ${CFG}.bak_${TS} $CFG"
