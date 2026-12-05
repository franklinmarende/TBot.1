"""Wheel backtest on Alpaca's historical option bars. RESEARCH ONLY: no orders, GET requests only.
Rules and pass bar are pre-registered in WHEEL_PREREG.md (written before the first run).

    python wheel_lab.py --fetch      # download stock + option bars into cache/wheel/ (resumable)
    python wheel_lab.py              # run h=5% and h=15%, write wheel_lab.txt
"""
import datetime, json, math, os, statistics, sys, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, "trader-options"))
sys.path.insert(0, os.path.join(REPO, "trader-autotrade"))
import options_bots as ob  # noqa: E402
import events  # noqa: E402

CACHE = os.path.join(HERE, "cache", "wheel")
SYMS = ["F", "SOFI", "BAC", "INTC", "T", "PFE", "KO", "CSCO", "NU", "HOOD", "UBER", "WFC"]
START, LAST_ENTRY, END = datetime.date(2024, 2, 1), datetime.date(2026, 11, 13), datetime.date(2026, 12, 3)
BUDGET = 100000.0
TRADE = "https://paper-api.alpaca.markets"
DATA = "https://data.alpaca.markets"


def _hdr():
    import autotrade as at                      # read-only data calls with the autopilot's keys
    key, sec = at.env_value("ALPACA_API_KEY"), at.env_value("ALPACA_SECRET_KEY")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec, "Accept": "application/json"}


H = None


