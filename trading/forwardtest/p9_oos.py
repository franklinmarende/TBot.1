"""P-9 out-of-sample test, PRE-REGISTERED 2026-12-04 before any of these stocks were replayed.

Question: does the P-9 rule (only breakouts whose bar closes after 10:00 ET, when 4+ of the bot's
20 symbols have broken out by then) make money on stocks it was NOT chosen on?

Frozen spec (do not change after the first run; a changed spec is a new test):
  - Universe: OOS_SYMBOLS below, 100 liquid US stocks, none of the bot's 20. Chosen by hand from
    well-known large, heavily traded names before running anything. Known bias: these are names
    that are large TODAY (survivorship), which flatters a long-only breakout rule.
  - 5 groups of 20 in a fixed order (every 5th symbol of the alphabetical list), so each group is
    one copy of "a 20-stock bot". Breadth is counted inside each group, as in the live bot.
  - Each group: orb_lab.py's replay (15-minute range, first close above it by 10:30, or-low stop,
    1.5R target, flat by 15:55), then P-9 (bar closes after 10:00 and breadth >= 4), then the first
    6 trades a day.
  - Costs: the lab's 0.05% round trip PLUS 0.10% stress (GOING-LIVE.md), 0.15% in total.
  - Statistic: DAILY R. On each trading day, each group's R is the sum of its trades (0 when it
    took none), and the day's figure is the average over the 5 groups. t = mean / standard error
    over all days, so trades on the same day are not counted as independent.

Pre-registered decision:
  PASS   if the daily-R t >= 2.0 over the whole period AND the average daily R is positive in both
         halves (up to 2025-06-30, after it).
  RETIRE if t < 2.0 (with the owner's OK the P-9 bot is then stopped).
  Also reported, not part of the decision: the same groups with no P-9 filter, the lab's normal
  0.05% costs, and each group on its own.

    python alpaca_bars.py --symbols <list> --rth   # data (done by --fetch below)
    python p9_oos.py --fetch                        # download / update the 100 stocks
    python p9_oos.py                                # writes p9_oos.txt
"""
import collections, math, os, statistics, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import alpaca_bars  # noqa: E402
import orb_lab  # noqa: E402

OOS_SYMBOLS = sorted([
    "AAL", "ABNB", "ADBE", "ADI", "AFRM", "AMAT", "AMGN", "ANET", "ARM", "ASML",
    "BA", "BABA", "BAC", "BIDU", "BKNG", "C", "CAT", "CCL", "CHWY", "CMCSA",
    "COST", "CRM", "CSCO", "CVX", "DAL", "DDOG", "DE", "DELL", "DIS", "DKNG",
    "DOCU", "EBAY", "ENPH", "ETSY", "F", "FDX", "FSLR", "FTNT", "GE", "GM",
    "GS", "HD", "HON", "IBM", "INTU", "ISRG", "JD", "JNJ", "JPM", "KO",
    "LLY", "LOW", "LRCX", "LULU", "LYFT", "MA", "MARA", "MCD", "MDB", "MELI",
    "MMM", "MRK", "MRNA", "MS", "MSTR", "MU", "NET", "NIO", "NKE", "NOW",
    "OKTA", "ON", "OXY", "PANW", "PDD", "PEP", "PFE", "PG", "PINS", "PYPL",
    "RBLX", "RIOT", "RIVN", "ROKU", "SBUX", "SMCI", "SNAP", "SOFI", "T", "TGT",
    "TEAM", "TSM", "TTD", "TXN", "UAL", "UBER", "UNH", "V", "WMT", "XOM",
])
GROUPS = [OOS_SYMBOLS[i::5] for i in range(5)]
PLAN = "or-low/1.5R"
STRESS = 0.0010
CAP = 6
P9 = lambda t: t["slot"] > 5 and t["breadth"] >= 4
NONE = lambda t: True


