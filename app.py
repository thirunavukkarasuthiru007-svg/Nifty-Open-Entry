import os, io, csv
from datetime import datetime
from zoneinfo import ZoneInfo
import time
import requests
from datetime import date
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)
IST = ZoneInfo("Asia/Kolkata")
TARGET = float(os.getenv("OPTION_TARGET_POINTS", "35"))
STOP = float(os.getenv("OPTION_STOP_POINTS", "20"))
MAX_SPREAD_PCT = float(os.getenv("MAX_SPREAD_PCT", "2.0"))
MAX_IEP_AGE = int(os.getenv("MAX_QUOTE_AGE_SECONDS", "90"))


def num(body, key, required=False):
    v = body.get(key)
    if v in (None, ""):
        if required:
            raise ValueError("Please fill: " + key.replace("_", " "))
        return None
    return float(v)


def option_check(bid, ask):
    """Same rule as before: bid/ask present, not crossed, spread <= max."""
    if bid is None or ask is None or bid <= 0 or ask <= 0:
        return {"bid": bid, "ask": ask, "spread_pct": None, "ok": None}
    if ask < bid:
        return {"bid": bid, "ask": ask, "spread_pct": None, "ok": False}
    mid = (bid + ask) / 2
    spread = (ask - bid) / mid * 100
    return {"bid": bid, "ask": ask, "spread_pct": round(spread, 3), "ok": spread <= MAX_SPREAD_PCT}


def analyze(body):
    now = datetime.now(IST)
    high = num(body, "prev_high", True)
    low = num(body, "prev_low", True)
    close = num(body, "prev_close", True)
    if high < low:
        raise ValueError("Previous high cannot be below previous low.")
    iep = num(body, "iep")
    spot = num(body, "spot")
    # The IEP is read right before pressing Analyse, so its time is "now" unless a time is supplied.
    stamp = body.get("iep_timestamp") or now.isoformat()
    time_auto = not body.get("iep_timestamp")

    clv = (close - low) / max(high - low, 0.01)
    gap = iep - close if iep is not None else None
    gap_pct = gap / close * 100 if gap is not None else None

    score = 0
    reasons = []
    if clv >= .70:
        score += 1
        reasons.append("Previous session closed in upper 30% of its range (+1).")
    elif clv <= .30:
        score -= 1
        reasons.append("Previous session closed in lower 30% of its range (-1).")
    else:
        reasons.append("Previous session close was mid-range (0).")

    if iep is not None:
        if iep > high:
            score += 2
            reasons.append("IEP above previous high (+2).")
        elif iep < low:
            score -= 2
            reasons.append("IEP below previous low (-2).")
        elif gap_pct >= .35:
            score += 1
            reasons.append("IEP gap >= +0.35% (+1).")
        elif gap_pct <= -.35:
            score -= 1
            reasons.append("IEP gap <= -0.35% (-1).")
        else:
            reasons.append("IEP gap is small/inside range (0).")
    else:
        reasons.append("No IEP entered; directional signal disabled.")

    age = None
    if stamp:
        try:
            dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=IST)
            age = (now - dt.astimezone(IST)).total_seconds()
        except Exception:
            pass
    valid_iep = iep is not None and age is not None and -30 <= age <= MAX_IEP_AGE
    if time_auto and iep is not None:
        reasons.append("IEP time taken as the moment you pressed Analyse. Press it right after reading the IEP.")
    if iep is not None and not valid_iep:
        reasons.append("IEP timestamp missing or older than %d seconds: NO TRADE." % MAX_IEP_AGE)

    side = "NO TRADE"
    if valid_iep and score >= 2:
        side = "CE"
    elif valid_iep and score <= -2:
        side = "PE"

    options = {
        "CE": option_check(num(body, "ce_bid"), num(body, "ce_ask")),
        "PE": option_check(num(body, "pe_bid"), num(body, "pe_ask")),
    }
    warnings = [
        "Signal only. This app never places orders.",
        "All numbers here are typed by you. Check them against your NSE / broker screen.",
        "A 35-point premium target is not guaranteed; size trades with a fixed rupee risk and the current lot size.",
    ]
    if side in ("CE", "PE"):
        oc = options[side]
        if oc["ok"] is False:
            side = "NO TRADE"
            reasons.append("Option spread above %.1f%% or bid/ask crossed: NO TRADE." % MAX_SPREAD_PCT)
        elif oc["ok"] is None:
            warnings.insert(0, "Option bid/ask not entered, so liquidity was NOT checked. Confirm spread is within %.1f%% before trading." % MAX_SPREAD_PCT)

    atm = int(round(spot / 50) * 50) if spot else None
    return {
        "side": side, "score": score, "reasons": reasons, "warnings": warnings,
        "previous": {"high": high, "low": low, "close": close, "clv": round(clv, 3)},
        "iep": {"value": iep, "age_seconds": round(age, 1) if age is not None else None, "valid": valid_iep,
                "gap_points": round(gap, 2) if gap is not None else None,
                "gap_pct": round(gap_pct, 3) if gap_pct is not None else None},
        "atm_strike": atm, "options": options,
        "risk": {"target": TARGET, "stop": STOP},
    }


