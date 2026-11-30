#!/usr/bin/env python3
"""P&L report for the autopilot's Alpaca account.

    python pnl.py                  # writes trader/pnl.html and trader/pnl.json
    python pnl.py --days 90        # longer history (default 30 days)
    python pnl.py --open           # and open it in the browser

Pulls daily equity (portfolio history), today's 5-minute equity, and every fill,
pairs fills into round-trip trades (first in, first out), and draws it all in one
self-contained page. Read only: it never places or cancels anything.
Run from the folder that holds trader/ (autotrade.py runs it after each session).
"""
import argparse
import datetime
import json
import os
import sys
import webbrowser
from collections import defaultdict, deque

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autotrade as at  # noqa: E402  (Alpaca client, config, New York time)

OUT_HTML = "trader/pnl.html"
OUT_JSON = "trader/pnl.json"


def ny_date(ts):
    """Unix seconds -> New York date string."""
    utc = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).replace(tzinfo=None)
    # same DST rule as autotrade.ny_now
    y = utc.year
    mar = datetime.datetime(y, 3, 8)
    dst_start = mar + datetime.timedelta(days=(6 - mar.weekday()) % 7, hours=7)
    nov = datetime.datetime(y, 11, 1)
    dst_end = nov + datetime.timedelta(days=(6 - nov.weekday()) % 7, hours=6)
    off = -4 if dst_start <= utc < dst_end else -5
    return utc + datetime.timedelta(hours=off)


def history(api, period, timeframe):
    h = api.call("GET", "/v2/account/portfolio/history?period=%s&timeframe=%s&intraday_reporting=market_hours"
                 % (period, timeframe))
    pts = []
    for ts, eq in zip(h.get("timestamp") or [], h.get("equity") or []):
        if eq is not None and eq > 0:
            pts.append((ts, float(eq)))
    return pts


def fills(api, after):
    out, page = [], None
    while True:
        q = "/v2/account/activities/FILL?direction=asc&page_size=100&after=%s" % after
        if page:
            q += "&page_token=%s" % page
        rows = api.call("GET", q) or []
        out += rows
        if len(rows) < 100:
            return out
        page = rows[-1]["id"]


def round_trips(rows):
    """FIFO-pair buys and sells per symbol into closed trades."""
    lots = defaultdict(deque)          # symbol -> deque of [qty, price, time] (long lots)
    trades = []
    for r in rows:
        sym, qty, px = r["symbol"], float(r["qty"]), float(r["price"])
        t = r.get("transaction_time", "")
        if r["side"] == "buy":
            lots[sym].append([qty, px, t])
            continue
        left = qty
        while left > 1e-9 and lots[sym]:
            lot = lots[sym][0]
            q = min(left, lot[0])
            trades.append({"symbol": sym, "qty": q, "entry": lot[1], "exit": px,
                           "opened": lot[2], "closed": t, "pnl": round(q * (px - lot[1]), 2)})
            lot[0] -= q
            left -= q
            if lot[0] <= 1e-9:
                lots[sym].popleft()
    open_pos = [{"symbol": s, "qty": sum(l[0] for l in d), "entry": d[0][1]} for s, d in lots.items() if d]
    return trades, open_pos


def build(days):
    cfg, _ = at.load_config()
    api = at.Alpaca(bool(cfg.get("paper", True)))
    daily = history(api, "%dD" % max(days, 1) if days < 30 else "%dM" % max(1, round(days / 30)), "1D")
    intraday = history(api, "1D", "5Min")
    since = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    trades, open_pos = round_trips(fills(api, since))

    base = daily[0][1] if daily else 0.0
    d_rows = []
    prev = base
    for ts, eq in daily:
        d_rows.append({"date": ny_date(ts).strftime("%Y-%m-%d"), "equity": round(eq, 2),
                       "day": round(eq - prev, 2), "total": round(eq - base, 2)})
        prev = eq
    i_base = intraday[0][1] if intraday else 0.0
    i_rows = [{"time": ny_date(ts).strftime("%H:%M"), "pnl": round(eq - i_base, 2)} for ts, eq in intraday]

    wins = [t for t in trades if t["pnl"] > 0]
    data = {
        "generated": at.ny_now().strftime("%Y-%m-%d %H:%M ET"),
        "account": "PAPER" if cfg.get("paper", True) else "LIVE",
        "days": days,
        "daily": d_rows,
        "intraday": i_rows,
        "trades": trades[::-1],
        "open": open_pos,
        "summary": {
            "total": round(sum(t["pnl"] for t in trades), 2),
            "equity_change": d_rows[-1]["total"] if d_rows else 0.0,
            "today": i_rows[-1]["pnl"] if i_rows else 0.0,
            "trades": len(trades),
            "win_rate": round(100.0 * len(wins) / len(trades), 1) if trades else None,
            "best": max((t["pnl"] for t in trades), default=None),
            "worst": min((t["pnl"] for t in trades), default=None),
            "max_daily_loss": cfg.get("max_daily_loss_usd"),
        },
    }
    return data


HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Autopilot P&amp;L</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>
:root{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1b;--mute:#6b6b66;--line:#e4e4df;--up:#1a7f4b;--down:#c23b3b;--accent:#2f5fd0}
@media (prefers-color-scheme:dark){:root{--bg:#141413;--card:#1e1e1c;--ink:#ecebe6;--mute:#9a9a93;--line:#2e2e2b;--up:#3fbf7f;--down:#ef6b6b;--accent:#7c9cff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:1060px;margin:0 auto;padding:24px 16px 48px}
h1{font-size:22px;margin:0 0 4px}.sub{color:var(--mute);font-size:13px;margin-bottom:20px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:16px}
.tile,.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.tile .k{color:var(--mute);font-size:12px;text-transform:uppercase;letter-spacing:.04em}
.tile .v{font-size:22px;font-weight:600;margin-top:4px;font-variant-numeric:tabular-nums}
.up{color:var(--up)}.down{color:var(--down)}
.card{margin-bottom:16px}.card h2{font-size:15px;margin:0 0 10px}
.chart{position:relative;height:280px}
table{width:100%;border-collapse:collapse;font-size:13px;font-variant-numeric:tabular-nums}
th,td{text-align:right;padding:6px 8px;border-bottom:1px solid var(--line)}th:first-child,td:first-child{text-align:left}
th{color:var(--mute);font-weight:500}.empty{color:var(--mute);padding:12px 0}
.wrap{overflow-x:auto}
</style></head><body><main>
<h1>Autopilot P&amp;L</h1>
<div class="sub" id="sub"></div>
<div class="tiles" id="tiles"></div>
<div class="card"><h2>Account P&amp;L over time</h2><div class="chart"><canvas id="cum"></canvas></div></div>
<div class="card"><h2>P&amp;L by day</h2><div class="chart"><canvas id="day"></canvas></div></div>
<div class="card"><h2>Today, every 5 minutes</h2><div class="chart"><canvas id="intra"></canvas></div></div>
<div class="card"><h2>Closed trades</h2><div class="wrap" id="trades"></div></div>
<div class="card"><h2>Still open</h2><div class="wrap" id="open"></div></div>
</main>
<script>
const D = __DATA__;
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const usd = v => v == null ? "–" : (v < 0 ? "-$" : "$") + Math.abs(v).toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2});
const cls = v => v > 0 ? "up" : v < 0 ? "down" : "";
document.getElementById("sub").textContent = D.account + " account · last " + D.days + " days · updated " + D.generated;
const S = D.summary;
const tiles = [["Account change", S.equity_change, true], ["Today", S.today, true], ["Closed trades P&L", S.total, true],
  ["Trades", S.trades], ["Win rate", S.win_rate == null ? "–" : S.win_rate + "%"], ["Best / worst", usd(S.best) + " / " + usd(S.worst)]];
document.getElementById("tiles").innerHTML = tiles.map(([k, v, m]) =>
  `<div class="tile"><div class="k">${k}</div><div class="v ${m ? cls(v) : ""}">${m ? usd(v) : v}</div></div>`).join("");
Chart.defaults.color = css("--mute"); Chart.defaults.borderColor = css("--line"); Chart.defaults.font.family = "system-ui,sans-serif";
const money = {ticks:{callback:v => usd(v)}};
const tip = {callbacks:{label:c => usd(c.parsed.y)}};
new Chart(cum, {type:"line", data:{labels:D.daily.map(r => r.date), datasets:[{data:D.daily.map(r => r.total),
  borderColor:css("--accent"), backgroundColor:css("--accent") + "22", fill:true, tension:.25, pointRadius:2}]},
  options:{maintainAspectRatio:false, plugins:{legend:{display:false}, tooltip:tip}, scales:{y:money}}});
new Chart(day, {type:"bar", data:{labels:D.daily.map(r => r.date), datasets:[{data:D.daily.map(r => r.day),
  backgroundColor:D.daily.map(r => r.day < 0 ? css("--down") : css("--up"))}]},
  options:{maintainAspectRatio:false, plugins:{legend:{display:false}, tooltip:tip}, scales:{y:money}}});
new Chart(intra, {type:"line", data:{labels:D.intraday.map(r => r.time), datasets:[{data:D.intraday.map(r => r.pnl),
  borderColor:css("--accent"), pointRadius:0, tension:.2}]},
  options:{maintainAspectRatio:false, plugins:{legend:{display:false}, tooltip:tip}, scales:{y:money}}});
const tbl = (rows, cols, empty) => rows.length ? "<table><tr>" + cols.map(c => `<th>${c[0]}</th>`).join("") + "</tr>" +
  rows.map(r => "<tr>" + cols.map(c => `<td class="${c[2] ? cls(r[c[1]]) : ""}">${c[3] ? c[3](r[c[1]]) : r[c[1]]}</td>`).join("") + "</tr>").join("") +
  "</table>" : `<div class="empty">${empty}</div>`;
const when = s => s ? s.replace("T", " ").slice(0, 16) : "";
document.getElementById("trades").innerHTML = tbl(D.trades, [["Symbol","symbol"],["Shares","qty"],["Entry","entry",0,usd],
  ["Exit","exit",0,usd],["P&L","pnl",1,usd],["Opened (UTC)","opened",0,when],["Closed (UTC)","closed",0,when]], "No closed trades yet.");
document.getElementById("open").innerHTML = tbl(D.open, [["Symbol","symbol"],["Shares","qty"],["Entry","entry",0,usd]], "Nothing open.");
</script></body></html>
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--open", action="store_true")
    ap.add_argument("--project", default=".")
    a = ap.parse_args()
    os.chdir(a.project)
    try:
        data = build(a.days)
    except at.AutoError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 1
    at.write_json(OUT_JSON, data)
    with open(OUT_HTML, "w", encoding="utf-8") as f:
        f.write(HTML.replace("__DATA__", json.dumps(data).replace("</", "<\\/")))
    s = data["summary"]
    print("P&L: account %+.2f over %d days, today %+.2f, %d closed trades -> %s"
          % (s["equity_change"], a.days, s["today"], s["trades"], os.path.abspath(OUT_HTML)))
    if a.open:
        webbrowser.open("file:///" + os.path.abspath(OUT_HTML).replace("\\", "/"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
