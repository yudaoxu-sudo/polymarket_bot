# Polymarket Bot v8 - 部署手册

## 🎯 这是什么

每天北京时间 08:30 自动：
1. 抓 Polymarket 今日未开赛的 ATP/WTA/NBA 比赛
2. 从 Pinnacle 拿真实概率（去 vig）
3. 运行 v7.2 策略（Edge ≥10% + Kelly 分档 + 校准）
4. Telegram 推送推荐标的 + 人工审查清单 + 报错

---

## 📦 部署步骤（服务器上操作）

### Step 1: 上传代码

把整个 `polymarket_bot` 文件夹上传到服务器 `/root/polymarket_bot`。

**方法 A：在服务器直接创建文件**（推荐，适合小白）

用网页终端一次创建一个文件：
```bash
mkdir -p /root/polymarket_bot
cd /root/polymarket_bot
nano config.py
# 粘贴 config.py 内容，Ctrl+X → Y → 回车 保存
```

依次创建：config.py / polymarket_fetcher.py / pinnacle_fetcher.py / name_matcher.py / engine.py / telegram_push.py / main.py / test.py / install.sh

**方法 B：用 git（更快）**

我会帮你打包上传到 GitHub，然后在服务器：
```bash
cd /root
git clone https://github.com/你的repo/polymarket_bot.git
cd polymarket_bot
```

### Step 2: 安装

```bash
cd /root/polymarket_bot
bash install.sh
```

### Step 3: 测试

**测试 Telegram：**
```bash
python3 test.py telegram
```
手机应该立即收到消息。

**测试 Polymarket 抓取：**
```bash
python3 test.py polymarket
```
终端会打印抓到的比赛列表。

**测试 Pinnacle：**
```bash
python3 test.py pinnacle
```
会打印赔率样本 + 剩余额度。

**跑完整流程：**
```bash
python3 test.py all
```
手机会收到完整分析报告。

### Step 4: 设置每天自动跑

```bash
crontab -e
```

第一次会问用哪个编辑器，选 1（nano）。然后在文件末尾加两行（早盘+午盘）：

```
# 早盘 08:30
30 8 * * * cd /root/polymarket_bot && /usr/bin/python3 main.py >> run.log 2>&1
# 午盘 12:00（重新扫描一次）
0 12 * * * cd /root/polymarket_bot && /usr/bin/python3 main.py >> run.log 2>&1
```

保存：Ctrl+X → Y → 回车

验证：
```bash
crontab -l
```
看到你刚加的那行就对了。

---

## 🔧 日常使用

### 修改本金

编辑 `config.py`，改 `BANKROLL = 300.00` 这行：

```bash
nano /root/polymarket_bot/config.py
```

### 查看日志

```bash
tail -100 /root/polymarket_bot/run.log
```

### 手动跑一次

```bash
cd /root/polymarket_bot && python3 main.py
```

---

## 🚨 常见问题

### Q: Telegram 没收到消息
1. 检查是否给 bot 发过 `/start` 激活
2. 确认 Chat ID 正确（不要写错数字）
3. `python3 test.py telegram` 看终端报错

### Q: Pinnacle 抓不到比赛
1. 可能今天那个运动 Pinnacle 没开盘
2. 检查 Odds API 额度：`python3 test.py pinnacle`
3. 服务器在国内节点访问会失败（必须境外节点）

### Q: Polymarket 抓到 0 场
1. 可能今日真的没有合格的 ATP/WTA/NBA 比赛
2. 时区设置错误（应为 Asia/Shanghai）
3. `python3 test.py polymarket` 看详情

### Q: 每天 08:30 没自动跑
1. `crontab -l` 确认任务在
2. `tail -50 /root/polymarket_bot/run.log` 看是否有报错
3. 服务器时区是否正确：`date`（应显示 CST）

---

## 📱 每天你要做的事

### 08:30 收到 Telegram 推送后

**【A 已执行分析】** → 直接在 Polymarket 下单

**【B 待人工审查】** → 复制清单到 Claude Pro 账号，发给 AI 让它推演。AI 会用 v7.2 规则给你额外的标的。

**【系统状态】** → 看看 API 额度、报错等

### 如果想多一层保险

把【A 已执行分析】也复制给 Claude Pro 账号，AI 会做二次审查，指出风险。

---

## 📂 文件说明

```
polymarket_bot/
├── config.py              ← 所有配置（API Key、本金、参数）
├── polymarket_fetcher.py  ← 抓 Polymarket 赛程
├── pinnacle_fetcher.py    ← 抓 Pinnacle 赔率
├── name_matcher.py        ← 选手名模糊匹配
├── engine.py              ← v7.2 筛选引擎
├── telegram_push.py       ← Telegram 推送
├── main.py                ← 主程序入口
├── test.py                ← 分步测试
├── install.sh             ← 一键安装
├── README.md              ← 本文档
└── run.log                ← 运行日志（自动生成）
```
