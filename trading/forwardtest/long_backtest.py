"""~2-year intraday backtest on Yahoo 60-minute bars (5-min bars only go back 60 days).
RESEARCH ONLY - never places orders.

Bars per session: 9:30, 10:30, ..., 15:30 (7 bars, last is 30 min). Half days are skipped.
Entries on a completed bar's close. On every later bar the stop is checked BEFORE the target
(when one hourly bar touches both, it counts as a loss - conservative). Exit at the 16:00 close.
Costs: 0.05% of entry, round trip, in every trade's R.

Statistics are CLUSTERED BY DAY: trades on the same day move together, so each day's trades are
averaged into one number and the t-stat is computed over days. Results are split by calendar
quarter and by market regime (QQQ above/below its 20-day average) to see whether an edge persists.
"""
import sys, os, json, math, statistics, time, datetime, collections, urllib.request, urllib.error
sys.path.insert(0, r"C:\Users\frank\.claude\skills\trader-timemachine")
import timemachine as tm

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache60m"); os.makedirs(CACHE, exist_ok=True)
UNIVERSE = ("AAPL MSFT NVDA AMZN META GOOGL AVGO TSLA AMD NFLX PLTR COIN MU SMCI UBER CRWD ORCL CRM ADBE INTC "
            "QCOM TXN AMAT LRCX KLAC MRVL ARM PANW SNOW SHOP ABNB DASH NET DDOG ZS MDB TTD ROKU XYZ PYPL "
            "JPM BAC GS MS C WFC V MA XOM CVX COP OXY BA CAT DE GE LLY UNH JNJ PFE").split()
COST = 0.0005
NB = 7

def fetch(sym):
    p = os.path.join(CACHE, sym + ".json")
    if os.path.exists(p) and time.time() - os.path.getmtime(p) < 24 * 3600:
        return open(p, encoding="utf-8").read()
    last = None
    for host in ("query2", "query1"):
        for attempt in (0, 1):
            url = "https://%s.finance.yahoo.com/v8/finance/chart/%s?range=730d&interval=60m" % (host, sym)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": tm.UA, "Accept": "application/json"})
                text = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
                open(p, "w", encoding="utf-8").write(text); time.sleep(0.5)
                return text
            except urllib.error.HTTPError as e:
                last = e.code
                if e.code == 429 and attempt == 0: time.sleep(5); continue
                break
    raise RuntimeError("HTTP %s" % last)

