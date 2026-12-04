"""Crypto lab: the autopilot's ORB rules on Alpaca crypto 5-minute bars. RESEARCH ONLY.

Crypto trades 24/7, so "the open" has to be chosen. Anchors tested (all times UTC unless noted):
  us     the stock rules exactly: range 9:30-9:45 New York, entries until 10:30, flat 15:55 New York
  utc0   range 00:00-00:15 UTC, entries until 01:00, flat 23:55
  london range 08:00-08:15 UTC, entries until 09:00, flat 16:00 UTC
Entry on the first 5-minute close above the range high in the window, stop at the range low
(or-low) or midpoint, target 1R / 1.5R / 2R, stop checked before target on every bar.
Costs per round trip: 0.50% (taker both ways, Alpaca tier 1), 0.30% (maker both ways),
0.05% (the stock lab's figure, for comparison only).

    python crypto_lab.py --fetch     # download / update the bars (public data, no keys needed)
    python crypto_lab.py             # writes crypto_lab.txt
"""
import collections, datetime, json, math, os, statistics, sys, time, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache", "crypto5m")
URL = "https://data.alpaca.markets/v1beta3/crypto/us/bars"
SYMBOLS = ["BTC/USD", "ETH/USD", "SOL/USD", "DOGE/USD", "LTC/USD", "AVAX/USD", "LINK/USD", "XRP/USD"]
SPLIT = "2025-06-30"


def fetch(sym, start, end):
    out, token = [], None
    while True:
        q = {"symbols": sym, "timeframe": "5Min", "start": start + "T00:00:00Z", "end": end + "T23:59:59Z",
             "limit": 10000}
        if token:
            q["page_token"] = token
        for i in range(5):
            try:
                with urllib.request.urlopen(URL + "?" + urllib.parse.urlencode(q), timeout=60) as r:
                    data = json.loads(r.read())
                break
            except Exception:
                time.sleep(3 * (i + 1))
        else:
            raise SystemExit("crypto data: gave up")
        out += [[b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]] for b in (data.get("bars") or {}).get(sym, [])]
        token = data.get("next_page_token")
        if not token:
            return out


def path(sym):
    return os.path.join(CACHE, sym.replace("/", "_") + ".json")


