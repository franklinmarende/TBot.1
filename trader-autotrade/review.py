"""Daily review for the autopilot: what it traded, how each trade went against what the
time machine predicted, and why everything else was skipped.

Read-only towards the broker: it only GETs orders from Alpaca (paper unless config says
otherwise). It never places, changes or cancels anything, and never prints keys.

    python review.py                     # today (New York date)
    python review.py --date 2026-11-30   # a past day
    python review.py --project <dir>     # default: ../trading next to this folder

Writes, under <project>/trader/journal/:
    trades.csv          one row per bot trade (rewritten for the day on every run)
    gates.csv           per day: how many candidates each gate stopped
    days/<date>.md      the day's report
and prints the report plus running totals over every trade in trades.csv.
"""
import argparse, collections, csv, datetime, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import autotrade as at  # noqa: E402

LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}) ET  (.*)$")
PASS_RE = re.compile(r"^PASS (\S+) gates: exit (\S+): sim ([-+\d.]+)R \(target (\d+)%\), past ([-+\d.]+)R over (\d+) trades")
TRADE_FIELDS = ["date", "symbol", "entry_time", "qty", "entry", "stop", "target", "exit", "exit_type",
                "pnl_usd", "risk_usd", "R", "exit_plan", "pred_sim_R", "pred_p_target", "pred_past_R",
                "past_trades", "status"]


def bucket(reason):
    r = reason.lower()
    for key, name in (("dry run", "dry run (would place)"), ("risk block", "risk check"),
                      ("budget", "sizing"), ("ticket", "ticket"), ("alpaca rejected", "broker rejected"),
                      ("simulated avg", "time machine: simulated R"), ("past avg", "time machine: past R"),
                      ("past triggers", "time machine: too few past trades"),
                      ("target hit in", "time machine: target odds"), ("exit plan", "exit plan failed"),
                      ("news check failed", "news check failed"), ("news:", "news"),
                      ("already moved", "already moved"), ("entry:", "entry not triggered")):
        if key in r:
            return name
    return "other"


def parse_log(path, day):
    out = {"skips": [], "passes": {}, "buys": [], "nos": [], "flats": [], "errors": []}
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            m = LINE.match(raw.rstrip("\n"))
            if not m or m.group(1) != day:
                continue
            t, msg = m.group(2), m.group(3)
            if msg.startswith("SKIP "):
                sym, _, why = msg[5:].partition(": ")
                out["skips"].append((t, sym, why))
            elif msg.startswith("PASS "):
                p = PASS_RE.match(msg)
                if p:
                    out["passes"][p.group(1)] = {"time": t, "exit_plan": p.group(2), "sim": float(p.group(3)),
                                                 "p_target": int(p.group(4)) / 100.0,
                                                 "past": float(p.group(5)), "past_n": int(p.group(6))}
            elif msg.startswith("BUY  "):
                out["buys"].append((t, msg.split()[1], msg))
            elif msg.startswith("NO   "):
                parts = msg.split(None, 3)
                out["nos"].append((t, parts[1], parts[3] if len(parts) > 3 else ""))
            elif msg.startswith("FLAT "):
                out["flats"].append((t, msg))
            elif msg.startswith("ERROR"):
                out["errors"].append((t, msg))
    return out


def fills_for(api, day, symbols):
    """Filled orders (parents and bracket legs) for the bot's symbols on that day."""
    if not symbols:
        return {}
    d = datetime.date.fromisoformat(day)
    q = "/v2/orders?status=all&nested=true&limit=500&direction=asc&after=%sT00:00:00Z&until=%sT12:00:00Z&symbols=%s" % (
        d.isoformat(), (d + datetime.timedelta(days=1)).isoformat(), ",".join(sorted(symbols)))
    orders = api.call("GET", q) or []
    by = collections.defaultdict(list)
    for o in orders:
        if o.get("asset_class") not in (None, "us_equity"):
            continue
        for x in [o] + list(o.get("legs") or []):
            x = dict(x)
            x.setdefault("_parent", o)
            by[x["symbol"]].append(x)
    return by


