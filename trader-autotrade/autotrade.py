#!/usr/bin/env python3
"""trader-autotrade: runs the whole day-trader pack on its own and places the
orders that pass, with no yes from you per trade.

    python autotrade.py check                 # settings, keys, account, market clock
    python autotrade.py run --dry-run         # one full cycle, places nothing
    python autotrade.py run                   # one cycle
    python autotrade.py run --loop            # every minute until the session ends
    python autotrade.py flatten               # close everything it opened today, now
    python autotrade.py log                   # today's decisions

One cycle:
  1. Kill switch: if trader/STOP exists, no new trades, and its open trades are closed.
  2. Sync trader/portfolio.json from the Alpaca account (cash capped at "budget").
  3. Past flat_by (15:55 New York): close every position it opened today.
  4. Inside the entry window: scan for opening-range breakouts, then for each hit
     news -> entry -> exit plan -> time machine -> budget -> risk. The first hit
     that clears every gate is placed as a bracket order (entry, stop, target).
     One new trade per cycle, so trader-risk sees each one before the next.

Every gate in the pack still applies. trader-risk's PASS is required and cannot
be overridden from here: max loss per trade, daily loss limit, trades per day,
reward:risk, entry window, position size, cash.

Settings live in trader/config.json under "autotrade" (see config.example.json).
Nothing is ever placed unless "autotrade": {"enabled": true}. A live (real money)
account also needs "paper": false AND "autotrade": {"live_acknowledged": true}.

Keys: environment variables ALPACA_API_KEY and ALPACA_SECRET_KEY. Never in a file
in this repo, never in a chat.

Standard library only. Python 3.8+. Not financial advice.
"""
import argparse
import csv
import datetime
import http.client
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PACK = os.path.dirname(HERE)  # the folder that holds trader-scanner, trader-news, ...
PY = sys.executable or "python3"

CONFIG = "trader/config.json"
P9_LOG = "trader/journal/shadow_p9.csv"
STATE = "trader/state/autotrade.json"
LOG = "trader/state/autotrade.log"
STOP_FILE = "trader/STOP"

DEFAULTS = {
    "enabled": False,               # master switch: nothing is placed while false
    "live_acknowledged": False,     # required as well as "paper": false for real money
    "symbols": [],                  # fixed list to scan; empty = the morning daily scan
    "daily_scan_limit": 0,          # 0 = the whole universe in the morning scan
    "max_candidates_per_cycle": 5,  # breakout hits to vet per cycle
    "news_hours": 18,
    "skip_news_tags": ["halt", "risk", "legal", "capital"],
    "skip_if_moved_pct": 15.0,      # skip a stock already up or down this much today
    "stop": "or-mid",
    "target": "1R",
    "replays": 5000,
    "min_sim_avg_R": 0.0,           # time machine: simulated average result, in R
    "min_history_avg_R": 0.0,       # time machine: the same rule on past sessions
    "min_history_trades": 10,       # need at least this many past triggers to trust it
    "mc_exit_search": True,         # Monte Carlo picks the stop/target from the grid below
    "mc_stops": ["or-low", "or-mid"],
    "mc_targets": ["1R", "1.5R", "2R"],
    "min_sim_p_target": 0.0,        # Monte Carlo: min share of runs that reach the target
    "loop_every_seconds": 60,
    "outage_alert_minutes": 5,      # Windows alert when Alpaca is unreachable this long in market hours
    # P-9 breadth filter: take a breakout only if its bar closes after p9_min_breakout_time
    # and at least p9_min_breadth of the scanned symbols had broken out by then.
    # "off" = ignore it, "shadow" = only log what it would do (trader/journal/shadow_p9.csv),
    # "on" = skip the breakouts that fail it.
    "p9_mode": "off",
    "p9_min_breakout_time": "10:00",
    "p9_min_breadth": 4,
}

PAPER_URL = "https://paper-api.alpaca.markets"
LIVE_URL = "https://api.alpaca.markets"


class AutoError(Exception):
    pass


# ---------------------------------------------------------------- small helpers

def ny_now():
    """New York time, without needing tz data (US DST rules since 2007)."""
    utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    y = utc.year
    mar = datetime.datetime(y, 3, 8)
    dst_start = mar + datetime.timedelta(days=(6 - mar.weekday()) % 7, hours=7)   # 2nd Sun Mar, 2am EST
    nov = datetime.datetime(y, 11, 1)
    dst_end = nov + datetime.timedelta(days=(6 - nov.weekday()) % 7, hours=6)     # 1st Sun Nov, 2am EDT
    off = -4 if dst_start <= utc < dst_end else -5
    return utc + datetime.timedelta(hours=off)


def hhmm(s):
    h, m = str(s).split(":")
    return int(h) * 60 + int(m)


def mins(dt):
    return dt.hour * 60 + dt.minute


