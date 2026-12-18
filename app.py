import os, io, csv, json, math
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo
import requests
from flask import Flask, render_template, request, jsonify

app=Flask(__name__)
IST=ZoneInfo("Asia/Kolkata")
API=os.getenv("KITE_API_KEY","")
TOKEN=os.getenv("KITE_ACCESS_TOKEN","")
NIFTY_SPOT_TOKEN=int(os.getenv("NIFTY_SPOT_TOKEN","256265"))
TARGET=float(os.getenv("OPTION_TARGET_POINTS","35"))
STOP=float(os.getenv("OPTION_STOP_POINTS","20"))
MAX_SPREAD_PCT=float(os.getenv("MAX_SPREAD_PCT","2.0"))
MAX_QUOTE_AGE=int(os.getenv("MAX_QUOTE_AGE_SECONDS","90"))
# Set to an authorized IEP provider integration only. Kite quote API does not expose NSE pre-open IEP.
IEP_PROVIDER=os.getenv("IEP_PROVIDER","manual")

def headers():
    if not API or not TOKEN: raise RuntimeError("Missing KITE_API_KEY or KITE_ACCESS_TOKEN.")
    return {"X-Kite-Version":"3","Authorization":f"token {API}:{TOKEN}"}

def kite(path,params=None):
    r=requests.get("https://api.kite.trade"+path,headers=headers(),params=params,timeout=15)
    r.raise_for_status()
    j=r.json()
    if j.get("status")!="success": raise RuntimeError(j.get("message","Kite API error"))
    return j["data"]

def instrument_dump():
    r=requests.get("https://api.kite.trade/instruments/NFO",headers=headers(),timeout=30)
    r.raise_for_status()
    return list(csv.DictReader(io.StringIO(r.text)))

def get_daily():
    now=datetime.now(IST)
    end=now.replace(hour=8,minute=59,second=0,microsecond=0)
    start=end-timedelta(days=15)
    candles=kite(f"/instruments/historical/{NIFTY_SPOT_TOKEN}/day",
      {"from":start.strftime("%Y-%m-%d %H:%M:%S"),"to":end.strftime("%Y-%m-%d %H:%M:%S")})
    if len(candles)<2: raise RuntimeError("Insufficient completed daily candles.")
    return candles[-2],candles[-1]

def nearest_future(rows, today):
    arr=[]
    for x in rows:
        if x.get("name")=="NIFTY" and x.get("instrument_type")=="FUT":
            try:
                exp=date.fromisoformat(x["expiry"])
                if exp>=today: arr.append((exp,x))
            except: pass
    if not arr: raise RuntimeError("No active NIFTY futures contract.")
    return sorted(arr,key=lambda z:z[0])[0][1]

def quote(key):
    q=kite("/quote",{"i":key}).get(key)
    if not q: raise RuntimeError(f"No quote for {key}")
    return q

def quote_age(q, now):
    stamp=q.get("timestamp") or q.get("last_trade_time")
    if not stamp: return None
    try:
        dt=datetime.fromisoformat(stamp.replace("Z","+00:00"))
        if dt.tzinfo is None: dt=dt.replace(tzinfo=IST)
        return max(0,(now-dt.astimezone(IST)).total_seconds())
    except: return None

def candle_clv(c):
    rng=max(float(c["high"])-float(c["low"]),0.01)
    return (float(c["close"])-float(c["low"]))/rng

