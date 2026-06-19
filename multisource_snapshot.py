# -*- coding: utf-8 -*-
"""多源赔率快照 (只读策略, 只写自己的 multisource_snapshot 表)。
目的: 持续留存 Pinnacle/Betfair/Smarkets 当前赔率, 待赛事结算后回测分歧腿谁更准。
用法: python3 multisource_snapshot.py          # dry-run, 只打印不写库
      python3 multisource_snapshot.py --commit  # 真写库
"""
import sys, sqlite3, datetime, requests
from config import ODDS_API_KEY
DB="/root/polymarket_data/shadow_book.db"
BASE="https://api.the-odds-api.com/v4/sports"
BOOKMAKERS="pinnacle,betfair_ex_eu,smarkets"

def ensure_table(con):
    con.execute("""CREATE TABLE IF NOT EXISTS multisource_snapshot(
        sport_key TEXT, commence_time TEXT, home_team TEXT, away_team TEXT,
        bookmaker TEXT, outcome TEXT, odds REAL, devig_prob REAL, fetched_at TEXT)""")
    con.commit()

def fetch_rows():
    now=datetime.datetime.utcnow().isoformat()+"Z"
    r=requests.get(BASE+"/?apiKey="+ODDS_API_KEY+"&all=false",timeout=20)
    tk=[s["key"] for s in r.json() if s["key"].startswith("tennis")]
    rows=[]; used=None
    for key in tk:
        p={"apiKey":ODDS_API_KEY,"bookmakers":BOOKMAKERS,"markets":"h2h","oddsFormat":"decimal"}
        g=requests.get(BASE+"/"+key+"/odds",params=p,timeout=30)
        used=g.headers.get("x-requests-remaining")
        for gm in g.json():
            ct=gm.get("commence_time",""); h=gm.get("home_team",""); a=gm.get("away_team","")
            for bk in gm.get("bookmakers",[]):
                o=bk["markets"][0]["outcomes"]
                inv=[1/x["price"] for x in o]; s=sum(inv)
                for x,iv in zip(o,inv):
                    rows.append((key,ct,h,a,bk["key"],x["name"],x["price"],round(iv/s,4),now))
    return rows, used, tk

def main():
    commit="--commit" in sys.argv
    rows,used,tk=fetch_rows()
    print("活跃网球:",tk,"| 配额剩余:",used,"| 抓到行数:",len(rows))
    for r in rows[:6]:
        print("  ",r[4],r[5][:16],"odds=%.2f devig=%.3f"%(r[6],r[7]))
    if not commit:
        print("\n[DRY-RUN] 未写库。加 --commit 才真写入 multisource_snapshot 表")
        return
    con=sqlite3.connect(DB); ensure_table(con)
    con.executemany("INSERT INTO multisource_snapshot VALUES (?,?,?,?,?,?,?,?,?)",rows)
    con.commit()
    n=con.execute("SELECT COUNT(*) FROM multisource_snapshot").fetchone()[0]
    con.close()
    print("\n[COMMIT] 已写入 %d 行, 表内累计 %d 行"%(len(rows),n))

if __name__=="__main__":
    main()
