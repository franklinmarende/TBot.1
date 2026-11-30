"""Forward (paper-only) test of ORB rule v3 vs the old rule. NEVER places orders.

  morning  (run ~10:35 ET): records the v3 signals visible by then, using completed bars only
  close    (run ~16:15 ET): scores today's signals for both rules, appends to ledger.csv, prints running totals

Rule v3 (from the 2026-11-19 walk-forward study):
  - 15-min opening range; entry = first 5-min bar CLOSING above the range high, bar must close by 10:30 ET
  - stop = opening-range low; target = 1.5R; flat by 15:55 ET
  - market gate: QQQ's prior close above its 20-day average AND QQQ's 9:45 close above its prior close
Baseline (old): 15-min range, stop = range midpoint, target 2R, entries until 15:30, no gate.
Costs: 0.05% of entry, round trip, deducted from every trade's R.
"""
import sys, os, json, csv, statistics, datetime, time
sys.path.insert(0, r"C:\Users\frank\.claude\skills\trader-timemachine")
import timemachine as tm

HERE = os.path.dirname(os.path.abspath(__file__))
SYMS = "TSLA,NVDA,AMD,AAPL,META,AMZN,MSFT,PLTR,GOOGL,AVGO,NFLX,COIN,MU,SMCI,UBER,CRWD".split(",")
COST = 0.0005
FLAT = 76                      # the 15:50 bar closes at 15:55
RULES = {
    "v3":   dict(or_n=3, stop="low", tr=1.5, cut=11, gate=True),   # bar index 11 closes at 10:30
    "base": dict(or_n=3, stop="mid", tr=2.0, cut=71, gate=False),  # bar 71 closes at 15:30
}

def log(msg):
    print(msg)
    with open(os.path.join(HERE, "forward_test.log"), "a", encoding="utf-8") as f:
        f.write("%s  %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), msg))

def sessions(sym, now):
    text = tm.fetch_chart(sym); time.sleep(0.4)
    _, bars, _ = tm.parse_bars(tm.chart_result(text, sym), now)
    return tm.split_sessions(bars)          # {date: {slot: bar}}

def gate_ok(q, today):
    prior = [d for d in sorted(q) if d < today and len(q[d]) == 78]
    if len(prior) < 20 or 2 not in q.get(today, {}):
        return None, "not enough QQQ data"
    closes = [q[d][77]["c"] for d in prior]
    ma = statistics.mean(closes[-20:])
    ok = closes[-1] > ma and q[today][2]["c"] > closes[-1]
    return ok, "QQQ prior close %.2f vs 20d avg %.2f; 9:45 close %.2f" % (closes[-1], ma, q[today][2]["c"])

def signal(D, r):
    n = r["or_n"]
    if any(i not in D for i in range(n)):
        return None
    oh = max(D[i]["h"] for i in range(n)); ol = min(D[i]["l"] for i in range(n))
    k = next((i for i in range(n, r["cut"] + 1) if i in D and D[i]["c"] > oh), None)
    if k is None:
        return None
    e = D[k]["c"]; s = (oh + ol) / 2 if r["stop"] == "mid" else ol
    risk = e - s
    if risk <= e * 0.0005:
        return None
    return dict(bar=k, time=tm.clock12(570 + 5 * (k + 1)), entry=round(e, 2), stop=round(s, 2),
                target=round(e + r["tr"] * risk, 2), risk=risk)

def score(D, sig, r):
    for i in range(sig["bar"] + 1, FLAT + 1):
        b = D.get(i)
        if b is None: continue
        if b["l"] <= sig["stop"]: R, how = -1.0, "stop"; break
        if b["h"] >= sig["target"]: R, how = r["tr"], "target"; break
    else:
        R, how = (D[max(k for k in D if k <= FLAT)]["c"] - sig["entry"]) / sig["risk"], "flat"
    return round(R - COST * sig["entry"] / sig["risk"], 3), how

def main(mode, day=None):
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    ny = tm.to_eastern(now); today = day or ny.date().isoformat()
    if day: ny = datetime.datetime.fromisoformat(day + " 16:15")
    if ny.weekday() >= 5:
        log("%s %s: weekend, nothing to do" % (mode, today)); return
    q = sessions("QQQ", now)
    if today not in q:
        log("%s %s: no session today (holiday?)" % (mode, today)); return
    if mode == "close" and len(q[today]) < 78:
        log("close %s: session not finished yet (%d of 78 bars), nothing scored" % (today, len(q[today]))); return
    gok, why = gate_ok(q, today)
    day_file = os.path.join(HERE, today + ".json")
    doc = json.load(open(day_file)) if os.path.exists(day_file) else {"date": today}
    doc["gate"] = {"open": gok, "why": why}
    rows = []
    for sym in SYMS:
        try:
            D = sessions(sym, now).get(today, {})
        except Exception as ex:
            log("  %s fetch failed: %s" % (sym, ex)); continue
        for name, r in RULES.items():
            if mode == "morning" and name != "v3": continue
            sig = signal(D, r)
            if not sig: continue
            gated = r["gate"] and not gok
            if mode == "morning":
                doc.setdefault("morning_signals", []).append(dict(symbol=sym, gated_out=gated, recorded_at=ny.strftime("%H:%M"),
                                                                  **{k: v for k, v in sig.items() if k != "risk"}))
            else:
                if len(D) < FLAT + 1: continue
                R, how = score(D, sig, r)
                rows.append(dict(date=today, rule=name, symbol=sym, time=sig["time"], entry=sig["entry"], stop=sig["stop"],
                                 target=sig["target"], outcome=how, R=R, taken=not gated))
    if mode == "morning":
        sig = doc.get("morning_signals", [])
        log("morning %s ET %s: gate %s (%s); %d v3 signals: %s" % (today, ny.strftime("%H:%M"), "OPEN" if gok else "CLOSED", why, len(sig),
            ", ".join("%s %s@%s%s" % (s["symbol"], s["time"], s["entry"], " (gated out)" if s["gated_out"] else "") for s in sig) or "none"))
    else:
        doc["results"] = rows
        led = os.path.join(HERE, "ledger.csv"); new = not os.path.exists(led) or os.path.getsize(led) == 0
        with open(led, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["date"])
            if new and rows: w.writeheader()
            for x in rows: w.writerow(x)
        all_rows = list(csv.DictReader(open(led))) if os.path.exists(led) else []
        def tot(rule):
            Rs = [float(x["R"]) for x in all_rows if x.get("rule") == rule and x.get("taken") == "True"]
            return "%d trades, total %+.2fR, avg %s" % (len(Rs), sum(Rs), ("%+.3fR" % (sum(Rs) / len(Rs))) if Rs else "n/a")
        today_v3 = [x for x in rows if x["rule"] == "v3" and x["taken"]]
        log("close %s: gate %s; v3 today %d trades %+.2fR | running v3: %s | running baseline: %s" % (
            today, "OPEN" if gok else "CLOSED", len(today_v3), sum(x["R"] for x in today_v3), tot("v3"), tot("base")))
    json.dump(doc, open(day_file, "w"), indent=1)

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "close", sys.argv[2] if len(sys.argv) > 2 else None)
