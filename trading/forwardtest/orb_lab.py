"""ORB lab: the autopilot's own rules, replayed on ~3 years of Alpaca 5-minute bars. RESEARCH ONLY.

What it replays (the bot as configured on 2026-12-03):
  - opening range = the 9:30, 9:35 and 9:40 bars (15 minutes)
  - entry on the FIRST 5-minute bar that closes above the range high, if that bar closes between
    9:50 and 10:30 ET (no_entries_after), at that bar's close
  - skip if the stock is already 15% or more from yesterday's close (skip_if_moved_pct)
  - stop at the range low (or-low) or its midpoint (or-mid); target 1R / 1.5R / 2R
  - flat at the close of the 15:50 bar (the bot sells at 15:55)
  - 0.05% round-trip costs come off every R
The stop is checked before the target on every bar (the worse case when both are touched), and a
bar that opens through the stop fills at its open.

Then it tries exits (break-even after +1R, trailing, MACD, no target) and entry filters (day move,
gap, relative volume, range width, QQQ trend, the time machine's past-R gate), each one on two
halves of the data: a DISCOVERY half and a later HOLDOUT half. A change only counts if it helps
in both halves.

    python alpaca_bars.py --config     # download / update the bars first
    python orb_lab.py                  # writes orb_lab.txt and cache/orb_lab_trades.json
"""
import collections, datetime, json, math, os, statistics, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import alpaca_bars  # noqa: E402

COST = 0.0005                     # round trip, as a fraction of the entry price
SPLIT = "2025-06-30"              # discovery <= SPLIT < holdout
N_RANGE = 3                       # 15-minute opening range
LAST_ENTRY_SLOT = 11              # bar starting 10:25 closes 10:30
FLAT_SLOT = 76                    # bar starting 15:50 closes 15:55
MOVED_PCT = 15.0
MAX_LOSS, MAX_ORDER = 50.0, 1500.0


# ---------------------------------------------------------------- data

