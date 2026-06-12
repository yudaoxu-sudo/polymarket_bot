#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""世界杯找错价 (dry-run, 不下单)。Pinnacle去vig vs Polymarket, 双队精确匹配+line严格相等。
sport=SOCCER 套用网球三关。供 main.py 每小时调 run_and_push() 发Telegram。"""
import urllib.request, json, sys, datetime
sys.path.insert(0,"/root/polymarket_bot")
from config import ODDS_API_KEY, BANKROLL
import engine

UA={"User-Agent":"Mozilla/5.0"}
def get(url): return json.load(urllib.request.urlopen(urllib.request.Request(url,headers=UA),timeout=25))

ALIAS={"south korea":"korea republic","czech republic":"czechia","usa":"united states",
    "turkey":"turkiye","turkiye":"turkiye","cape verde":"cabo verde",
    "bosnia and herzegovina":"bosnia-herzegovina","cote divoire":"cote divoire","ivory coast":"cote divoire"}
def norm(name):
    if not name: return ""
    n=name.strip().lower().replace(".","").replace("&","and")
    for a,b in [("u","u"),("o","o"),("c","c"),("e","e"),("i","i"),("a","a")]:
        pass
    for a,b in [("\u00fc","u"),("\u00f6","o"),("\u00e7","c"),("\u00e9","e"),("\u00e8","e"),("\u00ed","i"),("\u00e1","a")]:
        n=n.replace(a,b)
    return ALIAS.get(n,n)
def parse_title(t):
    t=t.replace(" vs. "," | ").replace(" vs "," | ")
    p=t.split(" | ")
    return (norm(p[0]),norm(p[1])) if len(p)==2 else (None,None)
def devig(oa,ob):
    if oa<=1 or ob<=1: return None,None
    ia,ib=1.0/oa,1.0/ob; t=ia+ib
    return ia/t,ib/t

def fetch_pinnacle():
    url="https://api.the-odds-api.com/v4/sports/soccer_fifa_world_cup/odds/?apiKey=%s&regions=eu&markets=totals&oddsFormat=decimal" % ODDS_API_KEY
    out={}
    for g in get(url):
        h,a=norm(g.get("home_team")),norm(g.get("away_team"))
        for bk in g.get("bookmakers",[]):
            if bk.get("key")!="pinnacle": continue
            for m in bk.get("markets",[]):
                if m.get("key")!="totals": continue
                outs=m.get("outcomes",[])
                over=next((o for o in outs if o["name"]=="Over"),None)
                under=next((o for o in outs if o["name"]=="Under"),None)
                if over and under and over.get("point") is not None:
                    po,pu=devig(over["price"],under["price"])
                    out[(h,a)]={"line":float(over["point"]),"p_over":po,"p_under":pu}
    return out

def fetch_polymarket():
    evs=get("https://gamma-api.polymarket.com/events?series_id=11433&active=true&limit=80")
    out=[]
    for e in evs:
        t=e.get("title","")
        if " vs" not in t.lower(): continue
        th,ta=parse_title(t)
        if not th: continue
        slug=e.get("slug","")
        try: mm=get("https://gamma-api.polymarket.com/events?slug=%s-more-markets" % slug)
        except: continue
        if not (isinstance(mm,list) and mm): continue
        totals={}
        for m in mm[0].get("markets",[]):
            if m.get("sportsMarketType")!="totals": continue
            line=m.get("line")
            try:
                pr=json.loads(m.get("outcomePrices","[]")); tk=json.loads(m.get("clobTokenIds","[]"))
            except: continue
            if line is not None and len(pr)>=2 and len(tk)>=2:
                totals[float(line)]={"over":(tk[0],float(pr[0])),"under":(tk[1],float(pr[1]))}
        out.append({"title":t,"home":th,"away":ta,"slug":slug,"totals":totals})
    return out

def build_candidates():
    pinn=fetch_pinnacle(); poly=fetch_polymarket()
    cands=[]; matched=0; line_ok=0
    for pm in poly:
        pdata=None
        for (ph,pa),pd in pinn.items():
            if (ph==pm["home"] and pa==pm["away"]) or (ph==pm["away"] and pa==pm["home"]):
                pdata=pd; break
        if not pdata: continue
        matched+=1
        pl=pdata["line"]
        if pl not in pm["totals"]: continue
        line_ok+=1
        leg=pm["totals"][pl]; ttl=pm["title"]; slug=pm["slug"]
        tok_o,price_o=leg["over"]; tok_u,price_u=leg["under"]
        cands.append({"sport":"SOCCER","price":price_o,"p_raw":pdata["p_over"],"p_source":"pinnacle",
            "event_title":"%s O/U%s OVER"%(ttl,pl),"token_id":tok_o,"asset":"Over %s"%pl,"start_time":"","slug":slug})
        cands.append({"sport":"SOCCER","price":price_u,"p_raw":pdata["p_under"],"p_source":"pinnacle",
            "event_title":"%s O/U%s UNDER"%(ttl,pl),"token_id":tok_u,"asset":"Under %s"%pl,"start_time":"","slug":slug})
    return cands, matched, line_ok, len(pinn), len(poly)

def run_and_push():
    try: from telegram_push import send
    except Exception: send=None
    cands,matched,line_ok,n_pinn,n_poly = build_candidates()
    now=datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    if not cands:
        msg=("\U0001F30D *世界杯分析* | %s\n数据源:Pinnacle(去vig) vs Polymarket\n\n"
             "\U0001F4E1 Pinnacle %d 场 | Polymarket %d 场\n双队匹配 %d 场 | line对齐可比 %d 场\n\n"
             "\u2705 *执行标的(0 个)*\n(无可比对盘口或line未对齐)" % (now,n_pinn,n_poly,matched,line_ok))
        if send: send(msg)
        print(msg); return
    res=engine.analyze(cands,BANKROLL)
    appr=res.get("approved",[]); rej=res.get("rejected",[])
    msg=("\U0001F30D *世界杯分析* | %s\n本金 $%.0f | 数据源:Pinnacle(去vig) vs Polymarket\n\n"
         "\U0001F4E1 *数据源状态*\n\U0001F7E2 Pinnacle: %d 场 | Polymarket: %d 场\n"
         "\U0001F7E2 双队匹配: %d 场 | line对齐可比: %d 场\n\n" % (now,BANKROLL,n_pinn,n_poly,matched,line_ok))
    msg+="\u2705 *执行标的(%d 个)*\n" % len(appr)
    if appr:
        for i,m in enumerate(appr,1):
            msg+=("\n*#%d %s*\n• 原始 p:%.3f\n• 校准后 p:%.3f\n• Edge:%.1f%%\n• 净 EV:%+.3f\n• 价格:%d\u00a2\n\U0001F4B0 下注 $%.2f\n" % (
                i,m.get("event_title","")[:45],m.get("p_raw",0),m.get("p_calibrated",0),
                (m.get("edge") or 0)*100,m.get("ev") or 0,int(m.get("price",0)*100),m.get("bet_amount") or 0))
    else:
        msg+="(世界杯市场较有效,暂无过三关错价)\n"
    if rej:
        rs=sorted(rej,key=lambda x:-(x.get("edge") or -9))
        msg+="\n\U0001F6A7 *被拦截(%d 个,按 Edge 排序)*\n```\n" % len(rej)
        for m in rs[:15]:
            ev=m.get("event_title","")[:32]
            msg+="%-34s %2d\u00a2 Edge=%+.0f%% [%s]\n" % (ev,int(m.get("price",0)*100),(m.get("edge") or 0)*100,m.get("gate","G?"))
        msg+="```"
    if send: send(msg)
    print("已推送世界杯分析: APPROVED %d, 拦截 %d" % (len(appr),len(rej)))

if __name__=="__main__":
    print("="*60); print("世界杯 dry-run (手动跑)"); print("="*60)
    run_and_push()