def fmt_hhmm(m):
    return "%02d:%02d" % (m // 60, m % 60)


def session_times(cfg, clock):
    """(flat_by, last entry) in New York minutes, pulled in to fit today's real
    close from Alpaca's clock: flat 5 minutes before it, no entries in the last
    30. On a 1:00 p.m. early close, 15:55 becomes 12:55."""
    flat_at = hhmm(cfg.get("flat_by", "15:55"))
    entries_until = hhmm(cfg.get("no_entries_after", "15:30"))
    close = str(clock.get("next_close") or "")       # e.g. 2026-11-27T13:00:00-05:00
    try:
        close_m = hhmm(close[11:16])
    except (ValueError, IndexError):
        return flat_at, entries_until
    return min(flat_at, close_m - 5), min(entries_until, close_m - 30)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def log(msg):
    line = "%s  %s" % (ny_now().strftime("%Y-%m-%d %H:%M:%S ET"), msg)
    print(line, flush=True)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_config():
    cfg = read_json(CONFIG)
    if cfg is None:
        raise AutoError("no %s. Copy trader-budget/config.example.json there and edit it." % CONFIG)
    auto = dict(DEFAULTS)
    auto.update(cfg.get("autotrade") or {})
    return cfg, auto


def step(script, *args, timeout=900):
    """Run one of the pack's tools. Returns (exit code, stdout)."""
    path = os.path.join(PACK, script)
    if not os.path.exists(path):
        raise AutoError("missing %s. Keep trader-autotrade next to the other trader-* folders." % path)
    try:
        r = subprocess.run([PY, path] + [str(a) for a in args], capture_output=True,
                           text=True, timeout=timeout, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return 124, ""
    if r.returncode not in (0, 1) and r.stderr.strip():
        log("  %s: %s" % (os.path.basename(script), r.stderr.strip().splitlines()[-1]))
    return r.returncode, r.stdout


# ---------------------------------------------------------------- Alpaca

def env_value(name):
    """An environment variable. On Windows, fall back to the user's saved variables
    (HKCU\\Environment), so a key set after this process or Task Scheduler started is still found.
    The value is never logged."""
    if name in os.environ or os.name != "nt":      # set in this process (even empty): that wins
        return os.environ.get(name, "")
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return str(winreg.QueryValueEx(k, name)[0] or "")
    except OSError:
        return ""


class Alpaca:
    def __init__(self, paper, key_env="ALPACA_API_KEY", secret_env="ALPACA_SECRET_KEY"):
        self.key = env_value(key_env)
        self.secret = env_value(secret_env)
        if not self.key or not self.secret:
            raise AutoError("set %s and %s as environment variables "
                            "(see the SKILL.md). Never put them in a file in this repo or in a chat."
                            % (key_env, secret_env))
        self.base = PAPER_URL if paper else LIVE_URL
        self.paper = paper

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "APCA-API-KEY-ID": self.key, "APCA-API-SECRET-KEY": self.secret,
            "Content-Type": "application/json", "Accept": "application/json"})
        # Only GETs are retried: re-sending a POST/DELETE after a timeout could
        # place or cancel an order twice.
        attempts = 3 if method == "GET" else 1
        for i in range(attempts):
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    raw = r.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                msg = e.read().decode("utf-8", "replace")[:300]
                if e.code >= 500 and i + 1 < attempts:
                    time.sleep(2 * (i + 1))
                    continue
                raise AutoError("Alpaca %s %s -> %s %s" % (method, path, e.code, msg))
            except (urllib.error.URLError, TimeoutError, ConnectionError,
                    http.client.HTTPException, OSError) as e:
                if i + 1 < attempts:
                    time.sleep(2 * (i + 1))
                    continue
                raise AutoError("cannot reach Alpaca (%s %s): %s" % (
                    method, path, getattr(e, "reason", None) or repr(e)))
            except ValueError as e:
                raise AutoError("Alpaca %s %s returned bad JSON: %s" % (method, path, e))

    def account(self):
        return self.call("GET", "/v2/account")

    def clock(self):
        return self.call("GET", "/v2/clock")

    def positions(self):
        return self.call("GET", "/v2/positions")

    def open_orders(self, symbol):
        return self.call("GET", "/v2/orders?status=open&nested=true&symbols=%s" % symbol)

    def order(self, oid):
        return self.call("GET", "/v2/orders/%s" % oid)

    def cancel(self, oid):
        return self.call("DELETE", "/v2/orders/%s" % oid)

    def close_position(self, symbol):
        return self.call("DELETE", "/v2/positions/%s" % symbol)

    def place(self, ti):
        """tool_input (the pack's place_stock_order shape) -> Alpaca REST order."""
        body = {"symbol": ti["symbol"], "qty": str(ti["qty"]), "side": ti["side"],
                "type": ti.get("type", "market"), "time_in_force": ti.get("time_in_force", "day")}
        if ti.get("limit_price"):
            body["limit_price"] = str(ti["limit_price"])
        if ti.get("order_class"):
            body["order_class"] = ti["order_class"]
        if ti.get("take_profit_limit_price"):
            body["take_profit"] = {"limit_price": str(ti["take_profit_limit_price"])}
        if ti.get("stop_loss_stop_price"):
            body["stop_loss"] = {"stop_price": str(ti["stop_loss_stop_price"])}
        return self.call("POST", "/v2/orders", body)


_ACCOUNTS_OK = set()


def make_api(cfg):
    """The Alpaca client for this project folder. Keys come from the environment variables named by
    "alpaca_key_env" / "alpaca_secret_env" in config.json (default ALPACA_API_KEY /
    ALPACA_SECRET_KEY), so a second bot can trade a second paper account. If "refuse_accounts"
    lists account numbers, the keys must not open one of them: checked once per process."""
    key_env = cfg.get("alpaca_key_env") or "ALPACA_API_KEY"
    secret_env = cfg.get("alpaca_secret_env") or "ALPACA_SECRET_KEY"
    api = Alpaca(bool(cfg.get("paper", True)), key_env, secret_env)
    refuse = {str(x).strip() for x in cfg.get("refuse_accounts") or [] if str(x).strip()}
    if refuse:
        tag = (api.base, key_env, hash(api.key))
        if tag not in _ACCOUNTS_OK:
            num = str(api.account().get("account_number") or "")
            if not num or num in refuse:
                raise AutoError("the keys in %s / %s open account %s, which this bot must not trade "
                                "(refuse_accounts in %s)" % (key_env, secret_env, num or "unknown", CONFIG))
            _ACCOUNTS_OK.add(tag)
    return api


