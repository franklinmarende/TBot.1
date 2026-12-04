"""Download 5-minute stock bars from Alpaca's market-data API and cache them. READ ONLY:
it calls only GET /v2/stocks/bars on data.alpaca.markets, never the trading API.

Keys come from the ALPACA_API_KEY / ALPACA_SECRET_KEY environment variables, the same ones the
autopilot uses. They are never printed or written anywhere.

    python alpaca_bars.py --symbols AMD,INTC --start 2024-01-01 --end 2026-12-03
    python alpaca_bars.py --config            # the autopilot's 20 symbols plus SPY and QQQ

Cache: cache/alpaca5m/<SYMBOL>.json, a list of [utc_iso, o, h, l, c, v]. A second run only
fetches the days after the last cached bar.
"""
import argparse, datetime, json, os, sys, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache", "alpaca5m")
CONFIG = os.path.join(HERE, "..", "trader", "config.json")
URL = "https://data.alpaca.markets/v2/stocks/bars"


def _headers():
    key, sec = os.environ.get("ALPACA_API_KEY", ""), os.environ.get("ALPACA_SECRET_KEY", "")
    if not key or not sec:
        sys.exit("set ALPACA_API_KEY and ALPACA_SECRET_KEY as environment variables")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec, "Accept": "application/json"}


def fetch(symbols, start, end, feed="sip"):
    """-> {symbol: [[t, o, h, l, c, v], ...]} for start..end (ISO dates)."""
    out = {s: [] for s in symbols}
    token = None
    while True:
        q = {"symbols": ",".join(symbols), "timeframe": "5Min", "start": start + "T00:00:00Z",
             "end": end + "T23:59:59Z", "limit": 10000, "adjustment": "split", "feed": feed}
        if token:
            q["page_token"] = token
        req = urllib.request.Request(URL + "?" + urllib.parse.urlencode(q), headers=_headers())
        for i in range(5):
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    data = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                if e.code == 429 or e.code >= 500:
                    time.sleep(3 * (i + 1))
                    continue
                raise SystemExit("Alpaca data %s: %s" % (e.code, e.read().decode("utf-8", "replace")[:200]))
            except (urllib.error.URLError, TimeoutError, OSError):
                time.sleep(3 * (i + 1))
        else:
            raise SystemExit("Alpaca data: gave up after 5 tries")
        for s, bars in (data.get("bars") or {}).items():
            out[s] += [[b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]] for b in bars]
        token = data.get("next_page_token")
        if not token:
            return out


def _rth(bar):
    """True for a bar starting 9:30-15:55 New York (regular hours), DST-aware without tz data."""
    t = datetime.datetime.strptime(bar[0][:16], "%Y-%m-%dT%H:%M")
    y = t.year
    mar = datetime.date(y, 3, 8)
    nov = datetime.date(y, 11, 1)
    dst = (mar + datetime.timedelta(days=(6 - mar.weekday()) % 7)) <= t.date() < \
          (nov + datetime.timedelta(days=(6 - nov.weekday()) % 7))
    m = (t.hour - (4 if dst else 5)) * 60 + t.minute
    return 570 <= m < 960


def update(symbols, start, end, feed="sip", rth_only=False):
    """rth_only keeps regular-hours bars only (about 40% of the file size)."""
    os.makedirs(CACHE, exist_ok=True)
    for s in symbols:
        path = os.path.join(CACHE, s + ".json")
        have = json.load(open(path)) if os.path.exists(path) else []
        frm = start
        if have:
            last = have[-1][0][:10]
            frm = (datetime.date.fromisoformat(last) + datetime.timedelta(days=1)).isoformat()
        if frm > end:
            print("%-6s up to date (%d bars)" % (s, len(have)))
            continue
        got = fetch([s], frm, end, feed)[s]
        if rth_only:
            got = [b for b in got if _rth(b)]
        have += got
        json.dump(have, open(path, "w"))
        print("%-6s +%d bars, %d total, %s .. %s" % (s, len(got), len(have),
                                                     have[0][0][:10] if have else "-",
                                                     have[-1][0][:10] if have else "-"))


def load(symbol):
    path = os.path.join(CACHE, symbol + ".json")
    return json.load(open(path)) if os.path.exists(path) else []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="")
    ap.add_argument("--config", action="store_true", help="the autopilot's symbols plus SPY, QQQ")
    ap.add_argument("--start", default="2024-01-01")
    ap.add_argument("--end", default=(datetime.date.today() - datetime.timedelta(days=1)).isoformat())
    ap.add_argument("--feed", default="sip")
    a = ap.parse_args()
    syms = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    if a.config:
        cfg = json.load(open(CONFIG))
        syms += cfg["autotrade"]["symbols"] + ["SPY", "QQQ"]
    if not syms:
        ap.error("give --symbols or --config")
    update(list(dict.fromkeys(syms)), a.start, a.end, a.feed)


if __name__ == "__main__":
    main()
