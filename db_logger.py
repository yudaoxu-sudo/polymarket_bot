"""
影子账本数据库模块 v1
- 记录每次 main.py 跑出的所有候选标的（approved + rejected + pending_manual）
- 为未来的自动赛果回填、ROI 分析、参数校准提供数据基础
- 数据库文件：/root/polymarket_data/shadow_book.db
"""
import sqlite3
import json
from datetime import datetime
from pathlib import Path

DB_PATH = "/root/polymarket_data/shadow_book.db"


def _get_conn():
    """获取数据库连接，自动建目录"""
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")  # 提升并发安全性
    return conn


def init_db():
    """
    初始化数据库，建表。多次调用安全（IF NOT EXISTS）。
    表 candidates: 每个候选标的一条记录
    表 settlements: 赛果结算记录（预留，动作 3 才会用到）
    """
    conn = _get_conn()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS candidates (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            run_timestamp   TEXT    NOT NULL,
            sport           TEXT    NOT NULL,
            event_title     TEXT    NOT NULL,
            asset           TEXT    NOT NULL,
            start_time      TEXT,
            token_id        TEXT,
            price           REAL    NOT NULL,
            p_source        TEXT,
            p_raw           REAL,
            p_calibrated    REAL,
            edge            REAL,
            ev              REAL,
            tier            TEXT,
            fraction        REAL,
            alpha           REAL,
            bet_amount      REAL,
            status          TEXT    NOT NULL,
            gate            TEXT,
            reason          TEXT,
            outcome         TEXT    DEFAULT 'PENDING',
            settle_time     TEXT,
            note            TEXT,
            created_at      TEXT    DEFAULT CURRENT_TIMESTAMP,
            best_bid        REAL,
            best_ask        REAL,
            spread          REAL,
            liquidity       REAL,
            slug            TEXT,
            exp_p_calibrated REAL,
            exp_edge         REAL,
            exp_ev           REAL,
            exp_status       TEXT,
            exp_gate         TEXT,
            exp_bet_amount   REAL,
            exp_fraction     REAL,
            exp2_status      TEXT,
            exp2_gate        TEXT,
            exp2_ev          REAL,
            exp2_fraction    REAL,
            exp2_bet_amount  REAL
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_run_ts ON candidates(run_timestamp)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_outcome ON candidates(outcome)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_status ON candidates(status)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_start_time ON candidates(start_time)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_token_id ON candidates(token_id)")
    conn.commit()
    conn.close()


def log_run(result, run_timestamp=None):
    """
    写入一次 main.py 运行产生的所有候选标的。
    入参 result = analyze() 返回值：
      {"approved": [...], "rejected": [...], "pending_manual": [...], ...}
    
    返回：写入条数
    写入异常不抛出，打印警告后返回 0（保证不影响主流程 Telegram 推送）
    """
    if run_timestamp is None:
        run_timestamp = datetime.now().isoformat(timespec="seconds")
    
    rows = []
    
    # APPROVED 标的
    for s in result.get("approved", []):
        rows.append(_build_row(s, run_timestamp, "APPROVED"))
    
    # REJECTED 标的
    for s in result.get("rejected", []):
        rows.append(_build_row(s, run_timestamp, "REJECTED"))
    
    # PENDING_MANUAL 标的（赔率源没覆盖，格式略简）
    for c in result.get("pending_manual", []):
        rows.append(_build_row(c, run_timestamp, "PENDING_MANUAL"))
    
    if not rows:
        return 0
    
    try:
        conn = _get_conn()
        _ensure_match_columns(conn)
        cur = conn.cursor()
        cur.executemany("""
            INSERT INTO candidates (
                run_timestamp, sport, event_title, asset, start_time, token_id,
                price, p_source, p_raw, p_calibrated, edge, ev, tier,
                fraction, alpha, bet_amount, status, gate, reason,
                best_bid, best_ask, spread, liquidity, slug,
                exp_p_calibrated, exp_edge, exp_ev, exp_status, exp_gate,
                exp_bet_amount, exp_fraction,
                exp2_status, exp2_gate, exp2_ev, exp2_fraction, exp2_bet_amount,
                matched_names, matched_tournament, matched_commence, matched_sim
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, rows)
        conn.commit()
        conn.close()
        return len(rows)
    except Exception as e:
        print(f"[db_logger] 写入失败（不影响主流程）: {e}")
        return 0


# 2026-09-29 新增:把"这条赔率到底配到了哪一场"记下来。
# 起因:09-27 有一单赔率明显安在了对手头上(模型说 78.7%,市场说 33%),
# 事后查不出原因 —— 因为库里只存了概率和源,没存配到的是哪场比赛。
MATCH_COLUMNS = [
    ("matched_names", "TEXT"),        # 配到的那场比赛的两个选手名
    ("matched_tournament", "TEXT"),   # 配到的赛事
    ("matched_commence", "TEXT"),     # 配到的那场比赛开赛时间
    ("matched_sim", "REAL"),          # 名字相似度
]


def _ensure_match_columns(conn):
    """老库自动补列,失败不影响主流程"""
    for col, typ in MATCH_COLUMNS:
        try:
            conn.execute("ALTER TABLE candidates ADD COLUMN %s %s" % (col, typ))
        except Exception:
            pass   # 已存在


def _build_row(s, run_timestamp, status):
    """把一个候选 dict 压成 INSERT 用的 tuple"""
    start_time_str = None
    if s.get("start_time"):
        try:
            start_time_str = s["start_time"].isoformat()
        except Exception:
            start_time_str = str(s["start_time"])
    
    return (
        run_timestamp,
        s.get("sport", ""),
        s.get("event_title", ""),
        s.get("asset", ""),
        start_time_str,
        s.get("token_id", ""),
        float(s.get("price", 0) or 0),
        s.get("p_source", ""),
        float(s["p_raw"]) if s.get("p_raw") is not None else None,
        float(s["p_calibrated"]) if s.get("p_calibrated") is not None else None,
        float(s["edge"]) if s.get("edge") is not None else None,
        float(s["ev"]) if s.get("ev") is not None else None,
        s.get("tier"),
        float(s["fraction"]) if s.get("fraction") is not None else None,
        float(s["alpha"]) if s.get("alpha") is not None else None,
        float(s["bet_amount"]) if s.get("bet_amount") is not None else None,
        status,
        s.get("gate"),
        s.get("reason"),
        float(s["best_bid"]) if s.get("best_bid") is not None else None,
        float(s["best_ask"]) if s.get("best_ask") is not None else None,
        float(s["spread"]) if s.get("spread") is not None else None,
        float(s["liquidity"]) if s.get("liquidity") is not None else None,
        s.get("slug", ""),
        # v9 实验组字段
        float(s["exp_p_calibrated"]) if s.get("exp_p_calibrated") is not None else None,
        float(s["exp_edge"]) if s.get("exp_edge") is not None else None,
        float(s["exp_ev"]) if s.get("exp_ev") is not None else None,
        s.get("exp_status"),
        s.get("exp_gate"),
        float(s["exp_bet_amount"]) if s.get("exp_bet_amount") is not None else None,
        float(s["exp_fraction"]) if s.get("exp_fraction") is not None else None,
        # exp_v2 实验组字段
        s.get("exp2_status"),
        s.get("exp2_gate"),
        float(s["exp2_ev"]) if s.get("exp2_ev") is not None else None,
        float(s["exp2_fraction"]) if s.get("exp2_fraction") is not None else None,
        float(s["exp2_bet_amount"]) if s.get("exp2_bet_amount") is not None else None,
        # 匹配溯源(2026-09-29)
        s.get("matched_names"),
        s.get("matched_tournament"),
        s.get("matched_commence"),
        float(s["matched_sim"]) if s.get("matched_sim") is not None else None,
    )


def quick_stats():
    """快速统计：总条数、各 status 数量、已结算数量"""
    conn = _get_conn()
    cur = conn.cursor()
    total = cur.execute("SELECT COUNT(*) FROM candidates").fetchone()[0]
    by_status = dict(cur.execute(
        "SELECT status, COUNT(*) FROM candidates GROUP BY status"
    ).fetchall())
    settled = cur.execute(
        "SELECT COUNT(*) FROM candidates WHERE outcome != 'PENDING'"
    ).fetchone()[0]
    conn.close()
    return {"total": total, "by_status": by_status, "settled": settled}


if __name__ == "__main__":
    # 直接跑这个文件 = 初始化数据库 + 打印状态
    print(f"[db_logger] 初始化数据库: {DB_PATH}")
    init_db()
    stats = quick_stats()
    print(f"[db_logger] 当前状态: {stats}")
