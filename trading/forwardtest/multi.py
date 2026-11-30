"""Multi-strategy intraday research harness. PAPER/RESEARCH ONLY - never places orders.
Short-side strategies are measured for research; the trading config does not allow shorting.

  python multi.py backtest     walk-forward on the last 60 days of 5-min bars (tune 2/3, check 1/3)
  python multi.py close        score today's signals for every strategy, append multi_ledger.csv
  python multi.py scorecard    running results + pass/fail bar, written to scorecard.txt

Every trade: entry on a completed 5-min bar's close, stop checked before target on each later bar
(conservative), flat by 15:55 ET, 0.05% round-trip cost deducted.
PASS bar (5 strategies tested -> Bonferroni): >= 40 forward trades, avg R > 0 after costs,
t-stat > 2.6 (one-sided p < 0.01 / 5 ~ 0.002 would need ~2.9; 2.6 is the practical floor), and
profit factor > 1.2. Until a strategy passes, the answer is "no proven edge".
"""
import sys, os, csv, json, math, statistics, datetime, time
sys.path.insert(0, r"C:\Users\frank\.claude\skills\trader-timemachine")
import timemachine as tm

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache"); os.makedirs(CACHE, exist_ok=True)
UNIVERSE = ("AAPL MSFT NVDA AMZN META GOOGL AVGO TSLA AMD NFLX PLTR COIN MU SMCI UBER CRWD ORCL CRM ADBE INTC "
            "QCOM TXN AMAT LRCX KLAC MRVL ARM PANW SNOW SHOP ABNB DASH NET DDOG ZS MDB TTD ROKU SQ PYPL "
            "JPM BAC GS MS C WFC V MA XOM CVX COP OXY BA CAT DE GE LLY UNH JNJ PFE").split()
COST = 0.0005
FLAT = 76
GATE_SYMBOL = "QQQ"

# ------------------------------------------------------------------ data
def sessions(sym, now, cache_hours=None):
    p = os.path.join(CACHE, sym + ".json")
    if cache_hours and os.path.exists(p) and time.time() - os.path.getmtime(p) < cache_hours * 3600:
        text = open(p, encoding="utf-8").read()
    else:
        text = tm.fetch_chart(sym); time.sleep(0.35)
        open(p, "w", encoding="utf-8").write(text)
    _, bars, _ = tm.parse_bars(tm.chart_result(text, sym), now)
    return tm.split_sessions(bars)

def full_days(S):
    return [d for d in sorted(S) if len(S[d]) == 78]

def market_state(Q, day):
    prior = [d for d in full_days(Q) if d < day]
    if len(prior) < 20 or day not in Q or 2 not in Q[day]:
        return None
    closes = [Q[d][77]["c"] for d in prior]
    ma = statistics.mean(closes[-20:])
    return dict(up_trend=closes[-1] > ma, early_up=Q[day][2]["c"] > closes[-1])

# ------------------------------------------------------------------ strategies
# each returns None or dict(side, k=entry bar index, entry, stop, target)
def _or(D, n=3):
    return max(D[i]["h"] for i in range(n)), min(D[i]["l"] for i in range(n))

def _mk(side, k, e, s, R):
    risk = (e - s) if side == "long" else (s - e)
    if risk <= e * 0.0005: return None
    t = e + R * risk if side == "long" else e - R * risk
    return dict(side=side, k=k, entry=e, stop=s, target=t, tR=R)

def orb_long_v3(D, pc, m):          # breakout up, early, market gate on
    if not m or not (m["up_trend"] and m["early_up"]): return None
    oh, ol = _or(D)
    k = next((i for i in range(3, 12) if D[i]["c"] > oh), None)
    return k is not None and _mk("long", k, D[k]["c"], ol, 1.5) or None

def orb_short(D, pc, m):            # breakdown, early, only in a falling market (research)
    if not m or m["up_trend"] or m["early_up"]: return None
    oh, ol = _or(D)
    k = next((i for i in range(3, 12) if D[i]["c"] < ol), None)
    return k is not None and _mk("short", k, D[k]["c"], oh, 1.5) or None

