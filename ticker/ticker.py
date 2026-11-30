#!/usr/bin/env python3
"""Live console ticker for the bot's 8 symbols. Read-only: Alpaca market data + paper positions.
Keys come from ALPACA_API_KEY / ALPACA_SECRET_KEY env vars (never printed). Ctrl+C to stop.

    python ticker.py            # refresh every 5 s
    python ticker.py 10         # refresh every 10 s
"""
import json, os, sys, time, urllib.request
from datetime import datetime, timedelta, timezone

SYMS = ["TSLA", "NVDA", "AMD", "AAPL", "META", "AMZN", "MSFT", "PLTR"]
DATA = "https://data.alpaca.markets/v2/stocks/snapshots?feed=iex&symbols=" + ",".join(SYMS)
PAPER = "https://paper-api.alpaca.markets"
HDR = {"APCA-API-KEY-ID": os.environ.get("ALPACA_API_KEY", ""),
       "APCA-API-SECRET-KEY": os.environ.get("ALPACA_SECRET_KEY", "")}
G, R, D, B, X = "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m"
os.system("")  # turn on ANSI colours in the Windows console


def get(url):
    return json.loads(urllib.request.urlopen(urllib.request.Request(url, headers=HDR), timeout=15).read())


def et_now():
    # US Eastern: EST (UTC-5) Nov-Mar, EDT (UTC-4) otherwise; good enough for a display clock
    u = datetime.now(timezone.utc)
    return u - timedelta(hours=5 if u.month in (11, 12, 1, 2) or (u.month == 3 and u.day < 8) else 4)


def money(v):
    return ("-$" if v < 0 else "$") + "{:,.2f}".format(abs(v))


def balance(acct):
    """The account section: equity, today's change, cash, buying power."""
    try:
        eq = float(acct["equity"]); last = float(acct.get("last_equity") or eq)
        cash = float(acct["cash"]); bp = float(acct["buying_power"])
        mv = float(acct.get("long_market_value") or 0) + float(acct.get("short_market_value") or 0)
    except (KeyError, TypeError, ValueError):
        return "%sACCOUNT  balance unavailable%s\n\n" % (D, X)
    day = eq - last
    pct = day / last * 100 if last else 0.0
    col = G if day >= 0 else R
    return ("%sACCOUNT%s %s(%s)%s\n"
            "  equity %s%s%s   today %s%s (%+.2f%%)%s   cash %s   in positions %s   buying power %s\n\n"
            % (B, X, D, acct.get("account_number", "paper"), X,
               B, money(eq), X, col, ("+" if day >= 0 else "") + money(day), pct, X,
               money(cash), money(mv), money(bp)))


def frame(snaps, pos, clock, tape_off, acct=None):
    out = ["\033[H\033[2J"]
    state = "OPEN" if clock.get("is_open") else "CLOSED"
    out.append("%sBOT TICKER%s   %s ET   market %s   %s(IEX feed, paper positions)%s\n\n"
               % (B, X, et_now().strftime("%a %H:%M:%S"), (G if state == "OPEN" else R) + state + X, D, X))
    if acct is not None:
        out.append(balance(acct))
    tape = []
    out.append("%-6s %10s %8s %8s %10s %10s %10s %11s  %s\n"
               % ("SYM", "LAST", "CHG", "CHG%", "OPEN", "HIGH", "LOW", "VOLUME", "POSITION"))
    for s in SYMS:
        sn = snaps.get(s) or {}
        last = (sn.get("latestTrade") or {}).get("p")
        prev = (sn.get("prevDailyBar") or {}).get("c")
        day = sn.get("dailyBar") or {}
        if last is None or not prev:
            out.append("%-6s %10s\n" % (s, "n/a")); continue
        chg = last - prev; pct = chg / prev * 100
        col = G if chg >= 0 else R
        arrow = "▲" if chg >= 0 else "▼"
        p = pos.get(s)
        ptxt = ""
        if p:
            upl = float(p["unrealized_pl"])
            ptxt = "%s %s @ %.2f  %s%+.2f%s" % (p["qty"], p["side"], float(p["avg_entry_price"]),
                                                G if upl >= 0 else R, upl, X)
        out.append("%s%-6s%s %10.2f %s%+8.2f %+7.2f%%%s %10s %10s %10s %11s  %s\n"
                   % (B, s, X, last, col, chg, pct, X,
                      "%.2f" % day["o"] if day.get("o") else "-", "%.2f" % day["h"] if day.get("h") else "-",
                      "%.2f" % day["l"] if day.get("l") else "-", "{:,}".format(int(day.get("v", 0))), ptxt))
        tape.append("%s%s %.2f %s%+.2f%%%s" % (B, s, last, col + arrow, pct, X))
    if pos:
        tot = sum(float(p["unrealized_pl"]) for p in pos.values())
        out.append("\nopen P/L %s%+.2f%s\n" % (G if tot >= 0 else R, tot, X))
    # scrolling tape: rotate the symbols one step per refresh
    if tape:
        k = tape_off % len(tape)
        out.append("\n" + "   •   ".join(tape[k:] + tape[:k]) + "\n")
    out.append("\n%sCtrl+C to stop. Run this in its own window; never close the bot's window.%s\n" % (D, X))
    sys.stdout.write("".join(out)); sys.stdout.flush()


def main():
    if not HDR["APCA-API-KEY-ID"] or not HDR["APCA-API-SECRET-KEY"]:
        sys.exit("ALPACA_API_KEY / ALPACA_SECRET_KEY are not set in this window's environment.")
    every = float(sys.argv[1]) if len(sys.argv) > 1 else 5
    n = 0
    while True:
        try:
            snaps = get(DATA)
            pos = {p["symbol"]: p for p in get(PAPER + "/v2/positions") if p["symbol"] in SYMS}
            clock = get(PAPER + "/v2/clock")
            acct = get(PAPER + "/v2/account")
            frame(snaps, pos, clock, n, acct)
        except Exception as e:  # keep running through network blips
            sys.stdout.write("\n%s%s fetch failed: %s, retrying%s\n" % (R, et_now().strftime("%H:%M:%S"), type(e).__name__, X))
        n += 1
        time.sleep(every)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print(X)
