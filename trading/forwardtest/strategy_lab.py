"""Strategy lab: long-only intraday candidates for the autopilot, on ~2 years of Yahoo
60-minute bars. RESEARCH ONLY: never places orders.

Reuses long_backtest.py's data, fills and costs: the entry is a completed hourly bar's close,
the stop is checked before the target on every later bar, everything is sold at the 16:00 close,
and 0.05% round-trip costs come off every trade's R.
Hourly bars: bar 0 = 9:30-10:30, bar 1 = 10:30-11:30, bar 2 = 11:30-12:30, ...

Statistics are clustered by day: each day's trades are averaged into one number, then t, Sharpe
and drawdown are computed over days. The bar is high, because ~40 variants are tested:
  ROBUST = day t > 3.0, positive in >= 75% of quarters, and profit factor > 1.1.

    python strategy_lab.py      # writes strategy_lab.txt and strategy_lab.json
"""
import collections, datetime, json, math, os, statistics, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import long_backtest as lb  # noqa: E402

mk, score = lb.mk, lb.score


# ------------------------------------------------------------------ candidates (long only)
def orb_long_nogate(D, pc, m, R):          # baseline: what the bot trades, on hourly bars
    return lb.orb_long(False)(D, pc, m, R)


def orb_long_mkt_up(D, pc, m, R):          # ORB only when QQQ is above its 20-day average
    if not (m and m["up"]):
        return None
    return orb_long_nogate(D, pc, m, R)


def orb_long_strong_open(D, pc, m, R):     # ORB only when the first hour closed in its top 25%
    b = D[0]
    if b["h"] == b["l"] or (b["c"] - b["l"]) / (b["h"] - b["l"]) < 0.75:
        return None
    return orb_long_nogate(D, pc, m, R)


def orb_long_tight_stop(D, pc, m, R):      # ORB with the stop at the first-hour midpoint
    oh, ol = D[0]["h"], D[0]["l"]
    k = next((i for i in (1, 2) if D[i]["c"] > oh), None)
    return mk("long", k, D[k]["c"], (oh + ol) / 2, R) if k else None


def gap_and_go_long(D, pc, m, R):          # gapped up >= 1%, held the gap through the first hour
    if pc is None or D[0]["o"] < pc * 1.01 or D[0]["l"] < pc or D[0]["c"] < D[0]["o"]:
        return None
    return mk("long", 0, D[0]["c"], D[0]["l"], R)


def rel_strength_long(D, pc, m, R):        # first hour beat QQQ by >= 1%, market up
    if pc is None or not (m and m["up"] and "first_hour" in m):
        return None
    if D[0]["c"] / pc - 1 < m["first_hour"] + 0.01:
        return None
    return mk("long", 0, D[0]["c"], D[0]["l"], R)


def midday_high_long(D, pc, m, R):         # new high of day after 11:30, stop at the day's low so far
    for k in (2, 3):
        hi = max(b["h"] for b in D[:k])
        if D[k]["c"] > hi:
            lo = min(b["l"] for b in D[:k + 1])
            return mk("long", k, D[k]["c"], lo, R)
    return None


def washout_reclaim_long(D, pc, m, R):     # opened down >= 1.5%, reclaims the prior close by 12:30
    if pc is None or D[0]["o"] > pc * 0.985:
        return None
    k = next((i for i in (0, 1, 2) if D[i]["c"] > pc), None)
    if k is None:
        return None
    return mk("long", k, D[k]["c"], min(b["l"] for b in D[:k + 1]), R)


def inside_first_hour_long(D, pc, m, R):   # quiet first hour (range < 0.8%), then a breakout by 12:30
    b = D[0]
    if (b["h"] - b["l"]) / b["o"] >= 0.008:
        return None
    return orb_long_nogate(D, pc, m, R)


STRATS = {f.__name__: f for f in (orb_long_nogate, orb_long_mkt_up, orb_long_strong_open, orb_long_tight_stop,
                                  gap_and_go_long, rel_strength_long, midday_high_long, washout_reclaim_long,
                                  inside_first_hour_long)}
TARGETS = (1.0, 1.5, 2.0, 99.0)              # 99 = no target: hold to the close