def analyze(iep, iep_time):
    now=datetime.now(IST)
    prev, last=get_daily()
    rows=instrument_dump()
    futrow=nearest_future(rows,now.date())
    futkey="NFO:"+futrow["tradingsymbol"]
    fq=quote(futkey)
    fprice=float(fq["last_price"])
    spotq=quote("NSE:NIFTY 50")
    spot=float(spotq["last_price"])
    prevclose=float(last["close"])
    clv=candle_clv(last)
    gap=float(iep)-prevclose if iep is not None else None
    gap_pct=gap/prevclose*100 if gap is not None else None
    score=0; reasons=[]
    if clv>=.70: score+=1; reasons.append("Previous session closed in upper 30% of its range (+1).")
    elif clv<=.30: score-=1; reasons.append("Previous session closed in lower 30% of its range (-1).")
    else: reasons.append("Previous session close was mid-range (0).")
    ph=float(last["high"]); pl=float(last["low"])
    if iep is not None:
        if iep>ph: score+=2; reasons.append("Verified IEP above previous high (+2).")
        elif iep<pl: score-=2; reasons.append("Verified IEP below previous low (-2).")
        elif gap_pct>=.35: score+=1; reasons.append("IEP gap >= +0.35% (+1).")
        elif gap_pct<=-.35: score-=1; reasons.append("IEP gap <= -0.35% (-1).")
        else: reasons.append("IEP gap is small/inside range (0).")
    else: reasons.append("No verified IEP supplied; directional signal disabled.")
    age=None
    if iep_time:
        try:
            dt=datetime.fromisoformat(iep_time)
            if dt.tzinfo is None: dt=dt.replace(tzinfo=IST)
            age=(now-dt.astimezone(IST)).total_seconds()
        except: pass
    valid_iep=iep is not None and age is not None and -30<=age<=MAX_QUOTE_AGE
    # Hard validation: require explicit IEP + recent timestamp; no proxy substitution.
    side="NO TRADE"
    if valid_iep and score>=2: side="CE"
    elif valid_iep and score<=-2: side="PE"
    atm=int(round(spot/50)*50)
    # Select nearest expiry ATM option contract and fetch full quote/depth.
    opts=[x for x in rows if x.get("name")=="NIFTY" and x.get("instrument_type") in ("CE","PE")]
    expiry_candidates=[]
    for x in opts:
        try:
            ex=date.fromisoformat(x["expiry"])
            if ex>=now.date(): expiry_candidates.append(ex)
        except: pass
    expiry=min(expiry_candidates) if expiry_candidates else None
    option_info={}
    if expiry:
        for typ in ("CE","PE"):
            candidates=[x for x in opts if x.get("instrument_type")==typ and x.get("expiry")==expiry.isoformat()]
            if candidates:
                selected=min(candidates,key=lambda x:abs(float(x["strike"])-atm))
                key="NFO:"+selected["tradingsymbol"]
                oq=quote(key)
                depth=oq.get("depth",{})
                buys=depth.get("buy",[]); sells=depth.get("sell",[])
                bid=float(buys[0]["price"]) if buys else None
                ask=float(sells[0]["price"]) if sells else None
                mid=(bid+ask)/2 if bid and ask else None
                spread=(ask-bid)/mid*100 if mid and ask>=bid else None
                ageq=quote_age(oq,now)
                option_info[typ]={"symbol":selected["tradingsymbol"],"strike":float(selected["strike"]),
                  "expiry":expiry.isoformat(),"ltp":oq.get("last_price"),"bid":bid,"ask":ask,
                  "spread_pct":round(spread,3) if spread is not None else None,
                  "quote_age_seconds":round(ageq,1) if ageq is not None else None,
                  "liquid_quote_ok":bool(bid and ask and ask>=bid and spread is not None and spread<=MAX_SPREAD_PCT and ageq is not None and ageq<=MAX_QUOTE_AGE)}
    # Trade candidate is informational only; only publish if option quote quality passes.
    chosen=option_info.get(side) if side in ("CE","PE") else None
    if side in ("CE","PE") and (not chosen or not chosen.get("liquid_quote_ok")):
        side="NO TRADE"; reasons.append("Option quote missing, stale or spread exceeds configured limit.")
    return {
      "as_of":now.isoformat(),"side":side,"score":score,"reasons":reasons,
      "previous":{"open":float(last["open"]),"high":ph,"low":pl,"close":prevclose,"clv":round(clv,3)},
      "iep":{"value":iep,"timestamp":iep_time,"age_seconds":round(age,1) if age is not None else None,"valid":valid_iep,
             "provider":IEP_PROVIDER,"gap_points":round(gap,2) if gap is not None else None,"gap_pct":round(gap_pct,3) if gap_pct is not None else None},
      "futures":{"symbol":futrow["tradingsymbol"],"expiry":futrow["expiry"],"ltp":fprice,"quote_age_seconds":quote_age(fq,now)},
      "spot":{"ltp":spot,"quote_age_seconds":quote_age(spotq,now),"atm_strike":atm},
      "options":option_info,"selected_option":chosen,
      "risk":{"target_points":TARGET,"stop_points":STOP,"max_spread_pct":MAX_SPREAD_PCT,
              "max_loss_per_lot_estimate":None,
              "note":"35-point target and stop are premium points. Quantity/lot size and rupee risk must be checked against current contract specifications."},
      "warnings":["Kite Connect quote snapshots do not provide a verified NSE pre-open IEP field. Enter the official NSE futures IEP and its timestamp from an authorized source; do not substitute futures LTP.",
                  "This is a signal-only tool. It never submits orders.",
                  "A 35-point option premium target is not guaranteed; validate using historical option candles and bid/ask data."]
    }

