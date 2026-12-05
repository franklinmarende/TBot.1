#!/usr/bin/env python3
"""Is the edge real? Overfitting, robustness and cost checks on a list of trade results. Research only:
reads a file, never places anything. Standard library only, Python 3.8+.

    python3 validate.py report trading/forwardtest/ledger.csv
    python3 validate.py report ledger.csv --rule base --trials 12
    python3 validate.py walkforward ledger.csv --unit week --train 2 --test 1
    python3 validate.py walkforward results.json --unit month --train 6 --test 1 --holdout 2

Input: a CSV with a header, or JSON (a list of rows, or {"rule name": [rows]}). Each row needs a date
(YYYY-MM-DD...) and a result in R ("R" or "r"). Optional: "rule" (or "strategy" / "variant") to compare
several rules on the same days, and "entry" + "stop" so the cost grid can charge extra slippage in R.
The forward-test ledger (date, rule, symbol, ..., entry, stop, ..., R) works as it is.

report, per rule: total R with a bootstrap range, PSR (the chance the per-trade Sharpe is really above 0),
the deflated Sharpe (DSR) once you say how many rules you have tried (--trials), the drawdowns a reshuffled
trade order could give, profit per window, and an extra-slippage grid with where the result turns negative.

walkforward: the rules are the candidates. In each fold the rule with the best total R on the training
periods is picked, frozen, and scored on the next test periods; an optional final holdout is never used for
training or selection. Also PBO (probability of backtest overfitting: above 50% means picking the in-sample
best is worse than picking at random) and the DSR of the full-period best rule across all rules.

Ported from ideas and code in HKUDS/Vibe-Trading (MIT): agent/backtest/validation.py,
agent/src/research_lab/studies.py, agent/src/quantlib/multipletesting.py. See THIRD_PARTY_NOTICES.md.
"""

import argparse
import csv
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import validation as V  # noqa: E402

SLIP_BPS = (0, 2, 5, 10, 20)  # extra slippage per side, basis points of the entry price
RULE_KEYS = ("rule", "strategy", "variant")


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def normalize(row, rule=None):
    r = _f(row.get("R", row.get("r")))
    d = str(row.get("date") or "")[:10]
    if r is None or len(d) != 10:
        return None
    name = rule or next((str(row[k]) for k in RULE_KEYS if row.get(k) not in (None, "")), "all")
    return {"date": d, "r": r, "rule": name, "entry": _f(row.get("entry")), "stop": _f(row.get("stop"))}


def load(path):
    """-> {rule: [trades sorted by date]}"""
    with open(path, encoding="utf-8") as fh:
        if path.lower().endswith(".json"):
            doc = json.load(fh)
            rows = ([normalize(x, k) for k, xs in doc.items() for x in xs] if isinstance(doc, dict)
                    else [normalize(x) for x in doc])
        else:
            rows = [normalize(x) for x in csv.DictReader(fh)]
    out = {}
    for t in rows:
        if t:
            out.setdefault(t["rule"], []).append(t)
    for v in out.values():
        v.sort(key=lambda t: t["date"])
    if not out:
        raise SystemExit("no rows with a date and an R in %s" % path)
    return out