def gap_fade_long(D, pc, m):        # gapped down >=2%, buy when it reclaims the first 15-min high (reversal)
    if pc is None or D[0]["o"] > pc * 0.98: return None
    oh, ol = _or(D)
    k = next((i for i in range(3, 18) if D[i]["c"] > oh), None)
    return k is not None and _mk("long", k, D[k]["c"], ol, 2.0) or None

def vwap_reclaim_long(D, pc, m):    # after 10:30, first close back above session VWAP after trading below it; uptrend market only
    if not m or not m["up_trend"]: return None
    pv = vv = 0.0; below = False
    for i in range(0, 60):
        b = D[i]; tp = (b["h"] + b["l"] + b["c"]) / 3; pv += tp * (b["v"] or 1); vv += (b["v"] or 1)
        vwap = pv / vv
        if i < 12: below = below or b["c"] < vwap; continue
        if b["c"] < vwap: below = True
        elif below and b["c"] > vwap:
            lo = min(D[j]["l"] for j in range(max(0, i - 6), i + 1))
            return _mk("long", i, b["c"], lo, 1.5)
    return None

def trend_day_hold(D, pc, m):       # strong first hour (>+1.5% vs prior close, closing near hour high): buy 10:30, hold to 15:55
    if pc is None or not m or not m["up_trend"]: return None
    k = 11; hi = max(D[i]["h"] for i in range(12)); lo = min(D[i]["l"] for i in range(12))
    c = D[k]["c"]
    if c < pc * 1.015 or (hi - lo) <= 0 or (c - lo) / (hi - lo) < 0.8: return None
    return _mk("long", k, c, lo, 3.0)

STRATS = dict(orb_long_v3=orb_long_v3, orb_short=orb_short, gap_fade_long=gap_fade_long,
              vwap_reclaim_long=vwap_reclaim_long, trend_day_hold=trend_day_hold)

def score(D, sig):
    long = sig["side"] == "long"; risk = abs(sig["entry"] - sig["stop"])
    for i in range(sig["k"] + 1, FLAT + 1):
        b = D.get(i)
        if b is None: continue
        if (b["l"] <= sig["stop"]) if long else (b["h"] >= sig["stop"]): R, how = -1.0, "stop"; break
        if (b["h"] >= sig["target"]) if long else (b["l"] <= sig["target"]): R, how = sig["tR"], "target"; break
    else:
        cl = D[FLAT]["c"]; R, how = ((cl - sig["entry"]) if long else (sig["entry"] - cl)) / risk, "flat"
    return round(R - COST * sig["entry"] / risk, 3), how

def stats(Rs):
    if not Rs: return dict(n=0)
    w = sum(r for r in Rs if r > 0); l = -sum(r for r in Rs if r < 0)
    sd = statistics.stdev(Rs) if len(Rs) > 1 else 0
    return dict(n=len(Rs), avg=round(statistics.mean(Rs), 3), total=round(sum(Rs), 1),
                win=round(sum(r > 0 for r in Rs) / len(Rs), 2), pf=round(w / l, 2) if l else None,
                t=round(statistics.mean(Rs) / (sd / math.sqrt(len(Rs))), 2) if sd else None)

def passes(s):
    return s.get("n", 0) >= 40 and s["avg"] > 0 and (s["t"] or 0) > 2.6 and (s["pf"] or 0) > 1.2

# ------------------------------------------------------------------ modes
def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

def backtest():
    now = now_utc(); Q = sessions(GATE_SYMBOL, now, cache_hours=12)
    res = {s: {"tune": [], "check": []} for s in STRATS}
    ok = 0
    for sym in UNIVERSE:
        try: S = sessions(sym, now, cache_hours=12)
        except Exception as ex: print("skip", sym, ex); continue
        ok += 1; days = full_days(S); cut = int(len(days) * 2 / 3)
        for i, d in enumerate(days):
            if i == 0: continue
            m = market_state(Q, d); pc = S[days[i - 1]][77]["c"]
            for name, f in STRATS.items():
                sig = f(S[d], pc, m)
                if sig: res[name]["tune" if i < cut else "check"].append(score(S[d], sig)[0])
    lines = ["Backtest %s: %d of %d symbols, ~60 sessions each, costs 0.05%% round trip" % (now.date(), ok, len(UNIVERSE))]
    for name in STRATS:
        a, b = stats(res[name]["tune"]), stats(res[name]["check"])
        lines.append("%-18s tune %s | check %s" % (name, a, b))
    out = "\n".join(lines); print(out)
    open(os.path.join(HERE, "backtest.txt"), "w").write(out + "\n")