def trade_row(day, sym, orders, pred, entry_time):
    filled = [o for o in orders if o.get("status") in ("filled", "partially_filled") and float(o.get("filled_qty") or 0) > 0]
    buys = [o for o in filled if o["side"] == "buy"]
    sells = [o for o in filled if o["side"] == "sell"]
    bq = sum(float(o["filled_qty"]) for o in buys)
    sq = sum(float(o["filled_qty"]) for o in sells)
    bv = sum(float(o["filled_qty"]) * float(o["filled_avg_price"]) for o in buys)
    sv = sum(float(o["filled_qty"]) * float(o["filled_avg_price"]) for o in sells)
    stop = next((float(o["stop_price"]) for o in orders if o.get("type") == "stop" and o.get("stop_price")), None)
    target = next((float(o["limit_price"]) for o in orders
                   if o["side"] == "sell" and o.get("type") == "limit" and o.get("limit_price")), None)
    entry = bv / bq if bq else None
    exit_px = sv / sq if sq else None
    if not bq:
        exit_type, status = "not filled", "no fill"
    elif sq + 1e-9 < bq:
        exit_type, status = "STILL OPEN", "open"
    else:
        kinds = {o.get("type") for o in sells}
        exit_type = "stop" if "stop" in kinds else "target" if "limit" in kinds else "flat by close"
        status = "closed"
    pnl = sv - bv if status == "closed" else None
    risk = (entry - stop) * bq if (entry and stop and entry > stop) else None
    r = pnl / risk if (pnl is not None and risk) else None
    pred = pred or {}
    f = lambda v, n=2: "" if v is None else round(v, n)
    return {"date": day, "symbol": sym, "entry_time": entry_time, "qty": f(bq, 4), "entry": f(entry, 4),
            "stop": f(stop, 4), "target": f(target, 4), "exit": f(exit_px, 4), "exit_type": exit_type,
            "pnl_usd": f(pnl), "risk_usd": f(risk), "R": f(r, 3), "exit_plan": pred.get("exit_plan", ""),
            "pred_sim_R": pred.get("sim", ""), "pred_p_target": pred.get("p_target", ""),
            "pred_past_R": pred.get("past", ""), "past_trades": pred.get("past_n", ""), "status": status}


def rewrite_csv(path, fields, rows, day):
    old = []
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            old = [r for r in csv.DictReader(f) if r.get("date") != day]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in sorted(old + rows, key=lambda r: (r["date"], str(r.get("entry_time", r.get("gate", ""))))):
            w.writerow({k: r.get(k, "") for k in fields})


