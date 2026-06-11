"""
配置文件 - 所有 API Key 和参数集中在这里
部署时只需要修改此文件，其他文件不用动
"""

# ============ API Keys ============
# Pinnacle via The Odds API（兜底备用，主力已切换到 API-Tennis）
ODDS_API_KEY = "c000cc3e5017cc3dd685888ae8e932da"

# API-Tennis（主力赔率源，覆盖 ATP/WTA/Challenger/ITF）
# 🚨 试用期到期日见下方 API_TENNIS_EXPIRES,到期前 Telegram 推送会倒计时提醒
API_TENNIS_KEY = "bc56dffa5b6d52d0e7866048c54be40af9a440f10e40c096f25f285f4145c790"
API_TENNIS_EXPIRES = "2026-07-05"

# Telegram
TELEGRAM_BOT_TOKEN = "8644145247:AAHQyGi7QHcSEtWyvkaXpkEd-4Ta3-tpFLs"
TELEGRAM_CHAT_ID = "6504220208"

# ============ 资金管理 ============
BANKROLL = 300.00

# ============ v7.2 策略参数 ============
FEE = 0.00
MIN_EDGE = 0.03
MAX_EXPOSURE = 0.30

CALIBRATION = {
    "NBA": -0.02,
    "TENNIS": -0.02,
    "SOCCER": -0.02,
}
# ============ 实验组 (exp_v1) - 2026-05-18 上线 ============
# 基于全期 154 单回测,网格搜索得出每个 (sport, tier) 的"历史最赚钱"校准值
# 这套校准只在影子账本里跑,不影响真实下单
# 每天/每周报告会自动对比 prod vs exp_v1 的真实盈亏
EXPERIMENT_VERSION = "exp_v1"
EXPERIMENT_CALIBRATION = {
    ("NBA", "deep"):     -0.02,   # 样本仅 2,维持
    ("NBA", "mid"):      -0.10,   # 回测多赚 $25 (13 单)
    ("NBA", "stable"):   -0.02,   # 样本仅 2,维持
    ("TENNIS", "deep"):  -0.20,   # 激进,回测多赚 $98 (38 单)
    ("TENNIS", "mid"):   -0.05,   # 微调
    ("TENNIS", "stable"):-0.03,   # 微调
}

# ============ 实验组 (exp_v2) - 2026-05-30 上线 ============
# 仅调整 TENNIS 的 G3 min_ev 门槛 (deep 收紧/mid 放宽), 校准沿用 prod 全局值, NBA 不动
# 单一变量实验: 只测门槛, 不测校准. 影子线, 不影响真实下单.
# 回测来源: pre_v9 历史; 新 regime 待 30 单验证后再决定是否升级 prod
EXPV2_VERSION = "exp_v2"
EXPV2_TENNIS_MIN_EV = {"deep": 0.10, "mid": 0.04, "stable": 0.025}

TIER_PARAMS = {
    "NBA": {
        "deep":   {"lo": 0.15, "hi": 0.40, "min_ev": 0.08, "k": 0.14, "cap": 0.04},
        "mid":    {"lo": 0.40, "hi": 0.62, "min_ev": 0.06, "k": 0.22, "cap": 0.09},
        "stable": {"lo": 0.62, "hi": 0.82, "min_ev": 0.025, "k": 0.30, "cap": 0.10},
    },
    "TENNIS": {
        "deep":   {"lo": 0.15, "hi": 0.40, "min_ev": 0.08, "k": 0.14, "cap": 0.04},
        "mid":    {"lo": 0.40, "hi": 0.62, "min_ev": 0.06, "k": 0.22, "cap": 0.09},
        "stable": {"lo": 0.62, "hi": 0.82, "min_ev": 0.025, "k": 0.30, "cap": 0.10},
    },
    "SOCCER": {
        "deep":   {"lo": 0.15, "hi": 0.40, "min_ev": 0.08, "k": 0.14, "cap": 0.04},
        "mid":    {"lo": 0.40, "hi": 0.62, "min_ev": 0.06, "k": 0.22, "cap": 0.09},
        "stable": {"lo": 0.62, "hi": 0.82, "min_ev": 0.025, "k": 0.30, "cap": 0.10},
    },
}

# ============ 抓取范围 ============
MIN_MINUTES_BEFORE_START = 30

SPORTS_WHITELIST = ["tennis", "basketball_nba"]

# ============ 选手名匹配 ============
NAME_MATCH_THRESHOLD = 75

# ============ Bookmaker 优先级（API-Tennis 内部）============
# 取每场"第一家有数据"的作为真实概率来源
BOOKMAKER_PRIORITY = [
    "Pncl",         # Pinnacle - 锐盘首选
    "bet365",
    "Betano",
    "WilliamHill",
    "Marathon",
    "Unibet",
    "BetVictor",
    "1xBet",
    "Sbo",
]

# Polymarket 市场质量过滤：交易量 = 0 的纯空气市场砍掉
MIN_POLYMARKET_VOLUME = 0.0