def sessions(sym):
    res = tm.chart_result(fetch(sym), sym)
    q = res["indicators"]["quote"][0]
    days = collections.defaultdict(dict)
    for i, ts in enumerate(res.get("timestamp") or []):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c): continue
        loc = tm.to_eastern(tm.utc_of(ts))
        mins = loc.hour * 60 + loc.minute - 570
        if mins < 0 or mins % 60 or mins >= 390: continue
        days[loc.date().isoformat()][mins // 60] = dict(o=o, h=h, l=l, c=c)
    return {d: [D[i] for i in range(NB)] for d, D in days.items() if len(D) == NB}

# ------------------------------------------------------------------ strategies (hourly)
def mk(side, k, e, s, R):
    risk = (e - s) if side == "long" else (s - e)
    if risk <= e * 0.0005: return None
    return dict(side=side, k=k, entry=e, stop=s, target=e + R * risk if side == "long" else e - R * risk, tR=R)

def orb_long(gate):
    def f(D, pc, m, R):
        if gate and not (m and m["up"] and m["early_up"]): return None
        oh, ol = D[0]["h"], D[0]["l"]
        k = next((i for i in (1, 2) if D[i]["c"] > oh), None)
        return mk("long", k, D[k]["c"], ol, R) if k else None
    return f

def orb_short(gate):
    def f(D, pc, m, R):
        if gate and not (m and not m["up"] and not m["early_up"]): return None
        oh, ol = D[0]["h"], D[0]["l"]
        k = next((i for i in (1, 2) if D[i]["c"] < ol), None)
        return mk("short", k, D[k]["c"], oh, R) if k else None
    return f

def gap_fade_long(D, pc, m, R):
    if pc is None or D[0]["o"] > pc * 0.98: return None
    k = next((i for i in (1, 2, 3) if D[i]["c"] > D[0]["h"]), None)
    return mk("long", k, D[k]["c"], D[0]["l"], R) if k else None

def gap_fade_short(D, pc, m, R):     # mirror: gapped up >=2%, fails below the first-hour low
    if pc is None or D[0]["o"] < pc * 1.02: return None
    k = next((i for i in (1, 2, 3) if D[i]["c"] < D[0]["l"]), None)
    return mk("short", k, D[k]["c"], D[0]["h"], R) if k else None

def trend_day_long(D, pc, m, R):
    if pc is None or not (m and m["up"]): return None
    b = D[0]
    if b["c"] < pc * 1.015 or b["h"] == b["l"] or (b["c"] - b["l"]) / (b["h"] - b["l"]) < 0.8: return None
    return mk("long", 0, b["c"], b["l"], R)

STRATS = {"orb_long_gated": orb_long(True), "orb_long_nogate": orb_long(False),
          "orb_short_gated": orb_short(True), "orb_short_nogate": orb_short(False),
          "gap_fade_long": gap_fade_long, "gap_fade_short": gap_fade_short, "trend_day_long": trend_day_long}
TARGETS = (1.0, 1.5, 2.0, 3.0)

def score(D, s):
    long = s["side"] == "long"; risk = abs(s["entry"] - s["stop"])
    for b in D[s["k"] + 1:]:
        if (b["l"] <= s["stop"]) if long else (b["h"] >= s["stop"]): R = -1.0; break
        if (b["h"] >= s["target"]) if long else (b["l"] <= s["target"]): R = s["tR"]; break
    else:
        cl = D[-1]["c"]; R = ((cl - s["entry"]) if long else (s["entry"] - cl)) / risk
    return R - COST * s["entry"] / risk

def tstat(xs):
    if len(xs) < 3: return None
    sd = statistics.stdev(xs)
    return round(statistics.mean(xs) / (sd / math.sqrt(len(xs))), 2) if sd else None

def quarter(d): return "%s-Q%d" % (d[:4], (int(d[5:7]) - 1) // 3 + 1)

def main():
    Q = sessions("QQQ"); qd = sorted(Q)
    mkt = {}
    for i, d in enumerate(qd):
        if i < 20: continue
        closes = [Q[x][-1]["c"] for x in qd[i - 20:i]]
        mkt[d] = dict(up=closes[-1] > statistics.mean(closes), early_up=Q[d][0]["c"] > closes[-1],
                      day_ret=Q[d][-1]["c"] / closes[-1] - 1)
    print("QQQ: %d full sessions, %s to %s" % (len(qd), qd[0], qd[-1]))
    data = {}
    for s in UNIVERSE:
        try: data[s] = sessions(s)
        except Exception as ex: print("skip", s, ex)
    print("symbols: %d, sessions: %d\n" % (len(data), sum(len(v) for v in data.values())))

    # trades[(strategy, R)] = list of (date, R)
    trades = collections.defaultdict(list)
    for sym, S in data.items():
        ds = sorted(S)
        for i, d in enumerate(ds):
            if d not in mkt or i == 0: continue
            pc = S[ds[i - 1]][-1]["c"]
            for name, f in STRATS.items():
                for R in TARGETS:
                    sig = f(S[d], pc, mkt[d], R)
                    if sig: trades[(name, R)].append((d, score(S[d], sig)))

    quarters = sorted({quarter(d) for d in mkt})
    out = []
    hdr = "%-17s %4s %6s %7s %6s %6s | %s" % ("strategy", "tgt", "trades", "avgR", "days", "t_day", " ".join("%7s" % q[2:] for q in quarters)) + " | up-mkt  dn-mkt  q+"
    out.append(hdr); out.append("-" * len(hdr))
    summary = []
    for (name, R), tr in sorted(trades.items()):
        byday = collections.defaultdict(list)
        for d, r in tr: byday[d].append(r)
        daily = {d: statistics.mean(v) for d, v in byday.items()}
        qavg = {}
        for q in quarters:
            xs = [v for d, v in daily.items() if quarter(d) == q]
            qavg[q] = statistics.mean(xs) if len(xs) >= 5 else None
        up = [v for d, v in daily.items() if mkt[d]["up"]]; dn = [v for d, v in daily.items() if not mkt[d]["up"]]
        qpos = sum(1 for v in qavg.values() if v is not None and v > 0); qn = sum(1 for v in qavg.values() if v is not None)
        t = tstat(list(daily.values()))
        avg = statistics.mean(r for _, r in tr)
        summary.append(dict(strategy=name, target=R, trades=len(tr), avgR=round(avg, 3), days=len(daily), t_day=t,
                            quarters_positive="%d/%d" % (qpos, qn), up=round(statistics.mean(up), 3) if up else None,
                            down=round(statistics.mean(dn), 3) if dn else None,
                            robust=bool(t and t > 3.0 and qn and qpos / qn >= 0.75)))
        out.append("%-17s %4.1f %6d %+7.3f %6d %6s | %s | %+6.3f %+7.3f %d/%d%s" % (
            name, R, len(tr), avg, len(daily), t, " ".join("%+7.3f" % v if v is not None else "      -" for v in qavg.values()),
            statistics.mean(up) if up else 0, statistics.mean(dn) if dn else 0, qpos, qn, "  <-- ROBUST" if summary[-1]["robust"] else ""))
    out.append("")
    out.append("ROBUST = day-clustered t > 3.0 (about 28 variants tested) AND positive in >= 75% of quarters.")
    out.append("avgR/quarter columns: average R per trading day (each day's trades averaged), after 0.05% costs.")
    txt = "\n".join(out); print(txt)
    open(os.path.join(HERE, "long_backtest.txt"), "w").write("Run %s\n%s\n" % (datetime.date.today(), txt))
    json.dump(summary, open(os.path.join(HERE, "long_backtest.json"), "w"), indent=1)

if __name__ == "__main__":
    main()