def totals(path):
    if not os.path.exists(path):
        return None
    with open(path, newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("status") == "closed" and r.get("pnl_usd") not in ("", None)]
    if not rows:
        return {"n": 0}
    pnl = [float(r["pnl_usd"]) for r in rows]
    rs = [float(r["R"]) for r in rows if r.get("R")]
    preds = [float(r["pred_sim_R"]) for r in rows if r.get("pred_sim_R") and r.get("R")]
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p < 0]
    return {"n": len(rows), "win_rate": len(wins) / len(rows), "total_pnl": sum(pnl),
            "avg_R": sum(rs) / len(rs) if rs else None,
            "avg_pred_R": sum(preds) / len(preds) if preds else None,
            "profit_factor": (sum(wins) / -sum(losses)) if losses else None,
            "by_exit": collections.Counter(r["exit_type"] for r in rows)}


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--date", default=at.ny_now().strftime("%Y-%m-%d"))
    p.add_argument("--project", default=os.path.join(os.path.dirname(HERE), "trading"))
    a = p.parse_args(argv)
    os.chdir(a.project)
    day = a.date
    jdir = os.path.join("trader", "journal")
    lg = parse_log(at.LOG, day)
    cfg, auto = at.load_config()

    bot_syms = {s for _, s, _ in lg["buys"]}
    by = fills_for(at.Alpaca(bool(cfg.get("paper", True))), day, bot_syms) if bot_syms else {}
    trades = [trade_row(day, s, by.get(s, []), lg["passes"].get(s), t)
              for t, s, _ in lg["buys"]]
    rewrite_csv(os.path.join(jdir, "trades.csv"), TRADE_FIELDS, trades, day)

    gates = collections.Counter(bucket(w) for _, _, w in lg["skips"])
    gates.update(bucket(w) for _, _, w in lg["nos"])
    gate_rows = [{"date": day, "gate": g, "count": n} for g, n in sorted(gates.items())]
    rewrite_csv(os.path.join(jdir, "gates.csv"), ["date", "gate", "count"], gate_rows, day)

    tot = totals(os.path.join(jdir, "trades.csv"))
    L = ["# Autopilot review %s" % day, "",
         "Settings at review time: min_sim_avg_R %s, min_history_avg_R %s, min_history_trades %s, max loss $%s/trade, $%s/day." % (
             auto["min_sim_avg_R"], auto["min_history_avg_R"], auto["min_history_trades"],
             cfg.get("max_loss_per_trade_usd"), cfg.get("max_daily_loss_usd")), "",
         "## Trades (%d)" % len(trades)]
    if trades:
        L.append("| Symbol | In | Qty | Entry | Stop | Target | Exit | How | P&L | R | Predicted sim R | Past R |")
        L.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
        for t in trades:
            L.append("| %(symbol)s | %(entry_time)s | %(qty)s | %(entry)s | %(stop)s | %(target)s | %(exit)s | "
                     "%(exit_type)s | %(pnl_usd)s | %(R)s | %(pred_sim_R)s | %(pred_past_R)s |" % t)
    else:
        L.append("No trades.")
    L += ["", "## Passed every gate (%d)" % len(lg["passes"])]
    L += ["- %s %s: exit %s, sim %+.2fR, target %d%%, past %+.2fR over %d" % (
        v["time"], s, v["exit_plan"], v["sim"], v["p_target"] * 100, v["past"], v["past_n"])
        for s, v in lg["passes"].items()] or ["None."]
    L += ["", "## Not placed after passing (%d)" % len(lg["nos"])]
    L += ["- %s %s: %s" % (t, s, w[:160]) for t, s, w in lg["nos"]] or ["None."]
    L += ["", "## What stopped the rest"]
    L += ["- %s: %d" % (g, n) for g, n in gates.most_common()] or ["Nothing scanned."]
    seen = {}
    for t, s, w in lg["skips"]:
        if not w.startswith("entry:"):
            seen[s] = (t, w)
    if seen:
        L += ["", "Final skip per symbol:"] + ["- %s %s: %s" % (t, s, w[:160]) for s, (t, w) in seen.items()]
    L += ["", "## Errors (%d)" % len(lg["errors"])]
    L += ["- %s %s" % (t, m[:160]) for t, m in lg["errors"][:10]] or ["None."]
    L += ["", "## Running totals (all closed bot trades)"]
    if tot and tot["n"]:
        L.append("- %d trades, win rate %.0f%%, total P&L $%.2f, avg R %s, avg predicted sim R %s, profit factor %s" % (
            tot["n"], tot["win_rate"] * 100, tot["total_pnl"],
            "%.3f" % tot["avg_R"] if tot["avg_R"] is not None else "n/a",
            "%.3f" % tot["avg_pred_R"] if tot["avg_pred_R"] is not None else "n/a",
            "%.2f" % tot["profit_factor"] if tot["profit_factor"] is not None else "n/a"))
        L.append("- exits: " + ", ".join("%s %d" % kv for kv in tot["by_exit"].most_common()))
    else:
        L.append("- no closed trades yet")
    if any(t["status"] == "open" for t in trades):
        L += ["", "**WARNING: a bot position is still open after the session. Check it now.**"]
    report = "\n".join(L) + "\n"
    os.makedirs(os.path.join(jdir, "days"), exist_ok=True)
    with open(os.path.join(jdir, "days", day + ".md"), "w", encoding="utf-8") as f:
        f.write(report)
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