@app.route("/")
def index():
    return render_template("index.html", now=datetime.now(IST).strftime("%d-%b-%Y %H:%M:%S IST"))

@app.route("/api/analyze",methods=["POST"])
def api_analyze():
    body=request.get_json(force=True)
    try:
        iep=float(body["iep"]) if body.get("iep") not in (None,"") else None
        stamp=body.get("iep_timestamp")
        return jsonify(analyze(iep,stamp))
    except Exception as e: return jsonify({"error":str(e)}),503

@app.route("/api/backtest",methods=["POST"])
def backtest():
    # Upload daily OHLC CSV and intraday NIFTY 5m CSV. Tests index direction only,
    # not option-premium returns. Expected columns documented in README.
    try:
        daily=request.files["daily"].read().decode("utf-8-sig")
        intra=request.files["intraday"].read().decode("utf-8-sig")
        drows=list(csv.DictReader(io.StringIO(daily)))
        irows=list(csv.DictReader(io.StringIO(intra)))
        def pick(row,*names):
            low={k.lower().strip():v for k,v in row.items()}
            for n in names:
                if n.lower() in low and low[n.lower()]!="": return low[n.lower()]
            raise ValueError("Missing column: "+"/".join(names))
        daily_by={}
        for r in drows:
            dt=pick(r,"date","datetime")[:10]
            daily_by[dt]=r
        sessions={}
        for r in irows:
            dt=pick(r,"date","datetime")[:10]
            sessions.setdefault(dt,[]).append(r)
        dates=sorted(sessions)
        trades=[]
        for idx,dt in enumerate(dates):
            if idx==0: continue
            prevdate=dates[idx-1]
            if prevdate not in daily_by or dt not in daily_by: continue
            p=daily_by[prevdate]
            op=float(pick(p,"open")); hi=float(pick(p,"high")); lo=float(pick(p,"low")); cl=float(pick(p,"close"))
            day=sorted(sessions[dt],key=lambda x:pick(x,"datetime","date"))
            # Intraday first candle open is proxy only; no actual preopen IEP exists in these files.
            first=day[0]
            dayopen=float(pick(first,"open"))
            gap=dayopen-cl
            clv=(cl-lo)/max(hi-lo,.01)
            score=(1 if clv>=.70 else -1 if clv<=.30 else 0)
            if dayopen>hi: score+=2
            elif dayopen<lo: score-=2
            elif gap/cl*100>=.35: score+=1
            elif gap/cl*100<=-.35: score-=1
            side="CE" if score>=2 else "PE" if score<=-2 else "NO TRADE"
            close=float(pick(day[-1],"close"))
            realized="UP" if close>dayopen else "DOWN" if close<dayopen else "FLAT"
            correct=(side=="CE" and realized=="UP") or (side=="PE" and realized=="DOWN")
            trades.append({"date":dt,"side":side,"score":score,"realized":realized,"correct":correct if side!="NO TRADE" else None})
        active=[x for x in trades if x["side"]!="NO TRADE"]
        correct=sum(1 for x in active if x["correct"])
        return jsonify({"sessions":len(trades),"signals":len(active),"no_trade":len(trades)-len(active),
          "correct":correct,"accuracy_pct":round(correct/len(active)*100,2) if active else None,
          "rows":trades,"limitation":"This backtest uses the first intraday candle open as a proxy for the opening price, not a pre-open IEP. It tests NIFTY direction only, not CE/PE premium targets, stop-loss, fills, slippage or costs. Use historical option candles for a true options backtest."})
    except Exception as e: return jsonify({"error":str(e)}),400

if __name__=="__main__": app.run(host="0.0.0.0",port=int(os.getenv("PORT","5000")))