def wait_fill(api, oid, seconds=20):
    for _ in range(seconds):
        o = api.order(oid)
        if o.get("status") in ("filled", "canceled", "rejected", "expired"):
            return o
        time.sleep(1)
    return api.order(oid)


# ---------------------------------------------------------------- state

def today_state(today):
    st = read_json(STATE, {}) or {}
    if st.get("date") != today:
        st = {"date": today, "traded": [], "skipped": {}, "daily_scan": False}
    return st


def sync_portfolio(api, cfg):
    """trader/portfolio.json mirrors the broker, with cash capped at the budget."""
    acct = api.account()
    cash = float(acct.get("cash") or 0)
    budget = cfg.get("budget")
    if budget:
        held = sum(abs(float(p.get("market_value") or 0)) for p in api.positions())
        cash = min(cash, max(0.0, float(budget) - held))
    pf = {"cash": round(cash, 2), "positions": [], "synced_from": "alpaca",
          "synced_at": ny_now().strftime("%Y-%m-%d %H:%M")}
    for p in api.positions():
        q = float(p.get("qty") or 0)
        pf["positions"].append({"ticker": p["symbol"], "shares": q, "lots": [
            {"id": p["symbol"] + "-1", "date": ny_now().strftime("%Y-%m-%d"),
             "shares": q, "cost": round(abs(float(p.get("cost_basis") or 0)), 2)}]})
    write_json("trader/portfolio.json", pf)
    return acct, pf


# ---------------------------------------------------------------- the cycle

FLAT_WAIT_SECONDS = 15      # how long to wait for cancels to free the shares, and for the close to fill
FLAT_CLOSE_TRIES = 3


def _position(api, sym):
    return next((p for p in api.positions() if p.get("symbol") == sym), None)


def _flatten_one(api, sym, why):
    """Cancel sym's open orders, wait until Alpaca frees the shares, close the
    position and wait until it is gone. Raises AutoError if it is still open."""
    for o in api.open_orders(sym):
        try:
            api.cancel(o["id"])
        except AutoError as e:
            log("  could not cancel %s order %s: %s" % (sym, o["id"], e))
    # Cancels are asynchronous: until they land, the shares stay "held_for_orders"
    # and DELETE /v2/positions answers 403 "insufficient qty available".
    for _ in range(FLAT_WAIT_SECONDS):
        p = _position(api, sym)
        if p is None:
            log("FLAT %s (%s): already closed, by its stop or target" % (sym, why))
            return
        if float(p.get("qty_available") or 0) >= float(p.get("qty") or 0) and not api.open_orders(sym):
            break
        time.sleep(1)
    order, last = None, None
    for i in range(FLAT_CLOSE_TRIES):
        try:
            order = api.close_position(sym)
            break
        except AutoError as e:
            last = e
            log("  close %s failed (try %d of %d): %s" % (sym, i + 1, FLAT_CLOSE_TRIES, e))
            if _position(api, sym) is None:
                log("FLAT %s (%s): closed while retrying" % (sym, why))
                return
            time.sleep(2)
    if order is None:
        raise AutoError("could not close %s: %s" % (sym, last))
    for _ in range(FLAT_WAIT_SECONDS):
        if _position(api, sym) is None:
            log("FLAT %s %s shares (%s), order %s" % (sym, p.get("qty"), why, order.get("id")))
            return
        time.sleep(1)
    raise AutoError("close order %s for %s sent, but the position is still open after %ss" % (
        order.get("id"), sym, FLAT_WAIT_SECONDS))


def flatten(api, st, why):
    """Close every position the bot opened today and confirm each is gone. One
    symbol failing does not stop the others. Returns the symbols still open."""
    held = {p["symbol"]: p for p in api.positions()}
    left = []
    for sym in list(st["traded"]):
        if sym not in held:
            continue
        try:
            _flatten_one(api, sym, why)
        except AutoError as e:
            log("ERROR: %s" % e)
            left.append(sym)
    if left:
        log("NOT FLAT: %s still open (%s); retrying next cycle" % (", ".join(left), why))
        notify_user("Autopilot could not close %s" % ", ".join(left),
                    "Still open after the close-out (%s). It retries every cycle; if it is still open near "
                    "16:00 ET, close it in the Alpaca app." % why, priority="urgent")
    return left


_NEWS_KEYWORDS = []

# Words that name each company in a headline. A Yahoo headline only counts
# against a stock when it names the stock or the company: the per-ticker feed
# also carries stories about other firms (2026-12-03: an energy-dividend story
# tagged GOOGL "capital", a Kalshi story tagged COIN "halt"). Add more in
# config.json under autotrade.news_names, e.g. {"XYZ": ["Xyz Corp"]}.
NEWS_NAMES = {
    "TSLA": ["Tesla"], "NVDA": ["Nvidia"], "AMD": ["Advanced Micro"],
    "AAPL": ["Apple", "iPhone"], "META": ["Meta", "Facebook", "Instagram", "WhatsApp"],
    "AMZN": ["Amazon", "AWS"], "MSFT": ["Microsoft"], "PLTR": ["Palantir"],
    "GOOGL": ["Google", "Alphabet", "YouTube", "Waymo"], "GOOG": ["Google", "Alphabet", "YouTube", "Waymo"],
    "AVGO": ["Broadcom"], "MRVL": ["Marvell"], "INTC": ["Intel"], "SNOW": ["Snowflake"],
    "CRWD": ["CrowdStrike"], "NFLX": ["Netflix"], "ORCL": ["Oracle"], "SHOP": ["Shopify"],
    "HOOD": ["Robinhood"], "QCOM": ["Qualcomm"], "COIN": ["Coinbase"],
}