def period(date, unit):
    d = datetime.date.fromisoformat(date)
    if unit == "day":
        return date
    if unit == "week":
        y, w, _ = d.isocalendar()
        return "%d-W%02d" % (y, w)
    if unit == "month":
        return date[:7]
    if unit == "quarter":
        return "%d-Q%d" % (d.year, (d.month - 1) // 3 + 1)
    return date[:4]


def _safe(fn, *a, **k):
    try:
        return fn(*a, **k)
    except ValueError as e:
        return {"error": str(e)}


def cost_grid(trades):
    usable = [t for t in trades if t["entry"] and t["stop"] and t["entry"] != t["stop"]]
    if len(usable) < len(trades):
        return None
    grid = []
    for bps in SLIP_BPS:
        extra = [2 * t["entry"] * bps / 1e4 / abs(t["entry"] - t["stop"]) for t in usable]
        grid.append({"extra_slippage_bps": bps, "total_r": round(sum(t["r"] - e for t, e in zip(usable, extra)), 2)})
    return grid


def report(trades, trials=1):
    rs = [t["r"] for t in trades]
    out = {"n_trades": len(rs), "total_r": round(sum(rs), 2)}
    if len(rs) < 5:
        out["error"] = "fewer than 5 trades"
        return out
    sr = V.sharpe_ratio(rs)
    skew, kurt = V.moments(rs)
    psr = _safe(V.probabilistic_sharpe_ratio, sr, len(rs), 0.0, skew, kurt)
    out["psr_sharpe_above_0"] = round(psr, 4) if isinstance(psr, float) else psr
    if trials > 1:
        out["dsr"] = _safe(V.deflated_sharpe_ratio, sr, trials, len(rs), 1 / len(rs) ** 0.5, skew, kurt)
    out["bootstrap"] = V.bootstrap_sharpe_ci(rs)
    out["monte_carlo"] = V.monte_carlo_drawdown(rs)
    out["windows"] = V.window_consistency(trades, min(5, len(trades)))
    grid = cost_grid(trades)
    if grid:
        out["cost_grid"] = grid
        out["break_even_bps"] = [[a["extra_slippage_bps"], b["extra_slippage_bps"]] for a, b in zip(grid, grid[1:])
                                 if a["total_r"] * b["total_r"] <= 0 and a["total_r"] != b["total_r"]]
    return out


def print_report(name, r):
    if "error" in r:
        print("%s: %s (n=%d)" % (name, r["error"], r["n_trades"]))
        return
    b, mc, w = r["bootstrap"], r["monte_carlo"], r["windows"]
    print("\n== %s: %d trades, %+.1fR" % (name, r["n_trades"], r["total_r"]))
    psr = r["psr_sharpe_above_0"]
    print("   95%% bootstrap range of total R: %+.1f to %+.1f; P(per-trade Sharpe > 0) %.0f%%; PSR %s" % (
        b["total_r_ci"][0], b["total_r_ci"][1], 100 * b["prob_sharpe_positive"],
        "%.0f%%" % (100 * psr) if isinstance(psr, float) else psr))
    if "dsr" in r and "dsr" in r["dsr"]:
        d = r["dsr"]
        print("   deflated Sharpe over %d trials: %.0f%% -> %s at 95%%" % (
            d["n_trials"], 100 * d["dsr"], "SURVIVES" if d["survives"] else "does not survive"))
    print("   drawdown: actual %sR; reshuffled median %sR, 1-in-20 %sR, 1-in-100 %sR" % (
        mc["actual_max_dd_r"], mc["median_dd_r"], mc["dd_p5_r"], mc["dd_p1_r"]))
    print("   windows profitable: %d/%d  %s" % (w["profitable_windows"], len(w["windows"]), "  ".join(
        "%s..%s %+.1f" % (x["start"], x["end"], x["r"]) for x in w["windows"])))
    if r.get("cost_grid"):
        print("   extra slippage: " + "  ".join("%dbps %+.1f" % (g["extra_slippage_bps"], g["total_r"])
                                              for g in r["cost_grid"]))
        for lo, hi in r.get("break_even_bps", []):
            print("   turns negative between %d and %d bps extra slippage per side" % (lo, hi))


def walkforward(rules, unit, train, test, holdout=0, expanding=False):
    periods = sorted({period(t["date"], unit) for ts in rules.values() for t in ts})
    limit = len(periods) - holdout
    if limit < train + test:
        raise SystemExit("only %d %ss of data: too few for %d train + %d test + %d holdout" % (
            len(periods), unit, train, test, holdout))

    def r_in(name, ps):
        return sum(t["r"] for t in rules[name] if period(t["date"], unit) in ps)

    def fold(start, boundary, end):
        tr, te = set(periods[start:boundary]), set(periods[boundary:end])
        scores = {n: round(r_in(n, tr), 2) for n in rules}  # input order breaks ties
        pick = max(rules, key=lambda n: scores[n])
        got = [t for t in rules[pick] if period(t["date"], unit) in te]
        return {"train": "%s..%s" % (periods[start], periods[boundary - 1]),
                "test": "%s..%s" % (periods[boundary], periods[end - 1]), "training_r": scores, "picked": pick,
                "test_r": round(sum(t["r"] for t in got), 2), "test_n": len(got)}, got

    folds, oos = [], []
    for boundary in range(train, limit - test + 1, test):
        f, got = fold(0 if expanding else boundary - train, boundary, boundary + test)
        folds.append(f)
        oos += got
    hold = fold(0 if expanding else limit - train, limit, len(periods))[0] if holdout else None
    pbo = None
    if len(rules) > 1:
        idx = {p: i for i, p in enumerate(periods)}
        names = list(rules)
        rows = [[0.0] * len(names) for _ in periods]
        for j, n in enumerate(names):
            for t in rules[n]:
                rows[idx[period(t["date"], unit)]][j] += t["r"]
        pbo = _safe(V.probability_of_backtest_overfitting, rows, 4 if len(rows) < 16 else 8)
    best = max(rules, key=lambda n: sum(t["r"] for t in rules[n]))
    dsr = (_safe(V.deflated_sharpe_for, [t["r"] for t in rules[best]], [[t["r"] for t in v] for v in rules.values()])
           if len(rules[best]) >= 5 else None)
    rs = [t["r"] for t in oos]
    return {"folds": folds, "oos_total_r": round(sum(rs), 2), "oos_n": len(rs), "holdout": hold, "pbo": pbo,
            "full_period_best": best, "dsr_of_best": dsr, "rules": list(rules),
            "selection": "training total R only; input order breaks ties"}


def print_wf(w):
    for f in w["folds"]:
        print("train %s -> picked %-12s test %s: %+6.1fR (n=%d)" % (f["train"], f["picked"], f["test"],
                                                                     f["test_r"], f["test_n"]))
    print("out-of-sample total: %+.1fR over %d trades" % (w["oos_total_r"], w["oos_n"]))
    if w["holdout"]:
        h = w["holdout"]
        print("holdout %s: picked %s on %s, %+.1fR (n=%d)" % (h["test"], h["picked"], h["train"], h["test_r"],
                                                             h["test_n"]))
    p = w["pbo"]
    if p:
        print("PBO: %s" % ("%.0f%% (above 50%% means picking the in-sample best is worse than random)" % (100 * p["pbo"])
                           if "pbo" in p else p["error"]))
    d = w["dsr_of_best"]
    if d and "dsr" in d:
        print("full-period best %s: deflated Sharpe %.0f%% over %d rules -> %s" % (
            w["full_period_best"], 100 * d["dsr"], d["n_trials"], "SURVIVES" if d["survives"] else "does not survive"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    sub.required = True
    r = sub.add_parser("report")
    r.add_argument("file")
    r.add_argument("--rule", help="only this rule")
    r.add_argument("--trials", type=int, default=1, help="how many rules or variants you have tried on this data")
    r.add_argument("--json", action="store_true")
    w = sub.add_parser("walkforward")
    w.add_argument("file")
    w.add_argument("--unit", choices=["day", "week", "month", "quarter", "year"], default="month")
    w.add_argument("--train", type=int, default=6, help="training periods per fold")
    w.add_argument("--test", type=int, default=1, help="test periods per fold")
    w.add_argument("--holdout", type=int, default=0, help="final periods kept out of every fold")
    w.add_argument("--expanding", action="store_true", help="train on everything before the test")
    w.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    rules = load(a.file)
    if a.cmd == "report":
        if a.rule:
            if a.rule not in rules:
                raise SystemExit("no rule %r; rules in the file: %s" % (a.rule, ", ".join(rules)))
            rules = {a.rule: rules[a.rule]}
        out = {n: report(ts, a.trials) for n, ts in rules.items()}
        if a.json:
            print(json.dumps(out, indent=1, default=str))
        else:
            for n, res in out.items():
                print_report(n, res)
    else:
        out = walkforward(rules, a.unit, a.train, a.test, a.holdout, a.expanding)
        print(json.dumps(out, indent=1, default=str)) if a.json else print_wf(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