def day_series(trades, keep, stress):
    """{day: summed R of the first CAP trades that pass `keep`}."""
    byd = collections.defaultdict(list)
    for t in trades:
        if PLAN in t["R"] and keep(t):
            byd[t["d"]].append(t)
    out = {}
    for d, ts in byd.items():
        r = 0.0
        for t in sorted(ts, key=lambda t: (t["slot"], t["sym"]))[:CAP]:
            risk = t["entry"] - t["orl"]
            r += t["R"][PLAN] - (stress * t["entry"] / risk if risk > 0 else 0.0)
        out[d] = r
    return out


def tstat(xs):
    if len(xs) < 3 or statistics.stdev(xs) == 0:
        return 0.0
    return statistics.mean(xs) / (statistics.stdev(xs) / math.sqrt(len(xs)))


def combine(series_list, days):
    return {d: sum(s.get(d, 0.0) for s in series_list) / len(series_list) for d in days}


def line(label, daily, days):
    xs = [daily[d] for d in days]
    a = [daily[d] for d in days if d <= orb_lab.SPLIT]
    b = [daily[d] for d in days if d > orb_lab.SPLIT]
    act = sum(1 for x in xs if x != 0)
    return "%-38s days %4d (active %4d)  R/day %+.3f  t %+5.2f   disc %+.3f  hold %+.3f" % (
        label, len(xs), act, statistics.mean(xs), tstat(xs), statistics.mean(a), statistics.mean(b))


def main():
    if "--fetch" in sys.argv:
        alpaca_bars.update(OOS_SYMBOLS, "2024-01-01", "2026-12-03", rth_only=True)
        return
    per_group = []
    all_days = set()
    for g in GROUPS:
        T = orb_lab.build(g)
        per_group.append(T)
        for s in g:
            all_days |= {d for d, _ in orb_lab.sessions(s)}
    days = sorted(d for d in all_days if d >= "2024-02-01")
    out = ["P-9 OUT-OF-SAMPLE TEST (pre-registered 2026-12-04). 100 stocks the rule was not chosen on, "
           "5 groups of 20, %s, first %d a day, %s to %s." % (PLAN, CAP, days[0], days[-1]),
           "Daily R = average over the 5 groups of each group's summed R that day (0 if no trade).",
           ""]
    res = {}
    for label, keep, stress in (("P-9, costs 0.15% (THE TEST)", P9, STRESS),
                                ("P-9, costs 0.05%", P9, 0.0),
                                ("no filter, costs 0.15%", NONE, STRESS),
                                ("no filter, costs 0.05%", NONE, 0.0)):
        daily = combine([day_series(T, keep, stress) for T in per_group], days)
        res[label] = daily
        out.append(line(label, daily, days))
    out.append("")
    out.append("Each group alone (P-9, costs 0.15%):")
    for i, (g, T) in enumerate(zip(GROUPS, per_group)):
        daily = combine([day_series(T, P9, STRESS)], days)
        out.append(line("group %d (%s ...)" % (i + 1, ", ".join(g[:3])), daily, days))
    out.append("")
    out.append("By year (P-9, costs 0.15%):")
    test = res["P-9, costs 0.15% (THE TEST)"]
    for y in sorted({d[:4] for d in days}):
        xs = [test[d] for d in days if d[:4] == y]
        out.append("  %s  days %4d  R/day %+.3f  t %+5.2f" % (y, len(xs), statistics.mean(xs), tstat(xs)))
    xs = [test[d] for d in days]
    a = statistics.mean([test[d] for d in days if d <= orb_lab.SPLIT])
    b = statistics.mean([test[d] for d in days if d > orb_lab.SPLIT])
    t = tstat(xs)
    verdict = "PASS" if (t >= 2.0 and a > 0 and b > 0) else "RETIRE"
    out.append("")
    out.append("PRE-REGISTERED DECISION: %s  (t %+.2f, needs >= 2.0; halves %+.3f / %+.3f, both need > 0)"
               % (verdict, t, a, b))
    txt = "\n".join(out)
    open(os.path.join(HERE, "p9_oos.txt"), "w", encoding="utf-8").write(txt + "\n")
    print(txt)


if __name__ == "__main__":
    main()
