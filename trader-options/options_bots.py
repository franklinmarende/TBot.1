"""Options bots: adapted versions of Alpaca's options-wheel and gamma-scalping examples.

  https://github.com/alpacahq/options-wheel     (Apache-2.0)
  https://github.com/alpacahq/gamma-scalping    (MIT)

Both run beside the day-trading autopilot, never inside it: they hold positions for days or weeks
and trade options, which the autopilot's risk check blocks.

MODES (config "mode"):
  shadow  (default)  Places NO orders. Reads live Alpaca quotes and keeps a simulated portfolio:
                     it buys at the ask and sells at the bid, and settles expiries and assignments
                     itself. Safe to run on any keys, because only GET requests are made.
  paper              Real orders on a SEPARATE Alpaca paper account. It needs ALPACA_OPTIONS_API_KEY
                     and ALPACA_OPTIONS_SECRET_KEY. It refuses to run unless that account is a paper
                     account (number starts "PA") and is not one of "forbid_accounts" (the
                     autopilot's account).

Changes from the originals:
  wheel  - applies the 7-21 day expiry window the original defines but never uses; uses one
           consistent yield formula; skips wide quotes; takes profit at 50% of the premium; stops
           out when the option costs 3x the premium; sells at the bid, not with a market order;
           sizes to its own budget.
  gamma  - adds the exit the original lacks: take profit, a max loss, and closing at 7 days to
           expiry. Caps the premium; hedges at most once a minute within a share band; computes
           greeks from Black-Scholes, because the free options feed has none.
  both   - kill switch file options/STOP; a log; per-bot state; never prints keys.

    python options_bots.py run --loop    # every minute in market hours (wheel every 30 min)
    python options_bots.py once          # one cycle of both bots
    python options_bots.py status        # positions and P&L
    (run from the trading folder, or pass --project)
    --bot-dir options_v1                 # a second wheel with its own config, state, log and STOP
                                         # file (default "options": the live wheel)
"""
import argparse, datetime, json, math, os, sys, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TRADE_PAPER = "https://paper-api.alpaca.markets"
DATA = "https://data.alpaca.markets"
CONFIG = "options/config.json"
STATE_DIR = "options/state"
LOG = "options/state/options.log"
HEARTBEAT = "options/state/heartbeat.json"
STOP_FILE = "options/STOP"


def set_bot_dir(d):
    """Point config, state, log, heartbeat and kill switch at another bot folder (e.g. options_v1),
    so a second wheel runs from the same code on its own account without touching the first."""
    global CONFIG, STATE_DIR, LOG, HEARTBEAT, STOP_FILE
    d = d.strip("/\\") or "options"
    CONFIG, STATE_DIR, STOP_FILE = d + "/config.json", d + "/state", d + "/STOP"
    LOG, HEARTBEAT = STATE_DIR + "/options.log", STATE_DIR + "/heartbeat.json"
R_FREE = 0.04

DEFAULTS = {
    "mode": "shadow",
    "forbid_accounts": ["PA3ZEPONQ"],
    # environment variables that hold the paper account's keys (mode "paper")
    "alpaca_key_env": "ALPACA_OPTIONS_API_KEY",
    "alpaca_secret_env": "ALPACA_OPTIONS_SECRET_KEY",
    # phone alerts (ntfy, same AUTOPILOT_NTFY_TOPIC as the autopilot), paper mode only
    "alerts": True,
    "loop_every_seconds": 60,
    "wheel": {
        "enabled": True,
        "symbols": ["F", "SOFI", "BAC", "INTC", "T", "PFE", "KO", "CSCO", "NU", "HOOD", "UBER", "WFC"],
        "budget_usd": 20000, "delta_min": 0.15, "delta_max": 0.30, "dte_min": 7, "dte_max": 21,
        "open_interest_min": 100, "yield_min": 0.04, "yield_max": 1.0, "score_min": 0.05,
        "max_spread_pct": 25, "take_profit_pct": 50, "stop_loss_multiple": 3.0, "run_every_minutes": 30,
        "max_per_symbol_usd": 0,    # 0 = budget / number of symbols
        "max_contracts": 10,        # per order
        "max_sector_pct": 25,       # P-13: cash per sector, % of the budget
        "max_delta_pct": 30,        # P-13: the book's long-stock equivalent, % of the budget
    },
    "gamma": {
        "enabled": True, "underlying": "SPY", "dte_min": 30, "dte_max": 60, "open_interest_min": 100,
        "max_premium_usd": 4000, "max_loss_usd": 600, "take_profit_pct": 25, "exit_dte": 7,
        "theta_weight": 1.0, "hedge_band_shares": 20, "hedge_min_seconds": 60, "max_hedge_shares": 300,
    },
}


class BotError(Exception):
    pass


# ---------------------------------------------------------------- small helpers
def ny_now():
    """New York time without tzdata: US DST = second Sunday of March to first Sunday of November."""
    utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    y = utc.year
    mar = datetime.datetime(y, 3, 8 + (6 - datetime.date(y, 3, 8).weekday()) % 7, 7)
    nov = datetime.datetime(y, 11, 1 + (6 - datetime.date(y, 11, 1).weekday()) % 7, 6)
    return utc - datetime.timedelta(hours=4 if mar <= utc < nov else 5)


def log(msg):
    line = "%s  %s" % (ny_now().strftime("%Y-%m-%d %H:%M:%S ET"), msg)
    print(line, flush=True)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def env_value(name):
    """An environment variable; on Windows also the user's saved one (HKCU\\Environment), so a key
    saved after Task Scheduler started is still found. Never logged."""
    if name in os.environ or os.name != "nt":      # set in this process (even empty): that wins
        return os.environ.get(name, "")
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return str(winreg.QueryValueEx(k, name)[0] or "")
    except OSError:
        return ""


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def load_config():
    cfg = json.loads(json.dumps(DEFAULTS))
    user = read_json(CONFIG, {}) or {}
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    return cfg


def parse_occ(sym):
    """'F261211P00005000' -> ('F', date(2026,12,11), 'put', 5.0)"""
    root, rest = sym[:-15], sym[-15:]
    exp = datetime.date(2000 + int(rest[:2]), int(rest[2:4]), int(rest[4:6]))
    return root, exp, "call" if rest[6] == "C" else "put", int(rest[7:]) / 1000.0