def update(start="2024-01-01", end=None):
    end = end or (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    os.makedirs(CACHE, exist_ok=True)
    for s in SYMBOLS:
        have = json.load(open(path(s))) if os.path.exists(path(s)) else []
        frm = start
        if have:
            frm = (datetime.date.fromisoformat(have[-1][0][:10]) + datetime.timedelta(days=1)).isoformat()
        if frm <= end:
            have += fetch(s, frm, end)
            json.dump(have, open(path(s), "w"))
        print("%-9s %d bars, %s .. %s" % (s, len(have), have[0][0][:10] if have else "-", have[-1][0][:10] if have else "-"),
              flush=True)


def _nth_sunday(year, month, n):
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(6 - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def ny_offset(d):
    return 4 if _nth_sunday(d.year, 3, 2) <= d < _nth_sunday(d.year, 11, 1) else 5


def days_for(sym, anchor):
    """-> [(day, bars[0..]) ] where bar 0 starts at the anchor and runs to the flat bar."""
    raw = json.load(open(path(sym)))
    by = {}
    for t, o, h, l, c, v in raw:
        by[t[:16]] = {"o": o, "h": h, "l": l, "c": c, "v": v}
    first = datetime.date.fromisoformat(raw[0][0][:10])
    last = datetime.date.fromisoformat(raw[-1][0][:10])
    out, d = [], first
    while d <= last:
        if anchor == "us":
            if d.weekday() < 5:
                start = datetime.datetime(d.year, d.month, d.day, 9, 30) + datetime.timedelta(hours=ny_offset(d))
                n_bars = 78
            else:
                d += datetime.timedelta(days=1)
                continue
        elif anchor == "utc0":
            start, n_bars = datetime.datetime(d.year, d.month, d.day, 0, 0), 288
        else:
            start, n_bars = datetime.datetime(d.year, d.month, d.day, 8, 0), 96
        bars = []
        for i in range(n_bars):
            k = (start + datetime.timedelta(minutes=5 * i)).strftime("%Y-%m-%dT%H:%M")
            bars.append(by.get(k))
        if all(bars[:3]) and sum(1 for b in bars if b) >= 0.9 * n_bars:
            out.append((d.isoformat(), bars))
        d += datetime.timedelta(days=1)
    return out


WINDOW = {"us": 12, "utc0": 12, "london": 12}      # entry bar must close by anchor + 60 min


def trades_for(sym, anchor):
    res = []
    for d, bars in days_for(sym, anchor):
        orh = max(b["h"] for b in bars[:3])
        orl = min(b["l"] for b in bars[:3])
        k = next((i for i in range(3, WINDOW[anchor]) if bars[i] and bars[i]["c"] > orh), None)
        if k is None:
            continue
        entry = bars[k]["c"]
        last = max(i for i, b in enumerate(bars[:-1]) if b)     # the bar before the final one = "flat"
        rec = {"d": d, "sym": sym, "slot": k, "R": {}, "risk_pct": None}
        for sname, stop in (("or-low", orl), ("or-mid", (orh + orl) / 2)):
            risk = entry - stop
            if risk <= entry * 0.0005:
                continue
            if sname == "or-low":
                rec["risk_pct"] = 100 * risk / entry
            for m in (1, 1.5, 2):
                tgt = entry + m * risk
                px = None
                for j in range(k + 1, last + 1):
                    b = bars[j]
                    if not b:
                        continue
                    if b["l"] <= stop:
                        px = min(b["o"], stop)
                        break
                    if b["h"] >= tgt:
                        px = tgt
                        break
                if px is None:
                    px = bars[last]["c"]
                gross = (px - entry) / risk
                for cname, cost in (("taker", 0.005), ("maker", 0.003), ("stock", 0.0005)):
                    rec["R"]["%s/%sR/%s" % (sname, m, cname)] = gross - cost * entry / risk
        if rec["R"]:
            res.append(rec)
    return res


def stats(rows):
    if not rows:
        return None
    rs = [r for _, r in rows]
    g = collections.defaultdict(list)
    for d, r in rows:
        g[d].append(r)
    dm = [sum(v) / len(v) for v in g.values()]
    t = statistics.mean(dm) / (statistics.stdev(dm) / math.sqrt(len(dm))) if len(dm) > 2 and statistics.stdev(dm) else 0
    w, l = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    return len(rs), statistics.mean(rs), sum(1 for r in rs if r > 0) / len(rs), (w / l if l else float("inf")), t


def fmt(label, rows):
    s = stats(rows)
    if not s:
        return "%-34s %5d" % (label, 0)
    return "%-34s %5d %+7.3f %4.0f%% %5.2f %+6.2f" % (label, s[0], s[1], s[2] * 100, s[3], s[4])


def main():
    if "--fetch" in sys.argv:
        update()
        return
    out = ["Crypto lab: the autopilot's ORB rules on Alpaca crypto 5-minute bars, %s." % ", ".join(SYMBOLS),
           "Discovery <= %s < holdout. Costs per round trip: taker 0.50%%, maker 0.30%%, stock 0.05%% (reference)." % SPLIT,
           ""]
    head = "%-34s %5s %7s %5s %5s %6s" % ("", "n", "avg R", "win", "PF", "t/day")
    for anchor in ("us", "utc0", "london"):
        T = []
        for s in SYMBOLS:
            if os.path.exists(path(s)):
                T += trades_for(s, anchor)
        if not T:
            continue
        rp = [t["risk_pct"] for t in T if t["risk_pct"]]
        out.append("ANCHOR %s: %d entries; stop distance (or-low) median %.2f%% of price, so 0.50%% costs = %.2fR"
                   % (anchor, len(T), statistics.median(rp), 0.5 / statistics.median(rp)))
        out.append(head)
        for plan in ("or-low/1R", "or-low/1.5R", "or-low/2R", "or-mid/1.5R"):
            for cost in ("stock", "maker", "taker"):
                key = "%s/%s" % (plan, cost)
                a = [(t["d"], t["R"][key]) for t in T if key in t["R"] and t["d"] <= SPLIT]
                b = [(t["d"], t["R"][key]) for t in T if key in t["R"] and t["d"] > SPLIT]
                out.append(fmt(key + "  disc", a))
                out.append(fmt(key + "  hold", b))
        out.append("  by symbol (or-low/1.5R, taker, all years):")
        for s in SYMBOLS:
            rows = [(t["d"], t["R"]["or-low/1.5R/taker"]) for t in T if t["sym"] == s and "or-low/1.5R/taker" in t["R"]]
            out.append("  " + fmt(s, rows))
        out.append("")
    txt = "\n".join(out)
    open(os.path.join(HERE, "crypto_lab.txt"), "w", encoding="utf-8").write(txt + "\n")
    print(txt)


if __name__ == "__main__":
    main()
