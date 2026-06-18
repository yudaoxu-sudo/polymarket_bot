# -*- coding: utf-8 -*-
import requests, statistics
from config import ODDS_API_KEY
BASE="https://api.the-odds-api.com/v4/sports"
r=requests.get(BASE+"/?apiKey="+ODDS_API_KEY+"&all=false",timeout=20)
tk=[s["key"] for s in r.json() if s["key"].startswith("tennis")]
print("active tennis:", tk)
allrows=[]; last_rem=None
for key in tk:
    p={"apiKey":ODDS_API_KEY,"bookmakers":"pinnacle,betfair_ex_eu",
       "markets":"h2h","oddsFormat":"decimal"}
    g=requests.get(BASE+"/"+key+"/odds",params=p,timeout=30)
    last_rem=g.headers.get("x-requests-remaining")
    for gm in g.json():
        bks={b["key"]:b for b in gm.get("bookmakers",[])}
        if "pinnacle" not in bks or "betfair_ex_eu" not in bks: continue
        def devig(bk):
            o=bk["markets"][0]["outcomes"]; inv=[1/x["price"] for x in o]; s=sum(inv)
            return [(x["name"],i/s,x["price"]) for x,i in zip(o,inv)]
        pin=devig(bks["pinnacle"]); bf=devig(bks["betfair_ex_eu"])
        pinm={n:(pp,od) for n,pp,od in pin}
        for n,bfp,od in bf:
            if n in pinm:
                pp,pod=pinm[n]
                allrows.append((gm.get("home_team","?")[:10],n[:14],pp,bfp,pp-bfp,pod))
print("quota_remaining:", last_rem, "| legs:", len(allrows))
if not allrows: raise SystemExit("no data")
diffs=[abs(x[4]) for x in allrows]
print("\n=== Pin vs Betfair prob divergence ===")
for lo,hi,lb in [(0,0.01,"<1pct same"),(0.01,0.03,"1-3pct"),(0.03,0.05,"3-5pct"),(0.05,9,">5pct big")]:
    n=sum(1 for d in diffs if lo<=d<hi)
    print("  %-12s: %3d  (%.0f%%)" % (lb,n,100*n/len(allrows)))
print("  mean abs diff: %.4f | max: %.3f" % (statistics.mean(diffs),max(diffs)))
print("\n=== favorite-longshot bias (Pin_p - BF_p, neg=Pin underprices) ===")
for lo,hi,lb in [(1,1.5,"fav<1.5"),(1.5,2.5,"mid1.5-2.5"),(2.5,5,"dog2.5-5"),(5,99,"longshot>5")]:
    sub=[x for x in allrows if lo<=x[5]<hi]
    if sub:
        avg=statistics.mean(x[4] for x in sub)
        flag=" <-- Pin underprices" if avg<-0.005 else ""
        print("  Pin odds %-12s: %3d  avg(Pin_p-BF_p)=%+.4f%s" % (lb,len(sub),avg,flag))
print("\n=== top 8 divergent legs ===")
for x in sorted(allrows,key=lambda v:-abs(v[4]))[:8]:
    print("  %-10s %-14s Pin=%.3f BF=%.3f diff%+.3f (PinOdds%.2f)" % (x[0],x[1],x[2],x[3],x[4],x[5]))