def get(url):
    global H
    H = H or _hdr()
    for i in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=H), timeout=60) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(3 * (i + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(3 * (i + 1))
    raise SystemExit("gave up on " + url.split("?")[0])


def cpath(name):
    os.makedirs(CACHE, exist_ok=True)
    return os.path.join(CACHE, name)


def stock_closes():
    p = cpath("stocks.json")
    if os.path.exists(p):
        return json.load(open(p))
    out, token = {s: {} for s in SYMS}, None
    while True:
        q = {"symbols": ",".join(SYMS), "timeframe": "1Day", "start": "2023-12-01", "end": END.isoformat(),
             "adjustment": "raw", "feed": "sip", "limit": 10000}
        if token:
            q["page_token"] = token
        r = get(DATA + "/v2/stocks/bars?" + urllib.parse.urlencode(q))
        for s, bars in (r.get("bars") or {}).items():
            for b in bars:
                out[s][b["t"][:10]] = b["c"]
        token = r.get("next_page_token")
        if not token:
            break
    json.dump(out, open(p, "w"))
    return out


def contracts(sym, kind, closes):
    """Expired + active contracts in a strike band around the price 3 weeks before each expiry."""
    p = cpath("contracts_%s_%s.json" % (sym, kind))
    if os.path.exists(p):
        return json.load(open(p))
    lo, hi = min(closes.values()), max(closes.values())
    band = (lo * 0.6, hi * 1.1) if kind == "put" else (lo * 0.8, hi * 1.6)
    out = []
    for status in ("inactive", "active"):
        token = None
        while True:
            q = {"underlying_symbols": sym, "type": kind, "status": status, "limit": 10000,
                 "expiration_date_gte": (START + datetime.timedelta(days=5)).isoformat(),
                 "expiration_date_lte": (END + datetime.timedelta(days=25)).isoformat(),
                 "strike_price_gte": "%.2f" % band[0], "strike_price_lte": "%.2f" % band[1]}
            if token:
                q["page_token"] = token
            r = get(TRADE + "/v2/options/contracts?" + urllib.parse.urlencode(q))
            out += [{"s": c["symbol"], "exp": c["expiration_date"], "k": float(c["strike_price"])}
                    for c in r.get("option_contracts") or []]
            token = r.get("next_page_token")
            if not token:
                break
    days = sorted(closes)
    keep = []
    for c in {c["s"]: c for c in out}.values():
        exp = datetime.date.fromisoformat(c["exp"])
        ref = [closes[d] for d in days if exp - datetime.timedelta(days=24) <= datetime.date.fromisoformat(d) <= exp]
        if not ref:
            continue
        S = ref[0]
        ok = (0.65 * S <= c["k"] <= 1.02 * S) if kind == "put" else (0.95 * S <= c["k"] <= 1.4 * S)
        if ok:
            keep.append(c)
    json.dump(keep, open(p, "w"))
    return keep


def option_bars(sym, kind, cons):
    p = cpath("bars_%s_%s.json" % (sym, kind))
    have = json.load(open(p)) if os.path.exists(p) else {}
    todo = [c["s"] for c in cons if c["s"] not in have]
    def pull(chunk):
        got, token = {s: {} for s in chunk}, None
        while True:
            q = {"symbols": ",".join(chunk), "timeframe": "1Day", "start": "2024-01-01", "end": END.isoformat(),
                 "limit": 10000}
            if token:
                q["page_token"] = token
            try:
                r = get(DATA + "/v1beta1/options/bars?" + urllib.parse.urlencode(q))
            except urllib.error.HTTPError as e:
                if e.code != 400:
                    raise
                if len(chunk) == 1:              # a contract Alpaca won't serve: record it as empty
                    return got
                half = len(chunk) // 2
                got = pull(chunk[:half])
                got.update(pull(chunk[half:]))
                return got
            for s, bars in (r.get("bars") or {}).items():
                for b in bars:
                    got.setdefault(s, {})[b["t"][:10]] = b["c"]
            token = r.get("next_page_token")
            if not token:
                return got

    for i in range(0, len(todo), 100):
        have.update(pull(todo[i:i + 100]))
        json.dump(have, open(p, "w"))
        print("  %s %s: %d of %d contracts" % (sym, kind, min(i + 100, len(todo)), len(todo)), flush=True)
    return have


def earnings_days(sym):
    p = cpath("earnings_%s.json" % sym)
    if os.path.exists(p):
        return [datetime.date.fromisoformat(d) for d in json.load(open(p))]
    ua = json.load(open(os.path.join(HERE, "..", "trader", "config.json")))["sec_user_agent"]
    e = events.Events(ua, cache_path=cpath("events_tmp.json"))
    t = e.fetch(events.SEC_TICKERS)
    cik = {v["ticker"]: v["cik_str"] for v in t.values()}[sym]
    recent = e.fetch(events.SEC_SUBMISSIONS % int(cik))["filings"]["recent"]
    ds = sorted(events.earnings_dates_from_filings(recent))
    json.dump([d.isoformat() for d in ds], open(p, "w"))
    return ds


def fetch():
    closes = stock_closes()
    for s in SYMS:
        for kind in ("put", "call"):
            cons = contracts(s, kind, closes[s])
            print("%s %s: %d contracts in band" % (s, kind, len(cons)), flush=True)
            option_bars(s, kind, cons)
        earnings_days(s)


# ---------------------------------------------------------------- simulation
def run(h, out):
    closes = stock_closes()
    days = sorted({d for s in SYMS for d in closes[s]})
    days = [d for d in days if START.isoformat() <= d <= END.isoformat()]
    data = {}
    for s in SYMS:
        data[s] = {}
        for kind in ("put", "call"):
            cons = json.load(open(cpath("contracts_%s_%s.json" % (s, kind))))
            bars = json.load(open(cpath("bars_%s_%s.json" % (s, kind))))
            data[s][kind] = (cons, bars)
        data[s]["earn"] = earnings_days(s)
    w = dict(ob.DEFAULTS["wheel"])
    per = BUDGET / len(SYMS)
    sell = lambda c: max(0.01, round(c * (1 - h), 2))
    buy = lambda c: max(c + 0.01, round(c * (1 + h), 2))
    cash = 0.0                                  # realized P&L (premiums, buy-backs, stock gains)
    pos = {}                                    # sym -> dict(kind, opt, k, exp, n, prem, last)
    shares = {}                                 # sym -> dict(n, cost)
    curve, log = [], []
    stats = {"puts": 0, "tp": 0, "stop": 0, "assigned": 0, "calls": 0, "called": 0, "earn_skip": 0, "expired": 0}
    last_px = {}

    def mark():
        v = cash
        for s, p in pos.items():
            v -= p["last"] * 100 * p["n"]
        for s, sh in shares.items():
            v += (last_px.get(s, sh["cost"]) - sh["cost"]) * sh["n"]
        return v

    def secured():
        tot = 0.0
        for s, p in pos.items():
            if p["kind"] == "put":
                tot += p["k"] * 100 * p["n"]
        for s, sh in shares.items():
            tot += sh["cost"] * sh["n"]
        return tot

    for d in days:
        today = datetime.date.fromisoformat(d)
        for s in SYMS:
            if d in closes[s]:
                last_px[s] = closes[s][d]
        # manage open options
        for s in list(pos):
            p = pos[s]
            bars = data[s][p["kind"]][1].get(p["opt"], {})
            if d in bars:
                p["last"] = bars[d]
            exp = datetime.date.fromisoformat(p["exp"])
            if today >= exp:
                S = last_px.get(s)
                if p["kind"] == "put":
                    if S is not None and S < p["k"]:
                        shares[s] = {"n": 100 * p["n"], "cost": p["k"]}
                        stats["assigned"] += 1
                    else:
                        stats["expired"] += 1
                else:
                    if S is not None and S > p["k"]:
                        sh = shares.pop(s)
                        cash += (p["k"] - sh["cost"]) * sh["n"]
                        stats["called"] += 1
                    else:
                        stats["expired"] += 1
                del pos[s]
                continue
            if d in bars:
                cost = buy(bars[d])
                if cost <= p["prem"] * (1 - w["take_profit_pct"] / 100.0):
                    cash -= cost * 100 * p["n"]
                    stats["tp"] += 1
                    del pos[s]
                elif cost >= p["prem"] * w["stop_loss_multiple"]:
                    cash -= cost * 100 * p["n"]
                    stats["stop"] += 1
                    del pos[s]
        # new positions
        if today <= LAST_ENTRY:
            by_sector = {}
            for s, p in pos.items():
                if p["kind"] == "put":
                    sec = ob.sector_of(s, w)
                    by_sector[sec] = by_sector.get(sec, 0) + p["k"] * 100 * p["n"]
            for s, sh in shares.items():
                sec = ob.sector_of(s, w)
                by_sector[sec] = by_sector.get(sec, 0) + sh["cost"] * sh["n"]
            for s in SYMS:
                if s in pos or s not in last_px or d not in closes[s]:
                    continue
                S = last_px[s]
                kind = "call" if s in shares else "put"
                cons, bars = data[s][kind]
                chain = []
                for c in cons:
                    exp = datetime.date.fromisoformat(c["exp"])
                    if not (w["dte_min"] <= (exp - today).days <= w["dte_max"]) or d not in bars.get(c["s"], {}):
                        continue
                    px = bars[c["s"]][d]
                    chain.append({"symbol": c["s"], "bid": sell(px), "ask": buy(px), "strike": c["k"], "exp": exp,
                                  "kind": kind, "oi": 1000, "close": px})
                best = ob.pick(chain, S, w, today, min_strike=shares[s]["cost"] if kind == "call" else None)
                if not best:
                    continue
                if kind == "put":
                    lo = best["exp"] + datetime.timedelta(days=7)
                    if any(today <= e <= lo for e in data[s]["earn"]):
                        stats["earn_skip"] += 1
                        continue
                    one = best["strike"] * 100
                    room = BUDGET - secured()
                    n = ob.put_contracts(one, room, per, w)
                    sec = ob.sector_of(s, w)
                    while n > 0 and by_sector.get(sec, 0) + n * one > BUDGET * w["max_sector_pct"] / 100.0:
                        n -= 1
                    if n < 1:
                        continue
                    by_sector[sec] = by_sector.get(sec, 0) + n * one
                    stats["puts"] += 1
                else:
                    n = shares[s]["n"] // 100
                    stats["calls"] += 1
                cash += best["bid"] * 100 * n
                pos[s] = {"kind": kind, "opt": best["symbol"], "k": best["strike"], "exp": best["exp"].isoformat(),
                          "n": n, "prem": best["bid"], "last": best["close"]}
        curve.append((d, mark(), secured()))
    # benchmark: equal-weight buy and hold
    first = {s: closes[s][min(x for x in closes[s] if x >= days[0])] for s in SYMS}
    bh = []
    for d, _, _ in curve:
        bh.append((d, sum(BUDGET / len(SYMS) * (last_close(closes[s], d) / first[s] - 1) for s in SYMS)))
    res = report(curve, bh, h, stats, out)
    return res


def last_close(series, d):
    keys = [k for k in series if k <= d]
    return series[max(keys)]


def metrics(vals):
    """vals: daily P&L-to-date in dollars on a $100k base -> dict."""
    eq = [BUDGET + v for v in vals]
    rets = [eq[i] / eq[i - 1] - 1 for i in range(1, len(eq))]
    sd = statistics.pstdev(rets) if len(rets) > 2 else 0
    peak, dd = eq[0], 0.0
    for x in eq:
        peak = max(peak, x)
        dd = min(dd, x / peak - 1)
    return {"total": vals[-1] / BUDGET, "sharpe": (statistics.mean(rets) / sd * math.sqrt(252)) if sd else 0.0, "dd": dd}


def report(curve, bh, h, stats, out):
    w_vals = [v for _, v, _ in curve]
    b_vals = [v for _, v in bh]
    mw, mb = metrics(w_vals), metrics(b_vals)
    def half(vals, dates, a, b):
        sel = [(d, v) for d, v in zip(dates, vals) if a <= d <= b]
        return (sel[-1][1] - sel[0][1]) / BUDGET if len(sel) > 1 else 0
    dates = [d for d, _, _ in curve]
    h1 = half(w_vals, dates, "2024-01-01", "2024-12-31")
    h2 = half(w_vals, dates, "2025-01-01", "2026-12-31")
    used = statistics.mean(s for _, _, s in curve)
    ok = mw["total"] > 0 and mw["sharpe"] >= mb["sharpe"] and mw["dd"] >= mb["dd"] and h1 > 0 and h2 > 0
    out.append("=== haircut h = %.0f%%, %s to %s" % (h * 100, dates[0], dates[-1]))
    out.append("  wheel       : total %+6.1f%%  Sharpe %5.2f  max drawdown %6.1f%%  | 2024 %+5.1f%%  2025-26 %+5.1f%%"
               % (mw["total"] * 100, mw["sharpe"], mw["dd"] * 100, h1 * 100, h2 * 100))
    out.append("  buy & hold  : total %+6.1f%%  Sharpe %5.2f  max drawdown %6.1f%%  (equal weight, same 12 stocks)"
               % (mb["total"] * 100, mb["sharpe"], mb["dd"] * 100))
    out.append("  activity    : %s" % ", ".join("%s %d" % kv for kv in stats.items()))
    out.append("  average cash secured $%.0f of $%.0f" % (used, BUDGET))
    out.append("  PRE-REGISTERED VERDICT (binding for h=5%% only): %s" % ("PASS" if ok else "NO PROVEN EDGE"))
    return ok


def main():
    if "--fetch" in sys.argv:
        fetch()
        return
    out = ["Wheel backtest, Alpaca option bars. Rules: WHEEL_PREREG.md.", ""]
    for h in (0.05, 0.15):
        run(h, out)
        out.append("")
    txt = "\n".join(out)
    open(os.path.join(HERE, "wheel_lab.txt"), "w", encoding="utf-8").write(txt + "\n")
    print(txt)


if __name__ == "__main__":
    main()