# ------------------------------------------------------------------ metrics
def metrics(trades, mkt, quarters):
    rs = [r for _, r in trades]
    byday = collections.defaultdict(list)
    for d, r in trades:
        byday[d].append(r)
    days = sorted(byday)
    daily = [statistics.mean(byday[d]) for d in days]
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r < 0]
    pf = sum(wins) / -sum(losses) if losses else None
    sd = statistics.stdev(daily) if len(daily) > 2 else 0
    sharpe = statistics.mean(daily) / sd * math.sqrt(252) if sd else None
    eq = peak = mdd = 0.0
    for v in daily:                           # equity in R, one unit risked per trading day
        eq += v
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
    qavg = {}
    for q in quarters:
        xs = [byday_mean for d, byday_mean in zip(days, daily) if lb.quarter(d) == q]
        qavg[q] = statistics.mean(xs) if len(xs) >= 5 else None
    qn = sum(1 for v in qavg.values() if v is not None)
    qpos = sum(1 for v in qavg.values() if v is not None and v > 0)
    t = lb.tstat(daily)
    up = [v for d, v in zip(days, daily) if mkt[d]["up"]]
    dn = [v for d, v in zip(days, daily) if not mkt[d]["up"]]
    return dict(trades=len(rs), days=len(days), avgR=statistics.mean(rs), win_rate=len(wins) / len(rs),
                profit_factor=pf, sharpe=sharpe, max_dd_R=mdd, t_day=t, q_pos=qpos, q_n=qn,
                up=statistics.mean(up) if up else None, down=statistics.mean(dn) if dn else None,
                robust=bool(t and t > 3.0 and qn and qpos / qn >= 0.75 and pf and pf > 1.1))


def main():
    Q = lb.sessions("QQQ")
    qd = sorted(Q)
    mkt = {}
    for i, d in enumerate(qd):
        if i < 20:
            continue
        closes = [Q[x][-1]["c"] for x in qd[i - 20:i]]
        mkt[d] = dict(up=closes[-1] > statistics.mean(closes), early_up=Q[d][0]["c"] > closes[-1],
                      first_hour=Q[d][0]["c"] / closes[-1] - 1)
    data = {}
    for s in lb.UNIVERSE:
        try:
            data[s] = lb.sessions(s)
        except Exception as ex:
            print("skip", s, ex)
    trades = collections.defaultdict(list)
    for sym, S in data.items():
        ds = sorted(S)
        for i, d in enumerate(ds):
            if d not in mkt or i == 0:
                continue
            pc = S[ds[i - 1]][-1]["c"]
            for name, f in STRATS.items():
                for R in TARGETS:
                    sig = f(S[d], pc, mkt[d], R)
                    if sig:
                        trades[(name, R)].append((d, score(S[d], sig)))
    quarters = sorted({lb.quarter(d) for d in mkt})
    rows = []
    for (name, R), tr in sorted(trades.items()):
        if len(tr) >= 30:
            rows.append(dict(strategy=name, target="close" if R > 50 else R, **metrics(tr, mkt, quarters)))
    rows.sort(key=lambda r: -(r["t_day"] or -99))
    f = lambda v, p="%+.3f": "-" if v is None else p % v
    out = ["Strategy lab run %s: %d symbols, %d QQQ sessions (%s to %s), %d variants" % (
        datetime.date.today(), len(data), len(qd), qd[0], qd[-1], len(rows)), "",
        "%-23s %5s %6s %5s %7s %5s %5s %6s %7s %6s %5s %7s %7s" % (
            "strategy", "tgt", "trades", "days", "avgR", "win%", "PF", "Sharpe", "maxDD_R", "t_day", "q+", "up-mkt", "dn-mkt")]
    for r in rows:
        out.append("%-23s %5s %6d %5d %7s %5.0f %5s %6s %7s %6s %2d/%-2d %7s %7s%s" % (
            r["strategy"], r["target"], r["trades"], r["days"], f(r["avgR"]), r["win_rate"] * 100,
            f(r["profit_factor"], "%.2f"), f(r["sharpe"], "%.2f"), f(r["max_dd_R"], "%.1f"), f(r["t_day"], "%.2f"),
            r["q_pos"], r["q_n"], f(r["up"]), f(r["down"]), "  <-- ROBUST" if r["robust"] else ""))
    out += ["", "Sorted by day-clustered t. ROBUST = t > 3.0, >= 75% of quarters positive, PF > 1.1.",
            "Costs 0.05% round trip in every R. Sharpe is annualised over daily average R. maxDD in R, one unit a day."]
    txt = "\n".join(out)
    print(txt)
    with open(os.path.join(HERE, "strategy_lab.txt"), "w", encoding="utf-8") as fh:
        fh.write(txt + "\n")
    with open(os.path.join(HERE, "strategy_lab.json"), "w", encoding="utf-8") as fh:
        json.dump(rows, fh, indent=1)


if __name__ == "__main__":
    main()