# ---------------------------------------------------------------- Black-Scholes
def _ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _npdf(x):
    return math.exp(-x * x / 2) / math.sqrt(2 * math.pi)


def bs(S, K, T, sigma, kind, r=R_FREE):
    """price, delta, gamma, theta (per day) of a European option."""
    T = max(T, 1e-6)
    sigma = max(sigma, 1e-4)
    d1 = (math.log(S / K) + (r + sigma * sigma / 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    if kind == "call":
        price = S * _ncdf(d1) - K * math.exp(-r * T) * _ncdf(d2)
        delta = _ncdf(d1)
        theta = -S * _npdf(d1) * sigma / (2 * math.sqrt(T)) - r * K * math.exp(-r * T) * _ncdf(d2)
    else:
        price = K * math.exp(-r * T) * _ncdf(-d2) - S * _ncdf(-d1)
        delta = _ncdf(d1) - 1
        theta = -S * _npdf(d1) * sigma / (2 * math.sqrt(T)) + r * K * math.exp(-r * T) * _ncdf(-d2)
    gamma = _npdf(d1) / (S * sigma * math.sqrt(T))
    return price, delta, gamma, theta / 365.0


def implied_vol(price, S, K, T, kind):
    intrinsic = max(0.0, S - K) if kind == "call" else max(0.0, K - S)
    if price <= intrinsic + 1e-4:
        return 0.05
    lo, hi = 0.01, 5.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if bs(S, K, T, mid, kind)[0] > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def greeks(q, S, today):
    """Adds iv/delta/gamma/theta to a quote dict {symbol, bid, ask, strike, exp, kind}."""
    T = max((q["exp"] - today).days, 0.5) / 365.0
    mid = (q["bid"] + q["ask"]) / 2 if q["bid"] > 0 else q["ask"] / 2
    iv = implied_vol(mid, S, q["strike"], T, q["kind"])
    _, d, g, th = bs(S, q["strike"], T, iv, q["kind"])
    q.update(iv=iv, delta=d, gamma=g, theta=th, dte=(q["exp"] - today).days, mid=mid)
    return q


# ---------------------------------------------------------------- Alpaca (GET-only market data)
class Http:
    def __init__(self, key, secret):
        self.key, self.secret = key, secret

    def call(self, method, url, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "APCA-API-KEY-ID": self.key, "APCA-API-SECRET-KEY": self.secret,
            "Content-Type": "application/json", "Accept": "application/json"})
        tries = 3 if method == "GET" else 1
        for i in range(tries):
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    raw = r.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                msg = e.read().decode("utf-8", "replace")[:300]
                if (e.code >= 500 or e.code == 429) and i + 1 < tries:
                    time.sleep(2 * (i + 1))
                    continue
                raise BotError("Alpaca %s %s -> %s %s" % (method, url.split("?")[0], e.code, msg))
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                if i + 1 < tries:
                    time.sleep(2 * (i + 1))
                    continue
                raise BotError("cannot reach Alpaca (%s %s): %s" % (method, url.split("?")[0], e))


class Market:
    """Read-only: clock, stock prices, option chains with quotes."""

    def __init__(self, http):
        self.http = http

    def clock(self):
        return self.http.call("GET", TRADE_PAPER + "/v2/clock")

    def price(self, sym):
        t = self.http.call("GET", DATA + "/v2/stocks/%s/trades/latest?feed=iex" % sym)
        return float(t["trade"]["p"])

    def chain(self, underlying, kind, dte_min, dte_max, today):
        q = {"underlying_symbols": underlying, "type": kind, "limit": 1000,
             "expiration_date_gte": (today + datetime.timedelta(dte_min)).isoformat(),
             "expiration_date_lte": (today + datetime.timedelta(dte_max)).isoformat()}
        contracts, token = {}, None
        while True:
            url = TRADE_PAPER + "/v2/options/contracts?" + urllib.parse.urlencode(dict(q, **({"page_token": token} if token else {})))
            r = self.http.call("GET", url)
            for c in r.get("option_contracts") or []:
                contracts[c["symbol"]] = int(float(c.get("open_interest") or 0))
            token = r.get("next_page_token")
            if not token:
                break
        return self.quotes(underlying, kind, q["expiration_date_gte"], q["expiration_date_lte"], contracts)

    def quotes(self, underlying, kind, gte, lte, oi):
        out, token = [], None
        while True:
            p = {"feed": "indicative", "type": kind, "limit": 1000,
                 "expiration_date_gte": gte, "expiration_date_lte": lte}
            if token:
                p["page_token"] = token
            r = self.http.call("GET", DATA + "/v1beta1/options/snapshots/%s?%s" % (underlying, urllib.parse.urlencode(p)))
            for sym, s in (r.get("snapshots") or {}).items():
                lq = s.get("latestQuote") or {}
                _, exp, k, strike = parse_occ(sym)
                out.append(dict(symbol=sym, bid=float(lq.get("bp") or 0), ask=float(lq.get("ap") or 0),
                                strike=strike, exp=exp, kind=k, oi=oi.get(sym, 0)))
            token = r.get("next_page_token")
            if not token:
                break
        return out

    def option_quote(self, sym):
        r = self.http.call("GET", DATA + "/v1beta1/options/snapshots?feed=indicative&symbols=%s" % sym)
        lq = ((r.get("snapshots") or {}).get(sym) or {}).get("latestQuote") or {}
        return float(lq.get("bp") or 0), float(lq.get("ap") or 0)


# ---------------------------------------------------------------- brokers
class ShadowBroker:
    """Simulated fills: buy at the ask, sell at the bid. state = {cash, positions, fills, realized}."""
    name = "shadow"

    def __init__(self, st):
        self.st = st
        st.setdefault("positions", {})
        st.setdefault("fills", [])
        st.setdefault("realized", 0.0)

    def positions(self):
        return self.st["positions"]

    def pending(self):
        """Shadow fills are immediate, so nothing is ever waiting."""
        return {}

    def cash(self):
        """Shadow has no account; the assignment-cover check is skipped."""
        return None

    def trade(self, sym, qty, price, note, mult=1):
        """qty > 0 buys, < 0 sells. mult=100 for options. Returns the fill price."""
        pos = self.st["positions"].get(sym, {"qty": 0, "avg": 0.0, "mult": mult})
        q0, avg = pos["qty"], pos["avg"]
        if q0 == 0 or (q0 > 0) == (qty > 0):                  # opening or adding
            new = q0 + qty
            pos["avg"] = (avg * abs(q0) + price * abs(qty)) / abs(new)
            pos["qty"] = new
        else:                                                 # reducing / closing / flipping
            closing = min(abs(qty), abs(q0)) * (1 if q0 > 0 else -1)
            self.st["realized"] += (price - avg) * closing * mult
            new = q0 + qty
            if new == 0:
                pos = None
            elif (new > 0) != (q0 > 0):
                pos = {"qty": new, "avg": price, "mult": mult}
            else:
                pos["qty"] = new
        if pos is None:
            self.st["positions"].pop(sym, None)
        else:
            pos["mult"] = mult
            self.st["positions"][sym] = pos
        self.st["fills"].append(dict(t=ny_now().strftime("%Y-%m-%d %H:%M"), sym=sym, qty=qty, price=round(price, 4), note=note))
        return price


class PaperBroker:
    """Real orders on a SEPARATE paper account, through marketable limit orders."""
    name = "paper"

    def __init__(self, http, cfg, st=None):
        self.http = http
        acct = http.call("GET", TRADE_PAPER + "/v2/account")
        num = str(acct.get("account_number") or "")
        if not num.startswith("PA"):
            raise BotError("refusing: account %s is not a paper account" % num)
        if num in cfg.get("forbid_accounts", []):
            raise BotError("refusing: %s is the autopilot's account; the options bots need their own paper account" % num)
        want = str(cfg.get("require_account") or "")
        if want and num != want:
            raise BotError("refusing: keys open account %s, this bot is locked to %s" % (num, want))
        self.n = 0
        self.st = st if st is not None else {}
        self._last_pos = {}

    def positions(self):
        out = {}
        for p in self.http.call("GET", TRADE_PAPER + "/v2/positions"):
            mult = 100 if p.get("asset_class") == "us_option" else 1
            out[p["symbol"]] = {"qty": int(float(p["qty"])), "avg": float(p["avg_entry_price"]), "mult": mult}
        self._last_pos = out
        return out

    def cash(self):
        """The paper account's cash, for the check that every short put could be assigned."""
        return float(self.http.call("GET", TRADE_PAPER + "/v2/account").get("cash") or 0)

    def pending(self):
        """Open (unfilled) orders: symbol -> signed quantity still working (+ buy, - sell).
        A limit order at the bid can sit unfilled for a while; without this the next cycle
        would place the same order again or close a position twice."""
        out = {}
        for o in self.http.call("GET", TRADE_PAPER + "/v2/orders?status=open&limit=500"):
            left = float(o.get("qty") or 0) - float(o.get("filled_qty") or 0)
            if left <= 0:
                continue
            q = int(round(left)) * (1 if o.get("side") == "buy" else -1)
            out[o["symbol"]] = out.get(o["symbol"], 0) + q
        return out

    def trade(self, sym, qty, price, note, mult=1):
        self.n += 1
        body = {"symbol": sym, "qty": str(abs(qty)), "side": "buy" if qty > 0 else "sell", "type": "limit",
                "limit_price": "%.2f" % price, "time_in_force": "day",
                "client_order_id": "ob-%s-%s-%d" % (sym, ny_now().strftime("%Y%m%d%H%M%S"), self.n)}
        o = self.http.call("POST", TRADE_PAPER + "/v2/orders", body)
        log("  order %s %s %s @ %.2f (%s): %s" % (body["side"], abs(qty), sym, price, note, o.get("status")))
        # remember it, so the next cycle can report FILLED / NOT FILLED from Alpaca's own positions
        self.st.setdefault("sent", {})[sym] = {"qty": qty, "price": price, "note": note,
                                               "before": (self._last_pos.get(sym) or {}).get("qty", 0),
                                               "t": ny_now().strftime("%Y-%m-%d %H:%M")}
        return price


# ---------------------------------------------------------------- wheel
def make_events(mkt, w):
    """P-12 earnings / ex-dividend dates (events.py), or None when the gate is off."""
    if not w.get("earnings_gate", True):
        return None
    sys.path.insert(0, HERE)
    import events
    ua = (read_json("trader/config.json", {}) or {}).get("sec_user_agent") or w.get("sec_user_agent") or ""
    return events.Events(ua, alpaca_http=getattr(mkt, "http", None))


def wheel_cycle(mkt, broker, st, w, today, now_m, close_m, after_close=False, events_src=None):
    """One turn of the wheel. Returns a list of action strings. events_src: P-12 dates (or None)."""
    acts = []
    if events_src is not None:
        sys.path.insert(0, HERE)
        import events as ev
    pos = broker.positions()
    opts = {s: p for s, p in pos.items() if p.get("mult") == 100}
    stocks = {s: p for s, p in pos.items() if p.get("mult", 1) == 1}
    meta = st.setdefault("premiums", {})                       # option symbol -> premium received

    # 1. settle what expired (shadow only: Alpaca does this itself in paper mode)
    if broker.name == "shadow":
        for sym, p in list(opts.items()):
            root, exp, kind, k = parse_occ(sym)
            if exp < today or (exp == today and after_close):
                S = mkt.price(root)
                itm = (S < k) if kind == "put" else (S > k)
                if itm and p["qty"] < 0:
                    shares = 100 * -p["qty"]
                    broker.trade(sym, -p["qty"], 0.0, "expired ITM", mult=100)
                    broker.trade(root, shares if kind == "put" else -shares, k, "assigned" if kind == "put" else "called away")
                    acts.append("%s %s at %.2f (%s)" % ("ASSIGNED" if kind == "put" else "CALLED AWAY", root, k, sym))
                else:
                    broker.trade(sym, -p["qty"], 0.0, "expired worthless", mult=100)
                    acts.append("EXPIRED worthless %s, kept $%.2f" % (sym, meta.get(sym, 0) * 100))
                meta.pop(sym, None)
        pos = broker.positions()
        opts = {s: p for s, p in pos.items() if p.get("mult") == 100}
        stocks = {s: p for s, p in pos.items() if p.get("mult", 1) == 1}
    pend = broker.pending()                                    # orders still working (paper mode)
    if broker.name == "paper":
        acts += fill_events(st, opts, stocks, pend, meta)
        acts += paper_events(st, opts, stocks, meta)
    if after_close:
        return acts
    problems = guard_problems(opts, stocks, pend, w, broker.cash())
    if problems:
        # checks against Alpaca's own records (2026-12-04): something is off, so place no new
        # puts or calls this cycle; exits of existing shorts still run, they only reduce risk
        acts.append("GUARD: no new orders: " + "; ".join(problems))

    # 2. manage open short options: take profit / stop loss
    for sym, p in list(opts.items()):
        if p["qty"] >= 0 or sym in pend:                       # a buy-back is already working
            continue
        prem = meta.get(sym, p["avg"])
        bid, ask = mkt.option_quote(sym)
        if ask <= 0:
            continue
        if ask <= prem * (1 - w["take_profit_pct"] / 100.0):
            broker.trade(sym, -p["qty"], ask, "take profit", mult=100)
            st.setdefault("closed_by_bot", []).append(sym)
            acts.append(order_word(broker) + "TAKE PROFIT %s: sold %.2f, buying back at %.2f (bid/ask %.2f/%.2f)" % (sym, prem, ask, bid, ask))
            meta.pop(sym, None)
        elif w["stop_loss_multiple"] and ask >= prem * w["stop_loss_multiple"]:   # 0 = no stop (V1)
            broker.trade(sym, -p["qty"], ask, "stop loss", mult=100)
            st.setdefault("closed_by_bot", []).append(sym)
            acts.append(order_word(broker) + "STOP LOSS %s: sold %.2f, buying back at %.2f (bid/ask %.2f/%.2f)" % (sym, prem, ask, bid, ask))
            meta.pop(sym, None)
    opts = {s: p for s, p in broker.positions().items() if p.get("mult") == 100}
    if problems:
        return acts

    # 3. covered calls on assigned stock
    for root, p in stocks.items():
        if p["qty"] < 100 or any(parse_occ(s)[0] == root and parse_occ(s)[2] == "call"
                                 for s in list(opts) + [s for s in pend if len(s) > 15]):
            continue
        S = mkt.price(root)
        best = pick(mkt.chain(root, "call", w["dte_min"], w["dte_max"], today), S, w, today, min_strike=p["avg"])
        if best and events_src is not None and w.get("exdiv_gate", True):
            why = ev.call_blocked(events_src.info(root, today), today, best["exp"])
            if why:
                acts.append("skip %s covered call: %s" % (root, why))
                best = None
        if best:
            n = p["qty"] // 100
            broker.trade(best["symbol"], -n, best["bid"], "covered call", mult=100)
            meta[best["symbol"]] = best["bid"]
            acts.append(order_word(broker) + "SELL CALL %s x%d @ %.2f (bid/ask %.2f/%.2f, delta %.2f, %dd)" % (best["symbol"], n, best["bid"], best["bid"], best.get("ask", 0), best["delta"], best["dte"]))

    # 4. cash-secured puts within the budget (no new entries in the last 30 minutes)
    if now_m > close_m - 30:
        return acts
    used = sum(parse_occ(s)[3] * 100 * -p["qty"] for s, p in opts.items() if p["qty"] < 0 and parse_occ(s)[2] == "put")
    used += sum(p["avg"] * p["qty"] for p in stocks.values() if p["qty"] > 0)
    pend_opts = {s: q for s, q in pend.items() if len(s) > 15}    # OCC symbols; stock tickers are short
    used += sum(parse_occ(s)[3] * 100 * -q for s, q in pend_opts.items() if q < 0 and parse_occ(s)[2] == "put")
    room = w["budget_usd"] - used
    busy = {parse_occ(s)[0] for s in opts} | {parse_occ(s)[0] for s in pend_opts} | set(stocks)
    cands = []
    for root in w["symbols"]:
        if root in busy:
            continue
        try:
            S = mkt.price(root)
            if S * 100 > room:
                continue
            best = pick(mkt.chain(root, "put", w["dte_min"], w["dte_max"], today), S, w, today)
        except BotError as e:
            acts.append("skip %s: %s" % (root, e))
            continue
        if best and events_src is not None:
            why = ev.put_blocked(events_src.info(root, today), today, best["exp"],
                                 int(w.get("earnings_buffer_days", 7)), w.get("earnings_unknown", "skip"))
            if why:
                acts.append("skip %s: %s" % (root, why))
                continue
        if best:
            best["S"] = S
            cands.append(best)
    per_symbol = float(w.get("max_per_symbol_usd") or 0) or w["budget_usd"] / max(1, len(w["symbols"]))
    # P-13 (owner's OK 2026-12-04): cap cash per sector and the book's total delta, because these
    # stocks tend to fall together and a falling market raises the delta of the puts already sold
    sector_cap = w["budget_usd"] * float(w.get("max_sector_pct") or 100) / 100.0
    delta_cap = w["budget_usd"] * float(w.get("max_delta_pct") or 1000) / 100.0
    by_sector = sector_exposure(opts, stocks, pend_opts, w)
    book = book_delta_dollars(mkt, opts, stocks, today) if cands else 0.0
    for c in sorted(cands, key=lambda c: -c["score"]):
        n = put_contracts(c["strike"] * 100, room, per_symbol, w, c.get("oi", 0))
        if n < 1:
            continue
        sec = sector_of(parse_occ(c["symbol"])[0], w)
        one_cash, one_delta = c["strike"] * 100, abs(c["delta"]) * 100 * c["S"]
        full = n
        while n > 0 and (by_sector.get(sec, 0) + n * one_cash > sector_cap or book + n * one_delta > delta_cap):
            n -= 1
        if n < 1:
            acts.append("skip %s: %s cap (sector %s $%.0f of $%.0f, book delta $%.0f of $%.0f)" % (
                parse_occ(c["symbol"])[0], "sector" if by_sector.get(sec, 0) + one_cash > sector_cap else "delta",
                sec, by_sector.get(sec, 0), sector_cap, book, delta_cap))
            continue
        if n < full:
            acts.append("skip %d of %d %s puts: sector/delta cap" % (full - n, full, parse_occ(c["symbol"])[0]))
        by_sector[sec] = by_sector.get(sec, 0) + n * one_cash
        book += n * one_delta
        need = c["strike"] * 100 * n
        broker.trade(c["symbol"], -n, c["bid"], "cash-secured put", mult=100)
        meta[c["symbol"]] = c["bid"]
        room -= need
        acts.append(order_word(broker) + "SELL PUT %s x%d @ %.2f (bid/ask %.2f/%.2f, delta %.2f, %dd, yield %.0f%%/yr, secures $%.0f)" % (
            c["symbol"], n, c["bid"], c["bid"], c.get("ask", 0), c["delta"], c["dte"], c["yield"] * 100, need))
    return acts


def order_word(broker):
    """Paper orders are only SENT here: say so, and report the fill when Alpaca confirms it."""
    return "ORDER " if broker.name == "paper" else ""


FILL_LABELS = {"cash-secured put": "SELL PUT", "covered call": "SELL CALL", "take profit": "TAKE PROFIT buy-back",
               "stop loss": "STOP LOSS buy-back"}


def fill_events(st, opts, stocks, pend, meta):
    """Paper mode: settle every order the wheel sent against Alpaca's own positions and working
    orders. Still working: wait. Gone: FILLED (or PARTLY FILLED) if the position moved by the
    order's quantity, else NOT FILLED (expired or cancelled; a day limit at the bid can go
    unfilled). Also drops premium notes for anything no longer held, working or sent."""
    acts = []
    sent = st.setdefault("sent", {})
    pos = dict(opts)
    pos.update(stocks)
    for sym, rec in list(sent.items()):
        if sym in pend:
            continue
        want = int(rec.get("qty") or 0)
        moved = (pos.get(sym) or {}).get("qty", 0) - int(rec.get("before") or 0)
        got = min(abs(moved), abs(want)) if want and moved and (moved < 0) == (want < 0) else 0
        label = FILL_LABELS.get(rec.get("note"), rec.get("note") or "order")
        if got == abs(want):
            acts.append("FILLED %s %s x%d @ %.2f" % (label, sym, abs(want), float(rec.get("price") or 0)))
        elif got:
            acts.append("PARTLY FILLED %s %s %d of %d @ %.2f" % (label, sym, got, abs(want), float(rec.get("price") or 0)))
        else:
            acts.append("NOT FILLED %s %s x%d @ %.2f (expired or cancelled)" % (label, sym, abs(want), float(rec.get("price") or 0)))
            if want < 0:
                meta.pop(sym, None)
        del sent[sym]
    for sym in list(meta):
        if sym not in opts and sym not in pend and sym not in sent:
            meta.pop(sym, None)
    return acts


SECTORS = {"banks": ["BAC", "WFC", "C", "JPM"], "fintech": ["SOFI", "NU", "HOOD", "PYPL", "AFRM"],
           "tech": ["INTC", "CSCO"], "telecom": ["T", "VZ"], "staples": ["KO", "PEP"],
           "health": ["PFE"], "autos": ["F", "GM"], "transport": ["UBER", "LYFT"]}


def sector_of(root, w):
    """Sector name for a stock (config "sectors" overrides); a stock not listed is its own sector."""
    for name, members in (w.get("sectors") or SECTORS).items():
        if root in members:
            return name
    return root


def sector_exposure(opts, stocks, pend_opts, w):
    """Cash tied up per sector: short puts (strike x 100), assigned stock, puts still working."""
    out = {}
    for s, p in opts.items():
        if p["qty"] < 0 and parse_occ(s)[2] == "put":
            sec = sector_of(parse_occ(s)[0], w)
            out[sec] = out.get(sec, 0) + parse_occ(s)[3] * 100 * -p["qty"]
    for root, p in stocks.items():
        if p["qty"] > 0:
            sec = sector_of(root, w)
            out[sec] = out.get(sec, 0) + p["avg"] * p["qty"]
    for s, q in pend_opts.items():
        if q < 0 and parse_occ(s)[2] == "put":
            sec = sector_of(parse_occ(s)[0], w)
            out[sec] = out.get(sec, 0) + parse_occ(s)[3] * 100 * -q
    return out


def book_delta_dollars(mkt, opts, stocks, today):
    """Long-stock equivalent of what the wheel holds, in dollars: short puts count |delta| x 100 x
    contracts x price (Black-Scholes from the quote's mid, like the picks), stock counts in full,
    covered calls subtract their delta."""
    total = 0.0
    prices = {}
    for root, p in stocks.items():
        if p["qty"] > 0:
            prices[root] = prices.get(root) or mkt.price(root)
            total += p["qty"] * prices[root]
    for s, p in opts.items():
        if p["qty"] >= 0:
            continue
        root, exp, kind, k = parse_occ(s)
        S = prices.get(root) or mkt.price(root)
        prices[root] = S
        bid, ask = mkt.option_quote(s)
        T = max((exp - today).days, 1) / 365.0
        mid = (bid + ask) / 2 if bid > 0 and ask > 0 else max(bid, ask)
        try:
            iv = implied_vol(mid, S, k, T, kind) if mid > 0 else 0.4
        except Exception:
            iv = 0.4
        d = abs(bs(S, k, T, iv or 0.4, kind)[1])
        total += (d if kind == "put" else -d) * 100 * -p["qty"] * S
    return total


def guard_problems(opts, stocks, pend, w, cash):
    """What must be true before the wheel adds risk; any breach blocks new orders this cycle.
    - it only ever SELLS options, so a long option means something went wrong;
    - cash secured by short puts, plus assigned stock, plus puts still working, stays within the
      budget (5% slack for price moves on assigned stock);
    - a stock never has a new put working while the wheel already holds a position in it;
    - the account's cash covers every short put being assigned at once."""
    out = []
    longs = [s for s, p in opts.items() if p["qty"] > 0]
    if longs:
        out.append("long option(s) %s, the wheel only sells" % ", ".join(sorted(longs)))
    puts = sum(parse_occ(s)[3] * 100 * -p["qty"] for s, p in opts.items() if p["qty"] < 0 and parse_occ(s)[2] == "put")
    stock = sum(p["avg"] * p["qty"] for p in stocks.values() if p["qty"] > 0)
    working = sum(parse_occ(s)[3] * 100 * -q for s, q in pend.items()
                  if len(s) > 15 and q < 0 and parse_occ(s)[2] == "put")
    if puts + stock + working > w["budget_usd"] * 1.05:
        out.append("exposure $%.0f over the $%.0f budget" % (puts + stock + working, w["budget_usd"]))
    held = {parse_occ(s)[0] for s in opts} | set(stocks)
    doubled = sorted({parse_occ(s)[0] for s, q in pend.items() if len(s) > 15 and q < 0
                      and parse_occ(s)[2] == "put" and parse_occ(s)[0] in held})
    if doubled:
        out.append("new put working on a stock already held: %s" % ", ".join(doubled))
    if cash is not None and puts > cash:
        out.append("cash $%.0f does not cover assignment of $%.0f in puts" % (cash, puts))
    return out


def paper_events(st, opts, stocks, meta):
    """Paper mode: Alpaca settles expiries and assignments itself, so spot them by comparing what
    the account holds now with what it held last cycle, and say so (they also go to the phone)."""
    acts = []
    prev_opts, prev_stock = st.get("seen_opts", {}), st.get("seen_stock", {})
    closing = st.setdefault("closed_by_bot", [])
    for sym, q in prev_opts.items():
        if sym in opts:
            continue
        if sym in closing:                                     # our own buy-back filled: already alerted
            closing.remove(sym)
            meta.pop(sym, None)
            continue
        root = parse_occ(sym)[0]
        if parse_occ(sym)[2] == "put" and stocks.get(root, {}).get("qty", 0) > prev_stock.get(root, 0):
            acts.append("ASSIGNED %s: put %s x%d, now hold %d shares" % (root, sym, -q, stocks[root]["qty"]))
        else:
            acts.append("CLOSED by Alpaca (expired or assigned) %s x%d, premium kept $%.2f"
                        % (sym, -q, meta.get(sym, 0) * 100 * abs(q)))
        meta.pop(sym, None)
    for root, q in prev_stock.items():
        if stocks.get(root, {}).get("qty", 0) < q and not any(parse_occ(s)[0] == root for s in opts):
            acts.append("CALLED AWAY %s: shares %d -> %d" % (root, q, stocks.get(root, {}).get("qty", 0)))
    st["seen_opts"] = {s: p["qty"] for s, p in opts.items()}
    st["seen_stock"] = {s: p["qty"] for s, p in stocks.items()}
    return acts


def put_contracts(cash_per_contract, room, per_symbol, w, open_interest=0):
    """How many puts to sell on one stock (sizing added 2026-12-04, owner's OK):
    as many as fit in the per-stock share of the budget (budget / number of stocks unless
    max_per_symbol_usd is set), but at least 1 when the budget still has room for one, never more
    than the budget left, max_contracts, or a tenth of the open interest."""
    if cash_per_contract <= 0 or cash_per_contract > room:
        return 0
    n = max(1, int(per_symbol // cash_per_contract))
    n = min(n, int(room // cash_per_contract), int(w.get("max_contracts") or 10))
    if open_interest:
        n = min(n, max(1, int(open_interest) // 10))
    return max(n, 0)


def pick(chain, S, w, today, min_strike=None):
    """Best option by the original wheel score, after the filters."""
    best = None
    for q in chain:
        if q["bid"] <= 0 or q["ask"] <= 0 or q["oi"] < w["open_interest_min"]:
            continue
        if min_strike is not None and q["strike"] < min_strike:
            continue
        mid = (q["bid"] + q["ask"]) / 2
        if (q["ask"] - q["bid"]) / mid * 100 > w["max_spread_pct"]:
            continue
        greeks(q, S, today)
        if not (w["delta_min"] < abs(q["delta"]) < w["delta_max"]):
            continue
        dte = max(q["dte"], 1)
        q["yield"] = q["bid"] / q["strike"] * 365.0 / dte
        if not (w["yield_min"] < q["yield"] < w["yield_max"]):
            continue
        q["score"] = (1 - abs(q["delta"])) * (250.0 / (dte + 5)) * (q["bid"] / q["strike"])
        if q["score"] <= w["score_min"]:
            continue
        if best is None or q["score"] > best["score"]:
            best = q
    return best


# ---------------------------------------------------------------- gamma scalping
def gamma_cycle(mkt, broker, st, g, today, force_exit=False):
    acts = []
    und = g["underlying"]
    S = mkt.price(und)
    legs = st.get("legs")                                    # [call_sym, put_sym]
    pos = broker.positions()

    if not legs:
        if force_exit:
            return acts
        calls = {(q["exp"], q["strike"]): q for q in mkt.chain(und, "call", g["dte_min"], g["dte_max"], today)}
        puts = {(q["exp"], q["strike"]): q for q in mkt.chain(und, "put", g["dte_min"], g["dte_max"], today)}
        best = None
        for exp in sorted({k[0] for k in calls}):
            strikes = [k[1] for k in calls if k[0] == exp and (exp, k[1]) in puts]
            if not strikes:
                continue
            K = min(strikes, key=lambda k: abs(k - S))
            c, p = calls[(exp, K)], puts[(exp, K)]
            if min(c["oi"], p["oi"]) < g["open_interest_min"] or c["ask"] <= 0 or p["ask"] <= 0 or c["bid"] <= 0 or p["bid"] <= 0:
                continue
            cost = (c["ask"] + p["ask"]) * 100
            if cost > g["max_premium_usd"]:
                continue
            greeks(c, S, today)
            greeks(p, S, today)
            gam = c["gamma"] + p["gamma"]
            spread = (c["ask"] - c["bid"]) + (p["ask"] - p["bid"])
            score = (abs(c["theta"] + p["theta"]) * g["theta_weight"] + spread * 100) / max(gam, 1e-9)
            if best is None or score < best[0]:
                best = (score, c, p, cost)
        if not best:
            acts.append("no straddle on %s under $%.0f premium" % (und, g["max_premium_usd"]))
            return acts
        _, c, p, cost = best
        broker.trade(c["symbol"], 1, c["ask"], "straddle call", mult=100)
        broker.trade(p["symbol"], 1, p["ask"], "straddle put", mult=100)
        st.update(legs=[c["symbol"], p["symbol"]], cost=cost, opened=today.isoformat(), last_hedge=0, hedge_realized0=st.get("realized", 0.0))
        acts.append("BUY STRADDLE %s + %s for $%.0f (K %.2f, %dd, IV %.0f%%)" % (
            c["symbol"], p["symbol"], cost, c["strike"], c["dte"], (c["iv"] + p["iv"]) * 50))
        return acts

    # value of the straddle at the bid, plus the share hedge marked to market
    quotes = {s: mkt.option_quote(s) for s in legs}
    value = sum(quotes[s][0] * 100 * pos.get(s, {}).get("qty", 0) for s in legs)
    sh = pos.get(und, {"qty": 0, "avg": 0.0})
    hedge_mtm = (S - sh["avg"]) * sh["qty"] if sh["qty"] else 0.0
    realized = st.get("realized", 0.0) - st.get("hedge_realized0", 0.0)
    pnl = value - st["cost"] + hedge_mtm + realized
    dte = (parse_occ(legs[0])[1] - today).days
    why = None
    if force_exit:
        why = "kill switch"
    elif pnl <= -g["max_loss_usd"]:
        why = "max loss $%.0f" % g["max_loss_usd"]
    elif pnl >= st["cost"] * g["take_profit_pct"] / 100.0:
        why = "take profit %d%%" % g["take_profit_pct"]
    elif dte <= g["exit_dte"]:
        why = "%d days to expiry" % dte
    if why:
        for s in legs:
            q = pos.get(s, {}).get("qty", 0)
            if q:
                broker.trade(s, -q, quotes[s][0], "close straddle (%s)" % why, mult=100)
        if sh["qty"]:
            broker.trade(und, -sh["qty"], S, "close hedge (%s)" % why)
        acts.append("CLOSE STRADDLE (%s): P&L $%+.2f" % (why, pnl))
        st["history"] = st.get("history", []) + [dict(closed=today.isoformat(), why=why, pnl=round(pnl, 2))]
        st.pop("legs", None)
        return acts

    # delta hedge
    delta = 0.0
    for s in legs:
        bid, ask = quotes[s]
        _, exp, kind, K = parse_occ(s)
        q = greeks(dict(symbol=s, bid=bid, ask=ask, strike=K, exp=exp, kind=kind), S, today)
        delta += q["delta"] * 100 * pos.get(s, {}).get("qty", 0)
    net = delta + sh["qty"]
    if abs(net) > g["hedge_band_shares"] and time.time() - st.get("last_hedge", 0) >= g["hedge_min_seconds"]:
        n = -int(round(net))
        n = max(-g["max_hedge_shares"] - sh["qty"], min(g["max_hedge_shares"] - sh["qty"], n))
        if n:
            broker.trade(und, n, S, "delta hedge")
            st["last_hedge"] = time.time()
            acts.append("HEDGE %+d %s @ %.2f (net delta was %+.0f)" % (n, und, S, net))
    st["last_pnl"] = round(pnl, 2)
    return acts


# ---------------------------------------------------------------- runner
def make_clients(cfg):
    kname = cfg.get("alpaca_key_env") or "ALPACA_OPTIONS_API_KEY"
    sname = cfg.get("alpaca_secret_env") or "ALPACA_OPTIONS_SECRET_KEY"
    okey, osec = env_value(kname), env_value(sname)
    if cfg["mode"] == "paper":
        if not (okey and osec):
            raise BotError('mode "paper" needs %s / %s for a separate paper account' % (kname, sname))
        http = Http(okey, osec)
        return Market(http), (lambda st: PaperBroker(http, cfg, st))
    if cfg["mode"] != "shadow":
        raise BotError('mode must be "shadow" or "paper"')
    key = okey or os.environ.get("ALPACA_API_KEY", "")
    sec = osec or os.environ.get("ALPACA_SECRET_KEY", "")
    if not (key and sec):
        raise BotError("no Alpaca keys in the environment for market data")
    return Market(Http(key, sec)), (lambda st: ShadowBroker(st))


def cycle(force_wheel=False):
    cfg = load_config()
    mkt, broker_for = make_clients(cfg)
    clock = mkt.clock()
    now = ny_now()
    today = now.date()
    now_m = now.hour * 60 + now.minute
    close_s = str(clock.get("next_close") or "")
    close_m = int(close_s[11:13]) * 60 + int(close_s[14:16]) if close_s[11:16] else 16 * 60
    stop = os.path.exists(STOP_FILE)
    out = {}
    for name in ("wheel", "gamma"):
        b = cfg[name]
        if not b.get("enabled"):
            continue
        path = os.path.join(STATE_DIR, "%s.json" % name)
        st = read_json(path, {}) or {}
        broker = broker_for(st)
        try:
            if name == "wheel":
                if not clock.get("is_open"):
                    if st.get("settled") != today.isoformat() and now_m >= 16 * 60:
                        acts = wheel_cycle(mkt, broker, st, b, today, now_m, close_m, after_close=True)
                        st["settled"] = today.isoformat()
                    else:
                        acts = []
                elif stop:
                    acts = ["kill switch on: no new wheel trades"]
                elif force_wheel or time.time() - st.get("last_run", 0) >= b["run_every_minutes"] * 60:
                    acts = wheel_cycle(mkt, broker, st, b, today, now_m, close_m, events_src=make_events(mkt, b))
                    st["last_run"] = time.time()
                else:
                    acts = []
            else:
                acts = gamma_cycle(mkt, broker, st, b, today, force_exit=stop) if clock.get("is_open") else []
        except BotError as e:
            acts = ["ERROR: %s" % e]
        for a in acts:
            log("%s [%s] %s" % (name.upper(), broker.name, a))
        write_json(path, st)
        notify(name, acts, cfg, today)
        out[name] = acts
    return clock, out


# ---------------------------------------------------------------- phone alerts
_ALERTED = set()        # (day, text) of errors already sent, so a repeating error alerts once a day
_TRADES_TODAY = []      # alert-worthy actions this process saw, for the day summary

URGENT_PREFIXES = ("ERROR", "GUARD", "STOP LOSS", "ASSIGNED", "CALLED AWAY", "kill switch")


def phone_push(title, body, priority="default"):
    """ntfy push to the phone when AUTOPILOT_NTFY_TOPIC is set (the autopilot's topic).
    Only the alert text is sent. Never raises and never logs the topic."""
    topic = env_value("AUTOPILOT_NTFY_TOPIC").strip()
    if not topic:
        return False
    server = (env_value("AUTOPILOT_NTFY_SERVER") or "https://ntfy.sh").rstrip("/")
    req = urllib.request.Request(
        "%s/%s" % (server, urllib.parse.quote(topic, safe="")), data=str(body)[:1000].encode("utf-8"),
        method="POST", headers={"Title": str(title).encode("ascii", "replace").decode()[:120],
                                "Priority": priority, "Tags": "money_with_wings"})
    try:
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except Exception as e:
        log("  phone alert not sent: %s" % type(e).__name__)
        return False


def notify(name, acts, cfg, today):
    """One phone alert per wheel action in paper mode: puts sold, covered calls, take-profits,
    stop-losses, assignments. "skip" lines are not sent; an error or the kill-switch notice is sent
    once a day. Shadow mode sends nothing."""
    if cfg.get("mode") != "paper" or not cfg.get("alerts", True):
        return 0
    sent = 0
    for a in acts:
        # "skip" lines are noise; "ORDER" lines are only sent orders: the FILLED / NOT FILLED line
        # that follows from Alpaca's own positions is what goes to the phone (council loop 2)
        if a.startswith(("skip ", "ORDER ")):
            continue
        urgent = a.startswith(URGENT_PREFIXES) or "STOP LOSS" in a
        if a.startswith(("ERROR", "GUARD", "kill switch")):
            key = (today.isoformat(), a[:120])
            if key in _ALERTED:
                continue
            _ALERTED.add(key)
        else:
            _TRADES_TODAY.append(a)
        phone_push("%s %s [PAPER]" % (cfg.get("label") or "Options", name), a[:300], "high" if urgent else "default")
        sent += 1
    return sent


def alert_error(msg):
    """A cycle-level error (keys, network, account guard) in paper mode: alert once a day."""
    try:
        cfg = load_config()
        notify("bots", ["ERROR: %s" % msg], cfg, ny_now().date())
    except Exception:
        pass


def day_summary():
    """End-of-session alert in paper mode: actions today, what the account holds, open orders."""
    try:
        cfg = load_config()
        if cfg.get("mode") != "paper" or not cfg.get("alerts", True):
            return False
        _, broker_for = make_clients(cfg)
        b = broker_for({})
        pos, pend = b.positions(), b.pending()
        puts = sum(-p["qty"] for s, p in pos.items() if p.get("mult") == 100 and p["qty"] < 0 and parse_occ(s)[2] == "put")
        calls = sum(-p["qty"] for s, p in pos.items() if p.get("mult") == 100 and p["qty"] < 0 and parse_occ(s)[2] == "call")
        secured = sum(parse_occ(s)[3] * 100 * -p["qty"] for s, p in pos.items()
                      if p.get("mult") == 100 and p["qty"] < 0 and parse_occ(s)[2] == "put")
        stock = ", ".join("%s %d" % (s, p["qty"]) for s, p in pos.items() if p.get("mult", 1) == 1) or "none"
        long_opts = [s for s, p in pos.items() if p.get("mult") == 100 and p["qty"] > 0]
        filled = sum(1 for a in _TRADES_TODAY if a.startswith(("FILLED", "PARTLY FILLED")))
        unfilled = [a for a in _TRADES_TODAY if a.startswith("NOT FILLED")]
        body = "%d filled, %d not filled today. Short puts %d (secures $%.0f), short calls %d. Stock: %s. Open orders: %d." % (
            filled, len(unfilled), puts, secured, calls, stock, len(pend))
        if long_opts:
            body = "CHECK: long options %s (the wheel should only be short). " % ", ".join(long_opts) + body
        return phone_push("%s wheel day over [PAPER]" % (cfg.get("label") or "Options"), body, "high" if long_opts else "default")
    except Exception as e:
        log("  options day summary not sent: %s" % e)
        return False


def cmd_run(a):
    while True:
        try:
            clock, _ = cycle()
        except BotError as e:
            log("ERROR: %s" % e)
            alert_error(str(e))
            clock = {"is_open": True}
        except Exception as e:                       # never let one bad cycle kill the loop
            log("ERROR (unexpected): %s: %s" % (type(e).__name__, e))
            alert_error("%s: %s" % (type(e).__name__, e))
            clock = {"is_open": True}
        if not a.loop:
            return 0
        now = ny_now()
        try:                                         # for watchdog.py: proof this loop is alive
            write_json(HEARTBEAT, {"t": now.strftime("%Y-%m-%d %H:%M:%S"), "pid": os.getpid()})
        except OSError:
            pass
        if not clock.get("is_open") and now.hour * 60 + now.minute >= 16 * 60 + 15:
            log("session over; options bots exit until the next run")
            day_summary()
            return 0
        time.sleep(load_config()["loop_every_seconds"] if clock.get("is_open") else 300)


def cmd_once(a):
    cycle(force_wheel=True)
    return 0


def cmd_status(a):
    cfg = load_config()
    print("mode: %s   kill switch: %s   wheel: %s   gamma: %s" % (
        cfg["mode"], "ON" if os.path.exists(STOP_FILE) else "off",
        "on" if cfg["wheel"].get("enabled") else "off", "on" if cfg["gamma"].get("enabled") else "off"))
    if cfg["mode"] == "paper":
        _, broker_for = make_clients(cfg)
        b = broker_for({})                                   # checks the account guard first
        acct = b.http.call("GET", TRADE_PAPER + "/v2/account")
        print("account: %s (%s), cash $%s, options level %s" % (
            acct.get("account_number"), acct.get("status"), acct.get("cash"), acct.get("options_trading_level")))
        print("positions:")
        for s, p in b.positions().items():
            print("  %-22s qty %+d  avg %.2f" % (s, p["qty"], p["avg"]))
        print("open orders:", ", ".join("%s %+d" % kv for kv in b.pending().items()) or "none")
        return 0
    for name in ("wheel", "gamma"):
        st = read_json(os.path.join(STATE_DIR, "%s.json" % name), {}) or {}
        print("\n%s: realized $%.2f, %d fills" % (name, st.get("realized", 0.0), len(st.get("fills", []))))
        for s, p in (st.get("positions") or {}).items():
            print("  %-22s qty %+d  avg %.2f" % (s, p["qty"], p["avg"]))
        if name == "gamma" and st.get("legs"):
            print("  open straddle P&L (last): $%s" % st.get("last_pnl"))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("cmd", choices=["run", "once", "status"])
    p.add_argument("--loop", action="store_true")
    p.add_argument("--project", default=os.path.join(os.path.dirname(HERE), "trading"))
    p.add_argument("--bot-dir", default="options", help="bot folder under the project (default: options)")
    a = p.parse_args(argv)
    os.chdir(a.project)
    set_bot_dir(a.bot_dir)
    try:
        return {"run": cmd_run, "once": cmd_once, "status": cmd_status}[a.cmd](a)
    except BotError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
