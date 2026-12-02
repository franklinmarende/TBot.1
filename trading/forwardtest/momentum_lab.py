"""Momentum lab: Alpaca's Momentum-Trading-Example (github.com/alpacahq/Momentum-Trading-Example),
adapted to this bot and backtested on the last ~60 days of Yahoo 5-minute bars. RESEARCH ONLY.

The original (1-minute bars, $2-13 stocks):
  buy when the stock is up > 4% on the day, between 9:45 and 10:30, the price breaks the
  first-15-minute high, MACD(12,26) is > 0 and rising for 3 bars, and MACD(40,60) is > 0 and rising.
  Stop at the last swing low (else 5% below), target 3R. Sell at the stop; or when MACD(13,21) <= 0
  while at/above the target or at/below the entry; everything out 15 minutes before the close.

Adapted here: 5-minute bars, the large caps this bot trades (multi.py's 60-symbol universe), long
only, and the bot's widened 9:45-12:00 entry window as a variant. Fills on a completed bar's close,
the stop is checked first on every later bar, and 0.05% round-trip costs come off every R.
Variants: day move >2% or >4%; entries until 10:30 or 12:00; the original MACD exits or the
bot's bracket (2R target, flat at 15:55).

    python momentum_lab.py      # writes momentum_lab.txt
"""
import collections, datetime, math, os, statistics, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import multi  # noqa: E402

COST = multi.COST


def ema(xs, n):
    k, out, e = 2 / (n + 1), [], None
    for x in xs:
        e = x if e is None else x * k + e * (1 - k)
        out.append(e)
    return out


def macd_line(closes, fast, slow):
    return [a - b for a, b in zip(ema(closes, fast), ema(closes, slow))]


def swing_low(lows):
    for i in range(len(lows) - 2, 0, -1):
        if lows[i - 1] >= lows[i] < lows[i + 1]:
            return lows[i]
    return None


def simulate(day_bars, k, entry, stop, target, exits, m_exit, base):
    """R of one trade from bar k+1 on."""
    risk = entry - stop
    last = 74 if exits == "macd" else 76            # 15:45 close vs the bot's 15:55
    out = None
    for j in range(k + 1, last + 1):
        b = day_bars[j]
        if b["l"] <= stop:
            out = stop
            break
        if exits == "bracket":
            if b["h"] >= target:
                out = target
                break
        else:
            mv = m_exit[base + j]
            if (b["c"] >= target and mv <= 0) or (b["c"] <= entry and mv <= 0):
                out = b["c"]
                break
    if out is None:
        out = day_bars[last]["c"]
    return (out - entry) / risk - COST * entry / risk


def run_symbol(S, variants, trades):
    days = multi.full_days(S)
    flat = []                                     # continuous 5-min closes across days
    index = {}
    for d in days:
        index[d] = len(flat)
        flat += [S[d][i]["c"] for i in range(78)]
    m1, m2, mx = macd_line(flat, 12, 26), macd_line(flat, 40, 60), macd_line(flat, 13, 21)
    for n, d in enumerate(days):
        if n < 2:                                 # warm-up for the slow MACD
            continue
        D, base = S[d], index[d]
        pc = S[days[n - 1]][77]["c"]
        high15 = max(D[i]["h"] for i in range(3))
        for (thr, last_k, exits) in variants:
            for k in range(3, last_k + 1):
                c = D[k]["c"]
                g = base + k
                if not (c / pc - 1 > thr and c > high15):
                    continue
                if not (m1[g] > 0 and m1[g - 2] < m1[g - 1] < m1[g] and m2[g] > 0 and m2[g] > m2[g - 1]):
                    continue
                sl = swing_low([D[i]["l"] for i in range(k + 1)])
                stop = (sl - 0.01) if (sl is not None and sl < c) else c * 0.95
                if c - stop <= c * 0.0005:
                    continue
                tR = 3.0 if exits == "macd" else 2.0
                r = simulate(D, k, c, stop, c + tR * (c - stop), exits, mx, base)
                trades[(thr, last_k, exits)].append((d, r))
                break                             # one entry per symbol per day


def stats(tr):
    rs = [r for _, r in tr]
    byday = collections.defaultdict(list)
    for d, r in tr:
        byday[d].append(r)
    daily = [statistics.mean(v) for _, v in sorted(byday.items())]
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r < 0]
    sd = statistics.stdev(daily) if len(daily) > 2 else 0
    eq = peak = mdd = 0.0
    for v in daily:
        eq += v
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
    return dict(n=len(rs), days=len(daily), avg=statistics.mean(rs), win=len(wins) / len(rs),
                pf=sum(wins) / -sum(losses) if losses else None,
                sharpe=statistics.mean(daily) / sd * math.sqrt(252) if sd else None,
                mdd=mdd, t=multi_t(daily))


def multi_t(xs):
    if len(xs) < 3 or not statistics.stdev(xs):
        return None
    return statistics.mean(xs) / (statistics.stdev(xs) / math.sqrt(len(xs)))


def main():
    now = multi.now_utc()
    variants = [(thr, lk, ex) for thr in (0.02, 0.04) for lk in (11, 29) for ex in ("macd", "bracket")]
    trades = collections.defaultdict(list)
    used = 0
    for sym in multi.UNIVERSE:
        try:
            S = multi.sessions(sym, now, cache_hours=24)
        except Exception as e:
            print("skip", sym, e)
            continue
        used += 1
        run_symbol(S, variants, trades)
    f = lambda v, p="%+.3f": "-" if v is None else p % v
    out = ["Momentum lab run %s: %d symbols, last ~60 days of 5-min bars" % (datetime.date.today(), used), "",
           "%-6s %-12s %-8s %6s %5s %7s %5s %5s %6s %7s %6s" % (
               "move>", "entries to", "exits", "trades", "days", "avgR", "win%", "PF", "Sharpe", "maxDD_R", "t_day")]
    for (thr, lk, ex) in variants:
        tr = trades.get((thr, lk, ex))
        if not tr:
            out.append("%-6s %-12s %-8s %6d" % ("%d%%" % (thr * 100), "10:30" if lk == 11 else "12:00", ex, 0))
            continue
        s = stats(tr)
        out.append("%-6s %-12s %-8s %6d %5d %7s %5.0f %5s %6s %7s %6s" % (
            "%d%%" % (thr * 100), "10:30" if lk == 11 else "12:00", ex, s["n"], s["days"], f(s["avg"]),
            s["win"] * 100, f(s["pf"], "%.2f"), f(s["sharpe"], "%.2f"), f(s["mdd"], "%.1f"), f(s["t"], "%.2f")))
    out += ["", "60 days is short: treat |t| < 2.6 as noise (8 variants tested). Costs 0.05% round trip."]
    txt = "\n".join(out)
    print(txt)
    with open(os.path.join(HERE, "momentum_lab.txt"), "w", encoding="utf-8") as fh:
        fh.write(txt + "\n")


if __name__ == "__main__":
    main()