_cache = {"t": 0, "data": None}


def fetch_prev():
    """Previous completed NIFTY 50 daily candle from Yahoo Finance (unofficial public feed)."""
    if _cache["data"] and time.time() - _cache["t"] < 600:
        return _cache["data"]
    r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/%5ENSEI",
                     params={"range": "1mo", "interval": "1d"},
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    ts = res["timestamp"]
    q = res["indicators"]["quote"][0]
    today = datetime.now(IST).date()
    best = None
    for i, t in enumerate(ts):
        d = datetime.fromtimestamp(t, IST).date()
        h, l, c = q["high"][i], q["low"][i], q["close"][i]
        if d < today and None not in (h, l, c):
            best = {"date": d.isoformat(), "high": round(h, 2), "low": round(l, 2), "close": round(c, 2)}
    if not best:
        raise RuntimeError("No completed daily candle found.")
    best["source"] = "Yahoo Finance ^NSEI"
    _cache.update(t=time.time(), data=best)
    return best


@app.route("/api/prev")
def api_prev():
    try:
        return jsonify(fetch_prev())
    except Exception as e:
        return jsonify({"error": "Auto-fetch failed (" + str(e)[:80] + "). Type the values manually."}), 502


@app.route("/")
def index():
    return render_template("index.html", now=datetime.now(IST).strftime("%d-%b-%Y %H:%M:%S IST"))


@app.route("/api/analyze", methods=["POST"])
def api_analyze():
    try:
        return jsonify(analyze(request.get_json(force=True)))
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/backtest", methods=["POST"])
def backtest():
    try:
        daily = request.files["daily"].read().decode("utf-8-sig")
        intra = request.files["intraday"].read().decode("utf-8-sig")
        drows = list(csv.DictReader(io.StringIO(daily)))
        irows = list(csv.DictReader(io.StringIO(intra)))

        def pick(row, *names):
            low = {k.lower().strip(): v for k, v in row.items()}
            for n in names:
                if n.lower() in low and low[n.lower()] != "":
                    return low[n.lower()]
            raise ValueError("Missing column: " + "/".join(names))

        daily_by = {}
        for r in drows:
            daily_by[pick(r, "date", "datetime")[:10]] = r
        sessions = {}
        for r in irows:
            sessions.setdefault(pick(r, "date", "datetime")[:10], []).append(r)
        dates = sorted(sessions)
        trades = []
        for idx, dt in enumerate(dates):
            if idx == 0:
                continue
            prevdate = dates[idx - 1]
            if prevdate not in daily_by or dt not in daily_by:
                continue
            p = daily_by[prevdate]
            hi = float(pick(p, "high")); lo = float(pick(p, "low")); cl = float(pick(p, "close"))
            day = sorted(sessions[dt], key=lambda x: pick(x, "datetime", "date"))
            dayopen = float(pick(day[0], "open"))
            gap = dayopen - cl
            clv = (cl - lo) / max(hi - lo, .01)
            score = (1 if clv >= .70 else -1 if clv <= .30 else 0)
            if dayopen > hi:
                score += 2
            elif dayopen < lo:
                score -= 2
            elif gap / cl * 100 >= .35:
                score += 1
            elif gap / cl * 100 <= -.35:
                score -= 1
            side = "CE" if score >= 2 else "PE" if score <= -2 else "NO TRADE"
            close = float(pick(day[-1], "close"))
            realized = "UP" if close > dayopen else "DOWN" if close < dayopen else "FLAT"
            correct = (side == "CE" and realized == "UP") or (side == "PE" and realized == "DOWN")
            trades.append({"date": dt, "side": side, "score": score, "realized": realized,
                           "correct": correct if side != "NO TRADE" else None})
        active = [x for x in trades if x["side"] != "NO TRADE"]
        correct = sum(1 for x in active if x["correct"])
        return jsonify({"sessions": len(trades), "signals": len(active), "no_trade": len(trades) - len(active),
                        "correct": correct,
                        "accuracy_pct": round(correct / len(active) * 100, 2) if active else None,
                        "rows": trades,
                        "limitation": "Uses the first intraday candle open as a proxy for the opening price, not a pre-open IEP. Tests NIFTY direction only, not option premium targets, stops, fills, slippage or costs."})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5000")))