def close(day=None):
    now = now_utc(); ny = tm.to_eastern(now); day = day or ny.date().isoformat()
    Q = sessions(GATE_SYMBOL, now, cache_hours=1)
    if day not in Q or len(Q[day]) < 78:
        print("no full session for", day); return
    m = market_state(Q, day); rows = []
    for sym in UNIVERSE:
        try: S = sessions(sym, now, cache_hours=1)
        except Exception as ex: print("skip", sym, ex); continue
        if len(S.get(day, {})) < 78: continue
        prev = [d for d in full_days(S) if d < day]; pc = S[prev[-1]][77]["c"] if prev else None
        for name, f in STRATS.items():
            sig = f(S[day], pc, m)
            if sig:
                R, how = score(S[day], sig)
                rows.append(dict(date=day, strategy=name, symbol=sym, side=sig["side"], time=tm.clock12(570 + 5 * (sig["k"] + 1)),
                                 entry=round(sig["entry"], 2), stop=round(sig["stop"], 2), target=round(sig["target"], 2), outcome=how, R=R))
    led = os.path.join(HERE, "multi_ledger.csv")
    old = [r for r in csv.DictReader(open(led))] if os.path.exists(led) else []
    old = [r for r in old if r["date"] != day]           # re-running a day replaces it
    fields = ["date", "strategy", "symbol", "side", "time", "entry", "stop", "target", "outcome", "R"]
    with open(led, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields); w.writeheader(); w.writerows(old + rows)
    msg = "%s market %s: %d signals (%s)" % (day, m, len(rows), ", ".join("%s %d" % (s, sum(r["strategy"] == s for r in rows)) for s in STRATS))
    print(msg); open(os.path.join(HERE, "multi.log"), "a").write(msg + "\n")

def scorecard():
    led = os.path.join(HERE, "multi_ledger.csv")
    rows = list(csv.DictReader(open(led))) if os.path.exists(led) else []
    days = sorted({r["date"] for r in rows})
    lines = ["FORWARD SCORECARD %s  (%d sessions: %s to %s)" % (datetime.date.today(), len(days), days[0] if days else "-", days[-1] if days else "-"),
             "PASS = >=40 trades, avg R > 0 after costs, t > 2.6, profit factor > 1.2", ""]
    for name in STRATS:
        s = stats([float(r["R"]) for r in rows if r["strategy"] == name])
        lines.append("%-18s %-6s %s" % (name, "PASS" if passes(s) else "-", s))
    lines.append(""); lines.append("No strategy is 'proven' until it shows PASS here on forward data. Nothing here is an order or advice.")
    out = "\n".join(lines); print(out)
    open(os.path.join(HERE, "scorecard.txt"), "w").write(out + "\n")

FORWARD_START = "2026-11-19"

def catch_up():
    """Score every full session since FORWARD_START that the ledger doesn't have yet (the PC may have been off)."""
    led = os.path.join(HERE, "multi_ledger.csv")
    have = {r["date"] for r in csv.DictReader(open(led))} if os.path.exists(led) else set()
    done = set(open(os.path.join(HERE, "scored_days.txt")).read().split()) if os.path.exists(os.path.join(HERE, "scored_days.txt")) else set()
    Q = sessions(GATE_SYMBOL, now_utc())
    todo = [d for d in full_days(Q) if d >= FORWARD_START and d not in have and d not in done]
    if not todo: print("nothing new to score"); return
    for d in todo:
        close(d)
        open(os.path.join(HERE, "scored_days.txt"), "a").write(d + "\n")

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "catchup"
    {"backtest": backtest, "scorecard": scorecard, "catchup": catch_up}.get(mode, lambda: close(sys.argv[2] if len(sys.argv) > 2 else None))()