def names_company(sym, title, extra=None):
    """True if the headline names the stock: its ticker (in capitals) or one of
    the company's names (any case). None when the bot has no names for it."""
    import re
    names = list(NEWS_NAMES.get(sym, [])) + list((extra or {}).get(sym, []))
    if not names:
        return None
    if re.search(r"(?<![A-Za-z])%s(?![A-Za-z])" % re.escape(sym), title):
        return True
    return any(re.search(r"(?<![A-Za-z])%s(?![A-Za-z])" % re.escape(n), title, re.I) for n in names)


def headline_tags(it, sym=None, extra_names=None):
    """Skip tags for one news item. Yahoo headlines are judged on the headline
    alone: their summaries are often a recycled newsletter teaser about another
    company (on 2026-11-23 one "Reported SEC Probe" blurb tagged every story
    "legal"), and a headline that does not name the company gets no skip tags
    (P-3). SEC filings keep the tags trader-news gave them."""
    tags = set(it.get("tags") or [])
    if it.get("kind") != "headline":
        return tags
    if not _NEWS_KEYWORDS:
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "trader_news", os.path.join(PACK, "trader-news", "news.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _NEWS_KEYWORDS.extend(mod.KEYWORDS)
        except Exception:
            return tags                      # cannot load the rules: keep the stricter tags
    import re
    title = it.get("title") or ""
    if sym and names_company(sym, title, extra_names) is False:
        return set()
    return {label for label, rx in _NEWS_KEYWORDS if re.search(rx, title, re.I)}


NEWS_TRIES = 2
NEWS_RETRY_SECONDS = 5


def news_check(sym, auto):
    """Run trader-news for one stock, retrying once. Returns (news, problem):
    the parsed JSON and "", or None and why the headlines could not be read.
    Exit 1 from news.py only means "nothing new", so it is not a failure; and
    --all judges every item in the window, whether or not it was seen before."""
    problem = ""
    for attempt in range(NEWS_TRIES):
        code, out = step("trader-news/news.py", "--tickers", sym, "--hours", auto["news_hours"],
                         "--json", "--dry-run", "--all")
        news = None
        if code in (0, 1) and out.strip():
            try:
                news = json.loads(out)
            except ValueError:
                problem = "unreadable output"
        else:
            problem = "news.py exit %s" % code
        if news is not None:
            failed = [n for n in news.get("notes") or [] if str(n).startswith("headlines for")]
            if not failed:
                return news, ""
            problem = str(failed[0])[:120]
        if attempt + 1 < NEWS_TRIES:
            log("  news check for %s failed (%s); retrying in %ss" % (sym, problem, NEWS_RETRY_SECONDS))
            time.sleep(NEWS_RETRY_SECONDS)
    return None, problem


def vet(sym, auto, cfg):
    """news -> entry -> exit -> time machine. Returns (ok, reason)."""
    news, problem = news_check(sym, auto)
    if news is None:
        return False, "news check failed (%s)" % problem
    bad = set(auto["skip_news_tags"])
    for it in news.get("items", []):
        hit = bad & headline_tags(it, sym, auto.get("news_names"))
        if hit:
            return False, "news: %s (%s)" % (it.get("title", "")[:70], ", ".join(sorted(hit)))
    for m in news.get("moves", []):
        if abs(float(m.get("pct") or 0)) >= float(auto["skip_if_moved_pct"]):
            return False, "already moved %.1f%% today" % m["pct"]

    code, out = step("trader-entry/entry.py", "check", sym, "--setup", "orb", "--write", "--json")
    try:
        entry = json.loads(out)
    except ValueError:
        return False, "entry check failed"
    if entry.get("status") != "triggered":
        return False, "entry: %s" % (entry.get("reason") or entry.get("status"))

    pick = mc_pick_exit(sym, auto)
    if isinstance(pick, str):
        return False, pick
    tm, label = pick
    sim = float(tm["mc"].get("avg_R") or 0)
    p_tgt = float(tm["mc"].get("p_target") or 0)
    hist = tm.get("history") or {}
    if sim < float(auto["min_sim_avg_R"]):
        return False, "time machine: simulated avg %.2fR below %.2fR (best exit %s)" % (
            sim, auto["min_sim_avg_R"], label)
    if p_tgt < float(auto.get("min_sim_p_target") or 0):
        return False, "time machine: target hit in %.0f%% of runs, below %.0f%% (best exit %s)" % (
            p_tgt * 100, float(auto["min_sim_p_target"]) * 100, label)
    if int(hist.get("triggered") or 0) < int(auto["min_history_trades"]):
        return False, "time machine: only %s past triggers" % hist.get("triggered")
    if float(hist.get("avg_R") or 0) < float(auto["min_history_avg_R"]):
        return False, "time machine: past avg %.2fR below %.2fR" % (hist["avg_R"], auto["min_history_avg_R"])
    return True, "exit %s: sim %.2fR (target %.0f%%), past %.2fR over %s trades" % (
        label, sim, p_tgt * 100, hist.get("avg_R", 0), hist.get("triggered"))


def mc_pick_exit(sym, auto):
    """Monte Carlo exit search. Plans every stop x target in the grid, replays each
    one in the time machine (same seed, so they face the same simulated days) and
    keeps the plan with the best simulated average R among those whose past
    sessions also clear the history gates. The winner becomes trader/plan.json
    and trader/timemachine.json, so budget and risk size the chosen exit.
    Returns (timemachine result, "stop/target") or a reason string."""
    if auto.get("mc_exit_search", True):
        stops = auto.get("mc_stops") or ["or-low", "or-mid"]
        targets = auto.get("mc_targets") or ["1R", "1.5R", "2R"]
    else:
        stops, targets = [auto["stop"]], [auto["target"]]
    os.makedirs("trader/mc", exist_ok=True)
    runs = []
    for s in stops:
        for t in targets:
            tag = "%s_%s" % (s, t)
            plan_p, tm_p = "trader/mc/plan_%s.json" % tag, "trader/mc/tm_%s.json" % tag
            for p in (plan_p, tm_p):
                if os.path.exists(p):
                    os.remove(p)
            code, _ = step("trader-exit/exit.py", "plan", "--stop", s, "--target", t, "--write", plan_p)
            if code != 0 or not os.path.exists(plan_p):
                continue                      # e.g. stop too tight for this rule
            code, _ = step("trader-timemachine/timemachine.py", "run", "--plan", plan_p,
                           "--replays", auto["replays"], "--write", tm_p, timeout=600)
            tm = read_json(tm_p)
            if code != 0 or not tm or not tm.get("mc"):
                continue
            runs.append((s + "/" + t, plan_p, tm_p, tm))
    if not runs:
        return "exit plan / time machine failed for every stop and target"
    hist_ok = [r for r in runs
               if int((r[3].get("history") or {}).get("triggered") or 0) >= int(auto["min_history_trades"])
               and float((r[3].get("history") or {}).get("avg_R") or 0) >= float(auto["min_history_avg_R"])]
    best = max(hist_ok or runs, key=lambda r: float(r[3]["mc"].get("avg_R") or 0))
    log("  %s monte carlo exits: %s -> %s" % (sym, ", ".join(
        "%s %+.2fR" % (r[0], float(r[3]["mc"].get("avg_R") or 0)) for r in runs), best[0]))
    shutil.copyfile(best[1], "trader/plan.json")
    shutil.copyfile(best[2], "trader/timemachine.json")
    return best[3], best[0]


P9_HEADER = ["date", "symbol", "bar_start", "bar_close", "breadth", "p9", "why",
             "price", "or_high", "or_low"]


def p9_check(hit, all_hits, auto):
    """P-9 breadth filter for one breakout. -> (passes, breadth, reason it fails or "").
    breadth = how many of the scanned symbols had broken out by this hit's bar, itself included:
    known in real time, because every hit's bar has closed by the time the scan reports it."""
    start = hhmm(hit["bar_start"])
    breadth = sum(1 for h in all_hits if h.get("bar_start") and hhmm(h["bar_start"]) <= start)
    closes = start + 5
    t_min = hhmm(auto.get("p9_min_breakout_time") or "10:00")
    n_min = int(auto.get("p9_min_breadth") or 0)
    why = []
    if closes <= t_min:
        why.append("breakout bar closed %s, not after %s" % (fmt_hhmm(closes), fmt_hhmm(t_min)))
    if breadth < n_min:
        why.append("%d broken out by then, needs %d" % (breadth, n_min))
    return not why, breadth, "; ".join(why)


def p9_record(st, today, all_hits, auto):
    """Log once per breakout per day what P-9 would do, to the log and P9_LOG. Never trades."""
    seen = st.setdefault("p9", {})
    rows = []
    for h in all_hits:
        sym = h.get("symbol")
        if not sym or sym in seen or not h.get("bar_start"):
            continue
        ok, breadth, why = p9_check(h, all_hits, auto)
        seen[sym] = "take" if ok else "skip"
        rows.append([today, sym, h["bar_start"], fmt_hhmm(hhmm(h["bar_start"]) + 5), breadth,
                     seen[sym], why, h.get("price"), h.get("or_high"), h.get("or_low")])
        log("P-9 %s: %s %s (bar %s, breadth %d)%s" % (
            str(auto.get("p9_mode")).upper(), sym, "would take" if ok else "would skip",
            h["bar_start"], breadth, (": " + why) if why else ""))
    if rows:
        new = not os.path.exists(P9_LOG)
        os.makedirs(os.path.dirname(P9_LOG), exist_ok=True)
        with open(P9_LOG, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(P9_HEADER)
            w.writerows(rows)
    return rows


def guard_check(api, st, t, cfg=None):
    """trader-risk/guard.py on the exact order, with Alpaca's own positions and account (fail-closed)."""
    try:
        positions = api.positions()
    except AutoError:
        positions = None
    try:
        account = api.account()
    except AutoError:
        account = None
    if cfg is None:
        cfg, _ = load_config()
    return _guard().check(t["tool_input"], t.get("price"), positions, account, len(st.get("traded", [])), cfg)


_GUARD = []


def _guard():
    if not _GUARD:
        import importlib.util
        path = os.path.join(PACK, "trader-risk", "guard.py")
        if not os.path.exists(path):
            raise AutoError("missing %s: no order goes out without the pre-trade guard" % path)
        spec = importlib.util.spec_from_file_location("trader_guard", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _GUARD.append(mod)
    return _GUARD[0]


def place_one(api, st, dry):
    """budget -> risk -> ticket -> Alpaca. Returns True when an order went in."""
    code, _ = step("trader-budget/size.py", "--write")
    if code != 0:
        return False, "budget: could not size it"
    code, out = step("trader-risk/check.py")
    if code != 0:
        return False, "risk BLOCK: " + " ".join(l.strip() for l in out.splitlines() if l.strip())[:200]
    code, out = step("trader-broker/ticket.py", "show", "--index", "1", "--json")
    try:
        t = json.loads(out)
        t = t[0] if isinstance(t, list) else t
    except (ValueError, IndexError):
        return False, "ticket not readable"
    if not t.get("ready"):
        return False, "ticket: " + t.get("status", "not ready")
    ok, why = guard_check(api, st, t)
    if not ok:
        return False, why
    if dry:
        return False, "DRY RUN, would place: " + t["plain"]
    code, out = step("trader-broker/ticket.py", "approve", "--index", "1",
                     "--reply", "yes (standing autotrade approval)")
    if code != 0:
        return False, "ticket approve refused: " + out.strip()[:200]
    try:
        o = api.place(t["tool_input"])
    except AutoError as e:
        step("trader-broker/ticket.py", "result", "--index", "1", "--status", "failed", "--note", str(e)[:200])
        return False, "Alpaca rejected it: %s" % e
    o = wait_fill(api, o["id"])
    args = ["result", "--index", "1", "--status", "placed", "--broker-id", o["id"]]
    if o.get("filled_qty") and float(o["filled_qty"]) > 0 and o.get("filled_avg_price"):
        args += ["--filled-qty", o["filled_qty"], "--filled-price", o["filled_avg_price"]]
    step("trader-broker/ticket.py", *args)
    st["traded"].append(t["tool_input"]["symbol"])
    return True, "%s  (Alpaca %s, %s)" % (t["plain"], o.get("status"), o["id"])


def cycle(dry=False):
    cfg, auto = load_config()
    paper = bool(cfg.get("paper", True))
    if not paper and not auto.get("live_acknowledged"):
        raise AutoError('"paper" is false but "autotrade.live_acknowledged" is not true. '
                        "Both are needed to trade real money.")
    if not auto.get("enabled") and not dry:
        raise AutoError('"autotrade.enabled" is false in %s. Set it to true, or use --dry-run.' % CONFIG)
    api = make_api(cfg)
    now = ny_now()
    today = now.strftime("%Y-%m-%d")
    st = today_state(today)
    acct = "PAPER" if paper else "LIVE"

    clock = api.clock()
    if not clock.get("is_open"):
        write_json(STATE, st)
        nxt = str(clock.get("next_open") or "")
        if nxt[:10] and nxt[:10] != today:
            # holiday, weekend, or started after the close: nothing to wait for today
            return "nosession", "market closed, no session left today (next open %s)" % nxt
        return "closed", "market closed (next open %s)" % nxt
    sync_portfolio(api, cfg)
    flat_at, entries_until = session_times(cfg, clock)

    if os.path.exists(STOP_FILE):
        left = flatten(api, st, "kill switch trader/STOP")
        write_json(STATE, st)
        if left:
            return "wait", "kill switch on, but still open: %s; retrying" % ", ".join(left)
        return "stopped", "kill switch on: no new trades"

    t = mins(now)
    if t >= flat_at:
        left = flatten(api, st, "flat by %s" % fmt_hhmm(flat_at))
        write_json(STATE, st)
        if left:
            # not "done": the loop must stay alive and try again next cycle
            return "wait", "past flat_by (%s) but still open: %s; retrying" % (
                fmt_hhmm(flat_at), ", ".join(left))
        return "done", "past flat_by (%s): everything closed for today" % fmt_hhmm(flat_at)
    if t < hhmm(cfg.get("no_entries_before", "09:45")) or t > entries_until:
        write_json(STATE, st)
        return "wait", "outside the entry window"
    if len(st["traded"]) >= int(cfg.get("max_trades_per_day", 3)):
        write_json(STATE, st)
        return "wait", "max trades for today reached; holding until flat_by"

    # the scan
    if auto["symbols"]:
        scan = ["orb", "--symbols", ",".join(auto["symbols"])]
    else:
        if not st["daily_scan"]:
            if not os.path.exists("trader/universe.txt"):
                step("trader-scanner/scan.py", "universe", timeout=300)
            args = ["daily", "--out", "trader/daily.json", "--quiet"]
            if int(auto["daily_scan_limit"]):
                args += ["--limit", auto["daily_scan_limit"]]
            step("trader-scanner/scan.py", *args, timeout=3600)
            st["daily_scan"] = True
        scan = ["orb", "--watchlist", "trader/daily.json"]
    code, _ = step("trader-scanner/scan.py", *(scan + ["--quiet"]), timeout=1800)
    wl = read_json("trader/watchlist.json", {}) or {}
    if not str(wl.get("as_of", "")).startswith(today):
        write_json(STATE, st)
        return "wait", "scan did not write today's watchlist (as_of %s); not trading off an old one" % (
            wl.get("as_of") or "missing")
    all_hits = wl.get("hits", [])
    p9_mode = str(auto.get("p9_mode") or "off")
    if p9_mode in ("shadow", "on"):
        try:
            p9_record(st, today, all_hits, auto)
        except (OSError, ValueError, KeyError) as e:
            log("P-9 log failed: %s" % e)
    hits = [h for h in all_hits if h["symbol"] not in st["traded"]
            and h["symbol"] not in st["skipped"]]
    if not hits:
        write_json(STATE, st)
        # say how many charts the scan read, so a quiet day can't be mistaken for a broken scan
        return "wait", "no new breakouts (scanned %s of %s, %s failed, %d broken out so far)" % (
            wl.get("scanned", "?"), wl.get("universe", "?"), wl.get("failed", "?"), len(all_hits))

    for h in hits[: int(auto["max_candidates_per_cycle"])]:
        sym = h["symbol"]
        if p9_mode == "on" and h.get("bar_start"):
            p9_ok, _, p9_why = p9_check(h, all_hits, auto)
            if not p9_ok:
                log("SKIP %s: P-9: %s" % (sym, p9_why))
                st["skipped"][sym] = "P-9: " + p9_why
                continue
        ok, why = vet(sym, auto, cfg)
        if not ok:
            log("SKIP %s: %s" % (sym, why))
            if not why.startswith("entry:"):          # entry may still trigger later
                st["skipped"][sym] = why
            continue
        log("PASS %s gates: %s" % (sym, why))
        placed, msg = place_one(api, st, dry)
        log(("BUY  %s [%s] %s" if placed else "NO   %s [%s] %s") % (sym, acct, msg))
        if placed:
            notify_user("Autopilot bought %s [%s]" % (sym, acct), msg[:300], priority="default")
        if not placed and not dry:
            st["skipped"][sym] = msg
        write_json(STATE, st)
        if placed:
            return "traded", msg
    write_json(STATE, st)
    return "wait", "nothing cleared every gate this cycle"


# ---------------------------------------------------------------- commands

LOCK = "trader/state/autotrade.lock"
_lock_handle = None


def single_instance():
    """Hold an OS file lock for the life of this process, so a second autopilot
    (a scheduled restart, or a window opened by hand) cannot trade alongside
    this one. The OS drops the lock when the process ends, however it ends."""
    global _lock_handle
    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    f = open(LOCK, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _lock_handle = f
    return True


def keep_awake():
    """Windows: stop the PC sleeping while the loop runs (released on exit)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # CONTINUOUS | SYSTEM_REQUIRED
    except Exception:
        pass


# ---------------------------------------------------------------- alerts

_TOAST_PS = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$t = $x.GetElementsByTagName('text')
$t.Item(0).AppendChild($x.CreateTextNode('%s')) > $null
$t.Item(1).AppendChild($x.CreateTextNode('%s')) > $null
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def phone_push(title, body, priority="high"):
    """Send to the ntfy app on your phone (https://ntfy.sh) when AUTOPILOT_NTFY_TOPIC is set.
    The topic name works like a password: pick a long random one. Only the alert text is sent.
    AUTOPILOT_NTFY_SERVER overrides https://ntfy.sh for a self-hosted server. Never raises."""
    topic = os.environ.get("AUTOPILOT_NTFY_TOPIC", "").strip()
    if not topic:
        return False
    server = os.environ.get("AUTOPILOT_NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    req = urllib.request.Request(
        "%s/%s" % (server, urllib.request.quote(topic, safe="")), data=str(body)[:1000].encode("utf-8"),
        method="POST", headers={"Title": str(title).encode("ascii", "replace").decode()[:120],
                                "Priority": priority, "Tags": "chart_with_upwards_trend"})
    try:
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except Exception as e:
        log("  phone alert not sent: %s" % type(e).__name__)
        return False


def labelled(title):
    try:
        label = str((read_json(CONFIG, {}) or {}).get("label") or "").strip()
    except Exception:
        label = ""
    if not label:
        return title
    return title.replace("Autopilot", label, 1) if "Autopilot" in title else "%s: %s" % (label, title)


def notify_user(title, body, priority="high"):
    """Log an ALERT line, push it to the phone (if set up) and show a Windows notification
    (a msg.exe pop-up if that fails). Never raises: an alert must not stop the bot.
    A "label" in config.json (for example "Autopilot P-9") replaces "Autopilot" in the title,
    so alerts from a second bot can be told apart."""
    title = labelled(title)
    log("ALERT: %s. %s" % (title, body))
    phone_push(title, body, priority)
    if os.name != "nt":
        return
    import base64
    q = lambda s: str(s).replace("'", "''")[:250]
    script = _TOAST_PS % (q(title), q(body))
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-EncodedCommand", base64.b64encode(script.encode("utf-16-le")).decode()],
                           capture_output=True, timeout=30)
        if r.returncode == 0:
            return
    except Exception:
        pass
    try:
        subprocess.run(["msg", "*", "/TIME:0", "%s: %s" % (title, body)], capture_output=True, timeout=15)
    except Exception as e:
        log("  alert could not be shown: %s" % e)


def is_connectivity_error(err):
    s = str(err)
    return "cannot reach Alpaca" in s or any((" -> %d" % c) in s for c in range(500, 600))


def market_hours_guess(now):
    """Without Alpaca's clock we can't know for sure; weekdays 9:25-16:05 New York."""
    m = now.hour * 60 + now.minute
    return now.weekday() < 5 and 9 * 60 + 25 <= m <= 16 * 60 + 5


class OutageWatch:
    """Alerts once when Alpaca has been unreachable for `after_minutes` during market
    hours, and once more when it comes back."""

    def __init__(self, notify, after_minutes=5, clock=time.time):
        self.notify, self.after, self.clock = notify, after_minutes * 60, clock
        self.since, self.alerted = None, False

    def failed(self, in_hours, traded_today=()):
        now = self.clock()
        if self.since is None:
            self.since = now
        if self.alerted or not in_hours or now - self.since < self.after:
            return
        self.alerted = True
        body = ("No connection for %d min: no new trades, and no 15:55 close-out until it is back. "
                "Check the PC's internet." % ((now - self.since) // 60))
        if traded_today:
            body = ("Traded today: %s. Their stop/target sit at Alpaca but expire at 16:00; "
                    "close them in the Alpaca app if this lasts. " % ", ".join(traded_today)) + body
        self.notify("Autopilot can't reach Alpaca", body)

    def ok(self):
        if self.alerted:
            self.notify("Autopilot back online",
                        "Alpaca reachable again after %d min." % ((self.clock() - self.since) // 60))
        self.since, self.alerted = None, False


def day_summary():
    """One end-of-day alert: trades taken and the account's P&L for the day. Never raises."""
    try:
        cfg, _ = load_config()
        acct = make_api(cfg).account()
        pnl = float(acct.get("equity") or 0) - float(acct.get("last_equity") or 0)
        traded = _traded_today()
        notify_user("Autopilot day over: %s$%.2f" % ("+" if pnl >= 0 else "-", abs(pnl)),
                    "%d trade(s): %s. Equity $%s. Everything closed by the flat-by time." % (
                        len(traded), ", ".join(traded) or "none", acct.get("equity")), priority="default")
    except Exception as e:
        log("  day summary not sent: %s" % e)


def _traded_today():
    st = read_json(STATE, {}) or {}
    return list(st.get("traded") or []) if st.get("date") == ny_now().strftime("%Y-%m-%d") else []


def cmd_run(a):
    watch = None
    if a.loop and not a.dry_run:
        if not single_instance():
            log("another autopilot is already running (%s is locked); this one exits" % LOCK)
            return 0
        keep_awake()
        try:
            mins_ = int(load_config()[1].get("outage_alert_minutes", 5))
        except Exception:
            mins_ = 5
        watch = OutageWatch(notify_user, mins_)
    while True:
        try:
            status, msg = cycle(dry=a.dry_run)
            log("cycle: %s" % msg)
            if watch:
                watch.ok()
        except AutoError as e:
            log("ERROR: %s" % e)
            status = "error"
            if watch and is_connectivity_error(e):
                watch.failed(market_hours_guess(ny_now()), _traded_today())
            if not a.loop or "enabled" in str(e) or "live_acknowledged" in str(e) or "ALPACA_" in str(e):
                return 1
        except Exception as e:
            # Never let one unexpected error (network blip, bad data) kill the loop.
            log("ERROR (unexpected): %s: %s" % (type(e).__name__, e))
            log("  " + traceback.format_exc().strip().splitlines()[-2].strip())
            status = "error"
            if not a.loop:
                return 1
        if status in ("done", "nosession") and not a.dry_run:
            write_pnl()
            if status == "done":
                day_summary()
        if not a.loop or status in ("done", "nosession"):
            return 0
        if status == "closed":
            time.sleep(300)
        else:
            try:
                every = int(load_config()[1]["loop_every_seconds"])
            except Exception:                    # config mid-edit: keep looping
                every = 60
            time.sleep(every)


def write_pnl():
    """Refresh trader/pnl.html after the session. Never fails the run."""
    script = os.path.join(HERE, "pnl.py")
    if not os.path.exists(script):
        return
    try:
        subprocess.run([PY, script], timeout=120)
    except Exception as e:
        log("pnl report not refreshed: %s" % e)


def cmd_check(a):
    cfg, auto = load_config()
    paper = bool(cfg.get("paper", True))
    print("account:  %s" % ("PAPER" if paper else "LIVE, REAL MONEY"))
    print("enabled:  %s   live_acknowledged: %s" % (auto["enabled"], auto["live_acknowledged"]))
    print("limits:   $%s budget, $%s max loss a trade, $%s a day, %s trades a day, flat by %s" % (
        cfg.get("budget"), cfg.get("max_loss_per_trade_usd"), cfg.get("max_daily_loss_usd"),
        cfg.get("max_trades_per_day"), cfg.get("flat_by", "15:55")))
    print("kill switch: %s" % ("ON (trader/STOP exists)" if os.path.exists(STOP_FILE) else "off"))
    print("keys:     %s / %s%s" % (cfg.get("alpaca_key_env") or "ALPACA_API_KEY",
                                   cfg.get("alpaca_secret_env") or "ALPACA_SECRET_KEY",
                                   ("   refuses: " + ", ".join(cfg["refuse_accounts"])) if cfg.get("refuse_accounts") else ""))
    print("label:    %s   P-9: %s" % (cfg.get("label") or "Autopilot", auto.get("p9_mode")))
    api = make_api(cfg)
    acct = api.account()
    print("alpaca:   %s, cash $%s, status %s" % (acct.get("account_number"), acct.get("cash"), acct.get("status")))
    c = api.clock()
    print("market:   %s (next open %s, next close %s)" % ("OPEN" if c.get("is_open") else "closed",
                                                         c.get("next_open"), c.get("next_close")))
    fa, eu = session_times(cfg, c)
    print("session:  entries %s-%s, flat by %s (fitted to that close)" % (
        cfg.get("no_entries_before", "09:45"), fmt_hhmm(eu), fmt_hhmm(fa)))
    print("New York: %s" % ny_now().strftime("%Y-%m-%d %H:%M"))
    return 0


def cmd_flatten(a):
    cfg, _ = load_config()
    api = make_api(cfg)
    st = today_state(ny_now().strftime("%Y-%m-%d"))
    left = flatten(api, st, "by hand")
    if left:
        print("STILL OPEN: %s. Close them in the Alpaca dashboard." % ", ".join(left), file=sys.stderr)
        return 1
    return 0


def cmd_log(a):
    day = ny_now().strftime("%Y-%m-%d")
    try:
        with open(LOG, encoding="utf-8") as f:
            for line in f:
                if line.startswith(day) or a.all:
                    print(line.rstrip())
    except OSError:
        print("no log yet")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--loop", action="store_true", help="keep going until flat_by")
    p.add_argument("--dry-run", action="store_true", help="every gate, but place nothing")
    p.add_argument("--project", default=".", help="the folder that holds trader/")
    p = sub.add_parser("check")
    p.add_argument("--project", default=".")
    p = sub.add_parser("flatten")
    p.add_argument("--project", default=".")
    p = sub.add_parser("log")
    p.add_argument("--all", action="store_true")
    p.add_argument("--project", default=".")
    a = ap.parse_args(argv)
    os.chdir(a.project)
    try:
        return {"run": cmd_run, "check": cmd_check, "flatten": cmd_flatten, "log": cmd_log}[a.cmd](a)
    except AutoError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