def _nth_sunday(year, month, n):
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(6 - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def utc_to_et(ts):
    t = datetime.datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")
    dst = _nth_sunday(t.year, 3, 2) <= t.date() < _nth_sunday(t.year, 11, 1)
    return t - datetime.timedelta(hours=4 if dst else 5)


def sessions(symbol):
    """-> ordered [(date_iso, [78 bars or None])], bar = dict(o,h,l,c,v). Regular hours only."""
    days = collections.OrderedDict()
    for ts, o, h, l, c, v in alpaca_bars.load(symbol):
        et = utc_to_et(ts)
        m = et.hour * 60 + et.minute - 570
        if m < 0 or m >= 390 or m % 5:
            continue
        d = et.date().isoformat()
        if d not in days:
            days[d] = [None] * 78
        days[d][m // 5] = {"o": o, "h": h, "l": l, "c": c, "v": v}
    # keep sessions with a complete opening range and most of the morning
    return [(d, b) for d, b in days.items()
            if all(b[i] for i in range(N_RANGE)) and sum(1 for x in b[:24] if x) >= 20]


def ema(xs, n):
    k, e, out = 2 / (n + 1), None, []
    for x in xs:
        e = x if e is None else x * k + e * (1 - k)
        out.append(e)
    return out


# ---------------------------------------------------------------- one trade

def exit_trade(bars, k, entry, stop, target, mode, macd=None):
    """Walk bars after k. mode: 'bracket', 'none', 'be', 'trail', 'macd'. -> (exit_px, how)."""
    risk = entry - stop
    moved = False
    last = max(i for i, b in enumerate(bars[:FLAT_SLOT + 1]) if b)
    for j in range(k + 1, last + 1):
        b = bars[j]
        if not b:
            continue
        if b["l"] <= stop:
            return min(b["o"], stop), ("stop" if not moved else "trail stop")
        if target is not None and b["h"] >= target and mode in ("bracket", "be", "trail"):
            return target, "target"
        if mode == "macd" and macd is not None and macd[j] is not None:
            if macd[j] <= 0 and (b["c"] >= entry + 2 * risk or b["c"] <= entry):
                return b["c"], "macd"
        if mode in ("be", "trail") and (moved or b["h"] >= entry + risk):
            moved = True
            if mode == "be":
                stop = max(stop, entry)
            else:
                stop = max(stop, entry, b["l"])
    return bars[last]["c"], "close"


def tm_history_R(bars, target_r=1.5):
    """One session the way timemachine.py's history_replay scores it: or-low stop, 1.5R target,
    entry on the first close above the range at ANY time up to the flat bar, no costs."""
    if not all(bars[i] for i in range(N_RANGE)):
        return None
    oh = max(bars[i]["h"] for i in range(N_RANGE))
    ol = min(bars[i]["l"] for i in range(N_RANGE))
    last = max(i for i, b in enumerate(bars[:FLAT_SLOT + 1]) if b)
    k = next((i for i in range(N_RANGE, last + 1) if bars[i] and bars[i]["c"] > oh), None)
    if k is None or k >= last:
        return None
    e = bars[k]["c"]
    risk = e - ol
    if risk <= 0:
        return None
    t = e + target_r * risk
    for b in bars[k + 1:last + 1]:
        if not b:
            continue
        if b["l"] <= ol:
            return -1.0
        if b["h"] >= t:
            return target_r
    return (bars[last]["c"] - e) / risk


# ---------------------------------------------------------------- trades with features

def build(symbols):
    qqq = dict(sessions("QQQ"))
    trades = []
    for sym in symbols:
        S = sessions(sym)
        if not S:
            print("no data for", sym)
            continue
        # continuous MACD(13,21) over regular-hours closes, indexed per (day, slot)
        flat, where = [], {}
        for d, bars in S:
            for i, b in enumerate(bars):
                if b:
                    where[(d, i)] = len(flat)
                    flat.append(b["c"])
        f, s = ema(flat, 13), ema(flat, 21)
        mline = [a - b for a, b in zip(f, s)]
        # daily highs/lows/closes for ATR, gap, prior-day high
        daily = []
        for d, bars in S:
            xs = [b for b in bars if b]
            daily.append({"d": d, "o": xs[0]["o"], "h": max(b["h"] for b in xs),
                          "l": min(b["l"] for b in xs), "c": xs[-1]["c"],
                          "or_v": sum(bars[i]["v"] for i in range(N_RANGE))})
        hist_R = [tm_history_R(bars) for _, bars in S]
        for n, (d, bars) in enumerate(S):
            if n < 20:
                continue
            past = [r for r in hist_R[max(0, n - 60):n] if r is not None]
            prev = daily[n - 1]
            trs = [max(x["h"], y["c"]) - min(x["l"], y["c"]) for x, y in zip(daily[n - 14:n], daily[n - 15:n - 1])]
            atr = sum(trs) / len(trs)
            orh = max(bars[i]["h"] for i in range(N_RANGE))
            orl = min(bars[i]["l"] for i in range(N_RANGE))
            k = next((i for i in range(N_RANGE, LAST_ENTRY_SLOT + 1) if bars[i] and bars[i]["c"] > orh), None)
            if k is None:
                # the first close above the range came after 10:30 (or never): no trade, like the bot
                continue
            entry = bars[k]["c"]
            if abs(entry / prev["c"] - 1) * 100 >= MOVED_PCT:
                continue
            macd = [None] * 78
            for i in range(78):
                if (d, i) in where:
                    macd[i] = mline[where[(d, i)]]
            q = qqq.get(d)
            q_up = None
            if q and q[k] and all(q[i] for i in range(N_RANGE)):
                q_up = q[k]["c"] > q[0]["o"]
            t = {"sym": sym, "d": d, "slot": k, "entry": entry, "orh": orh, "orl": orl,
                 "day_chg": (entry / prev["c"] - 1) * 100, "gap": (bars[0]["o"] / prev["c"] - 1) * 100,
                 "rvol": daily[n]["or_v"] / (sum(x["or_v"] for x in daily[n - 20:n]) / 20),
                 "width_atr": (orh - orl) / atr if atr else None,
                 "above_pdh": entry > prev["h"], "qqq_up": q_up, "R": {}, "how": {},
                 "tm_n": len(past), "tm_R": (sum(past) / len(past)) if past else None}
            for stop_rule in ("or-low", "or-mid"):
                stop = orl if stop_rule == "or-low" else (orh + orl) / 2
                risk = entry - stop
                if risk <= entry * 0.001:          # tighter than ~the spread: exit.py refuses it
                    continue
                cost_R = COST * entry / risk
                variants = [("%s/%sR" % (stop_rule, m), "bracket", m) for m in (1, 1.5, 2, 3)]
                variants += [("%s/close" % stop_rule, "none", None),
                             ("%s/2R+be" % stop_rule, "be", 2), ("%s/3R+be" % stop_rule, "be", 3),
                             ("%s/trail" % stop_rule, "trail", None),
                             ("%s/macd" % stop_rule, "macd", None)]
                for name, mode, m in variants:
                    target = entry + m * risk if m else None
                    px, how = exit_trade(bars, k, entry, stop, target, mode, macd)
                    t["R"][name] = (px - entry) / risk - cost_R
                    t["how"][name] = how
                if stop_rule == "or-low":
                    sh = min(int(MAX_LOSS // risk), int(MAX_ORDER // entry))
                    t["shares"], t["risk_usd"] = sh, sh * risk
            if t["R"]:
                trades.append(t)
    trades.sort(key=lambda t: (t["d"], t["slot"], t["sym"]))
    add_past_R(trades, "or-low/1.5R")
    # breadth: how many of the symbols had broken out by this trade's bar (known in real time)
    byd = collections.defaultdict(list)
    for t in trades:
        byd[t["d"]].append(t)
    for ts in byd.values():
        for t in ts:
            t["breadth"] = sum(1 for x in ts if x["slot"] <= t["slot"])
    return trades


def bot_days(trades, keep, plan, cap=6):
    """What the bot would actually take: per day, the first `cap` trades in entry order that pass
    `keep`. -> [(day, R, dollars at today's sizing)]."""
    byd = collections.defaultdict(list)
    for t in trades:
        if plan in t["R"] and keep(t):
            byd[t["d"]].append(t)
    out = []
    for d in sorted(byd):
        for t in sorted(byd[d], key=lambda t: (t["slot"], t["sym"]))[:cap]:
            out.append((d, t["R"][plan], t["R"][plan] * t.get("risk_usd", 0.0)))
    return out


def bot_row(label, rows):
    if not rows:
        return "%-44s %6d" % (label, 0)
    r_day, usd_day = collections.defaultdict(float), collections.defaultdict(float)
    for d, r, u in rows:
        r_day[d] += r
        usd_day[d] += u
    dr = list(r_day.values())
    t = st_t(dr)
    return "%-44s %6d %+7.3f %+7.3f %+6.2f %+8.2f %+9.0f" % (
        label, len(rows), statistics.mean(r for _, r, _ in rows), statistics.mean(dr), t,
        statistics.mean(usd_day.values()), sum(usd_day.values()))


def st_t(xs):
    if len(xs) < 3 or statistics.stdev(xs) == 0:
        return 0.0
    return statistics.mean(xs) / (statistics.stdev(xs) / math.sqrt(len(xs)))


def add_past_R(trades, plan, lookback=60):
    """The time machine's history gate, approximated: this symbol's average R with `plan` over its
    trades in the previous `lookback` sessions (only data the bot could have seen that morning)."""
    by_sym = collections.defaultdict(list)
    all_days = sorted({t["d"] for t in trades})
    pos = {d: i for i, d in enumerate(all_days)}
    for t in trades:
        hist = [x for x in by_sym[t["sym"]] if pos[t["d"]] - pos[x["d"]] <= lookback]
        rs = [x["R"][plan] for x in hist if plan in x["R"]]
        t["past_n"], t["past_R"] = len(rs), (sum(rs) / len(rs) if rs else None)
        by_sym[t["sym"]].append(t)


# ---------------------------------------------------------------- stats

def stats(rows):
    """rows: [(day, R)] -> dict."""
    if not rows:
        return {"n": 0}
    rs = [r for _, r in rows]
    by_day = collections.defaultdict(list)
    for d, r in rows:
        by_day[d].append(r)
    daily = [sum(v) / len(v) for v in by_day.values()]
    t = (statistics.mean(daily) / (statistics.stdev(daily) / math.sqrt(len(daily)))
         if len(daily) > 2 and statistics.stdev(daily) > 0 else 0.0)
    wins, losses = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    eq = peak = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    q = collections.defaultdict(list)
    for d, r in rows:
        q[d[:4] + "Q" + str((int(d[5:7]) - 1) // 3 + 1)].append(r)
    qpos = sum(1 for v in q.values() if sum(v) > 0) / len(q)
    return {"n": len(rs), "avg": statistics.mean(rs), "win": sum(1 for r in rs if r > 0) / len(rs),
            "pf": wins / losses if losses else float("inf"), "t": t, "dd": dd, "total": sum(rs),
            "qpos": qpos}


def row(label, rows):
    s = stats(rows)
    if not s["n"]:
        return "%-44s %6d" % (label, 0)
    return "%-44s %6d %+7.3f %5.0f%% %5.2f %+6.2f %7.1f %4.0f%%" % (
        label, s["n"], s["avg"], s["win"] * 100, s["pf"], s["t"], s["dd"], s["qpos"] * 100)


HEAD = "%-44s %6s %7s %6s %5s %6s %7s %5s" % ("", "trades", "avg R", "win", "PF", "t/day", "maxDD", "Q+")


def halves(trades, plan, keep=lambda t: True):
    a = [(t["d"], t["R"][plan]) for t in trades if plan in t["R"] and keep(t) and t["d"] <= SPLIT]
    b = [(t["d"], t["R"][plan]) for t in trades if plan in t["R"] and keep(t) and t["d"] > SPLIT]
    return a, b


def report(trades):
    out = []
    p = out.append
    first, last = trades[0]["d"], trades[-1]["d"]
    syms = sorted({t["sym"] for t in trades})
    p("ORB lab: the autopilot's rules on Alpaca 5-minute bars (SIP), %s to %s, %d symbols." % (first, last, len(syms)))
    p("Discovery = up to %s, holdout = after it. 0.05%% round-trip costs included. "
      "t/day averages each day's trades first." % SPLIT)
    p("Q+ = share of calendar quarters with a positive total.")
    p("")
    p("1. EXITS (every trade the bot's entry rule takes)")
    p(HEAD)
    plans = sorted({k for t in trades for k in t["R"]})
    for plan in plans:
        a, b = halves(trades, plan)
        p(row(plan + "  [all]", a + b))
        p(row("    discovery", a))
        p(row("    holdout", b))
    p("")
    base = "or-low/1.5R"
    p("2. ENTRY FILTERS on %s (the bot's default plan)" % base)
    p(HEAD)
    filters = [
        ("no filter", lambda t: True),
        ("day move >= +2% at entry", lambda t: t["day_chg"] >= 2),
        ("day move >= +4% at entry", lambda t: t["day_chg"] >= 4),
        ("day move < +2% at entry", lambda t: t["day_chg"] < 2),
        ("gap up >= 1%", lambda t: t["gap"] >= 1),
        ("gap between -1% and +1%", lambda t: -1 < t["gap"] < 1),
        ("gap down <= -1%", lambda t: t["gap"] <= -1),
        ("opening volume >= 1.5x its 20-day avg", lambda t: t["rvol"] >= 1.5),
        ("opening volume < 1x its 20-day avg", lambda t: t["rvol"] < 1),
        ("range narrow: < 0.25 ATR", lambda t: t["width_atr"] is not None and t["width_atr"] < 0.25),
        ("range 0.25-0.5 ATR", lambda t: t["width_atr"] is not None and 0.25 <= t["width_atr"] < 0.5),
        ("range wide: >= 0.5 ATR", lambda t: t["width_atr"] is not None and t["width_atr"] >= 0.5),
        ("QQQ above its open at entry", lambda t: t["qqq_up"] is True),
        ("QQQ below its open at entry", lambda t: t["qqq_up"] is False),
        ("entry above yesterday's high", lambda t: t["above_pdh"]),
        ("entry below yesterday's high", lambda t: not t["above_pdh"]),
        ("breakout by 10:00", lambda t: t["slot"] <= 5),
        ("breakout 10:00-10:30", lambda t: t["slot"] > 5),
        ("TM past R >= -0.10 (today's gate passes)", lambda t: t["tm_n"] >= 20 and t["tm_R"] >= -0.10),
        ("TM past R < -0.10 (today's gate skips)", lambda t: t["tm_n"] >= 20 and t["tm_R"] < -0.10),
        ("TM past R >= 0", lambda t: t["tm_n"] >= 20 and t["tm_R"] >= 0),
        ("TM past R >= +0.10", lambda t: t["tm_n"] >= 20 and t["tm_R"] >= 0.10),
        ("own past trades R >= 0 (60 sessions)", lambda t: t["past_R"] is not None and t["past_R"] >= 0),
        ("own past trades R < 0 (60 sessions)", lambda t: t["past_R"] is not None and t["past_R"] < 0),
    ]
    for name, f in filters:
        a, b = halves(trades, base, f)
        p(row(name + "  [all]", a + b))
        p(row("    discovery", a))
        p(row("    holdout", b))
    p("")
    p("3. BY SYMBOL (%s, all years)" % base)
    p(HEAD)
    for s in syms:
        a, b = halves(trades, base, lambda t, s=s: t["sym"] == s)
        p(row(s, a + b))
    p("")
    p("4. BY YEAR (%s)" % base)
    p(HEAD)
    for y in sorted({t["d"][:4] for t in trades}):
        a, b = halves(trades, base, lambda t, y=y: t["d"][:4] == y)
        p(row(y, a + b))
    p("")
    sized = [t for t in trades if "risk_usd" in t]
    if sized:
        cap = sum(1 for t in sized if t["shares"] * t["entry"] > 0 and int(MAX_LOSS // (t["entry"] - t["orl"])) > t["shares"])
        avg_risk = statistics.mean(t["risk_usd"] for t in sized)
        p("5. SIZING with today's limits ($%.0f max loss, $%.0f max order): the $%.0f order cap decides "
          "the size in %d of %d trades (%.0f%%); average dollars at risk %.2f, not $%.0f."
          % (MAX_LOSS, MAX_ORDER, MAX_ORDER, cap, len(sized), 100 * cap / len(sized), avg_risk, MAX_LOSS))
    p("")
    p("6. WHAT THE BOT WOULD TAKE: the first 6 trades a day in entry order, dollars at today's sizing")
    p("%-44s %6s %7s %7s %6s %8s %9s" % ("", "trades", "R/trd", "R/day", "t/day", "$/day", "$ total"))
    cands = [
        ("today's rules, or-low/1.5R", lambda t: True, "or-low/1.5R"),
        ("today's rules, or-mid/1.5R", lambda t: True, "or-mid/1.5R"),
        ("breakout after 10:00", lambda t: t["slot"] > 5, "or-low/1.5R"),
        ("4+ of the 20 broke out by then", lambda t: t["breadth"] >= 4, "or-low/1.5R"),
        ("4+ broke out AND after 10:00", lambda t: t["breadth"] >= 4 and t["slot"] > 5, "or-low/1.5R"),
        ("QQQ above its open", lambda t: t["qqq_up"] is True, "or-low/1.5R"),
        ("day move >= +4%", lambda t: t["day_chg"] >= 4, "or-low/1.5R"),
        ("TM past R >= -0.10 (today's gate)", lambda t: t["tm_n"] >= 20 and t["tm_R"] >= -0.10, "or-low/1.5R"),
    ]
    for name, f, plan in cands:
        rows = bot_days(trades, f, plan)
        p(bot_row(name + "  [all]", rows))
        p(bot_row("    discovery", [x for x in rows if x[0] <= SPLIT]))
        p(bot_row("    holdout", [x for x in rows if x[0] > SPLIT]))
    return "\n".join(out)


SHADOW_P9 = os.path.join(HERE, "..", "trader", "journal", "shadow_p9.csv")


def shadow_p9_report(path=SHADOW_P9, plan_target=1.5, cap=6, fetch=True):
    """Score the P-9 shadow log (written by the autopilot) with Alpaca bars: every logged
    breakout is replayed at its own bar with the or-low stop and a 1.5R target, flat by 15:55.
    Compares what P-9 would take (first `cap` a day) with what it would skip."""
    import csv
    if not os.path.exists(path):
        return "P-9 shadow: no log yet (%s)." % os.path.relpath(path, HERE)
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return "P-9 shadow: the log is empty."
    syms = sorted({r["symbol"] for r in rows})
    days = sorted({r["date"] for r in rows})
    if fetch:
        alpaca_bars.update(syms, days[0], days[-1])
    sess = {s: dict(sessions(s)) for s in syms}
    scored = []
    for r in rows:
        bars = sess.get(r["symbol"], {}).get(r["date"])
        h, m = map(int, r["bar_start"].split(":"))
        k = (h * 60 + m - 570) // 5
        if not bars or not (0 <= k < 78) or not bars[k] or not all(bars[i] for i in range(N_RANGE)):
            continue
        entry = bars[k]["c"]
        stop = min(bars[i]["l"] for i in range(N_RANGE))
        risk = entry - stop
        if risk <= entry * 0.001:
            continue
        px, how = exit_trade(bars, k, entry, stop, entry + plan_target * risk, "bracket")
        scored.append(dict(r, R=(px - entry) / risk - COST * entry / risk, how=how, k=k))
    take_rows = []
    for d in days:
        today = sorted([x for x in scored if x["date"] == d and x["p9"] == "take"], key=lambda x: (x["k"], x["symbol"]))
        take_rows += today[:cap]
    skip_rows = [x for x in scored if x["p9"] == "skip"]
    every = sorted(scored, key=lambda x: (x["date"], x["k"], x["symbol"]))
    first6 = []
    for d in days:
        first6 += [x for x in every if x["date"] == d][:cap]

    def line(label, xs):
        if not xs:
            return "  %-36s %4d" % (label, 0)
        rs = [x["R"] for x in xs]
        return "  %-36s %4d  avg %+.3fR  total %+6.2fR  win %3.0f%%" % (
            label, len(rs), statistics.mean(rs), sum(rs), 100 * sum(1 for v in rs if v > 0) / len(rs))
    out = ["P-9 shadow, %s to %s: %d breakouts logged on %d days, %d scored with Alpaca bars "
           "(or-low stop, %.1fR target, flat 15:55, costs in)." % (days[0], days[-1], len(rows), len(days),
                                                                     len(scored), plan_target),
           line("P-9 would take (first %d a day)" % cap, take_rows),
           line("P-9 would skip", skip_rows),
           line("no filter (first %d a day)" % cap, first6),
           "  Proposal P-9 asks for 30+ 'would take' trades before deciding."]
    return "\n".join(out)


def main():
    if "--shadow-p9" in sys.argv:
        print(shadow_p9_report(fetch="--no-fetch" not in sys.argv))
        return
    cfg = json.load(open(alpaca_bars.CONFIG))
    symbols = cfg["autotrade"]["symbols"]
    trades = build(symbols)
    txt = report(trades)
    open(os.path.join(HERE, "orb_lab.txt"), "w", encoding="utf-8").write(txt + "\n")
    os.makedirs(os.path.join(HERE, "cache"), exist_ok=True)
    json.dump(trades, open(os.path.join(HERE, "cache", "orb_lab_trades.json"), "w"))
    print(txt)


if __name__ == "__main__":
    main()
