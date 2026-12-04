"""Earnings and ex-dividend dates for the wheel (P-12, owner's OK 2026-12-04). READ ONLY.

Earnings: estimated from each company's own SEC filings. A US company files an 8-K with item 2.02
("Results of Operations") on each earnings day; a foreign filer (NU) files a burst of 6-Ks that day
(3 or more on one date). The next report is estimated as the same quarter's report a year earlier
plus 364 days (falling back to the last report plus 91 days); the wheel treats it as a window of
+/- buffer days, because the date is an estimate.
Ex-dividend: Alpaca's corporate actions (cash dividends, declared), plus the next one estimated from
the last two ex-dates' spacing when it isn't declared yet.

Cached once a day in options/state/events.json. Any fetch error leaves the date unknown, and the
wheel then skips that stock (fail closed).
"""
import datetime, json, os, urllib.request

SEC_TICKERS = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS = "https://data.sec.gov/submissions/CIK%010d.json"
ALPACA_DATA = "https://data.alpaca.markets"
CACHE = "options/state/events.json"


def estimate_next_earnings(report_dates, today):
    """report_dates: past earnings dates (any order). -> estimated next date after the latest, or None."""
    ds = sorted({d for d in report_dates if d <= today})
    if not ds:
        return None
    last = ds[-1]
    # the same quarter a year earlier, moved forward 364 days, must land one quarter after the last
    cands = [d + datetime.timedelta(days=364) for d in ds]
    cands = [d for d in cands if last + datetime.timedelta(days=45) < d < last + datetime.timedelta(days=140)]
    if cands:
        return min(cands)
    return last + datetime.timedelta(days=91)


def estimate_next_exdiv(ex_dates, today):
    """Declared future ex-dates, or the last one plus the spacing of the last two (quarterly ~91 days)."""
    ds = sorted(set(ex_dates))
    future = [d for d in ds if d >= today]
    if future:
        return future
    if len(ds) >= 2:
        gap = (ds[-1] - ds[-2]).days
        if 20 <= gap <= 200:
            nxt = ds[-1] + datetime.timedelta(days=gap)
            while nxt < today:
                nxt += datetime.timedelta(days=gap)
            return [nxt]
    return []


def earnings_dates_from_filings(recent):
    """SEC submissions 'recent' block -> earnings days (8-K item 2.02, or 3+ 6-Ks on one day)."""
    forms, dates, items = recent.get("form", []), recent.get("filingDate", []), recent.get("items", [])
    out, six = set(), {}
    for f, d, it in zip(forms, dates, items):
        day = datetime.date.fromisoformat(d)
        if f in ("8-K", "8-K/A") and "2.02" in (it or ""):
            out.add(day)
        elif f == "6-K":
            six[day] = six.get(day, 0) + 1
    if not out:
        out = {d for d, n in six.items() if n >= 3}
    return out


class Events:
    def __init__(self, sec_user_agent, alpaca_http=None, fetch=None, cache_path=CACHE):
        self.ua = sec_user_agent
        self.http = alpaca_http
        self.fetch = fetch or self._fetch
        self.cache_path = cache_path
        try:
            with open(cache_path, encoding="utf-8") as f:
                self.cache = json.load(f)
        except (OSError, ValueError):
            self.cache = {}

    def _fetch(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": self.ua, "Accept-Encoding": "identity"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
            with open(self.cache_path, "w", encoding="utf-8") as f:
                json.dump(self.cache, f, indent=1)
        except OSError:
            pass

    def info(self, sym, today):
        """-> {"earnings": iso or None, "exdiv": [iso, ...]}; cached per symbol per day."""
        key = today.isoformat()
        c = self.cache.get(sym)
        if c and c.get("day") == key:
            return c
        out = {"day": key, "earnings": None, "exdiv": [], "error": None}
        try:
            if "_cik" not in self.cache or self.cache["_cik"].get("day", "") < (today - datetime.timedelta(days=7)).isoformat():
                t = self.fetch(SEC_TICKERS)
                self.cache["_cik"] = {"day": key, "map": {v["ticker"]: v["cik_str"] for v in t.values()}}
            cik = self.cache["_cik"]["map"].get(sym)
            if cik:
                recent = self.fetch(SEC_SUBMISSIONS % int(cik))["filings"]["recent"]
                nxt = estimate_next_earnings(earnings_dates_from_filings(recent), today)
                out["earnings"] = nxt.isoformat() if nxt else None
        except Exception as e:
            out["error"] = "SEC: %s" % type(e).__name__
        try:
            if self.http is not None:
                q = "/v1/corporate-actions?symbols=%s&types=cash_dividend&start=%s&end=%s&limit=100" % (
                    sym, (today - datetime.timedelta(days=400)).isoformat(), (today + datetime.timedelta(days=120)).isoformat())
                r = self.http.call("GET", ALPACA_DATA + q)
                exs = [datetime.date.fromisoformat(x["ex_date"]) for x in
                       ((r.get("corporate_actions") or {}).get("cash_dividends") or []) if x.get("ex_date")]
                out["exdiv"] = [d.isoformat() for d in estimate_next_exdiv(exs, today)]
        except Exception as e:
            out["error"] = (out["error"] + "; " if out["error"] else "") + "dividends: %s" % type(e).__name__
        self.cache[sym] = out
        self._save()
        return out


def put_blocked(info, today, expiry, buffer_days=7, unknown="skip"):
    """Reason a put expiring on `expiry` must not be sold, or None. The estimated earnings date,
    widened by buffer_days, must not touch [today, expiry]."""
    e = info.get("earnings")
    if not e:
        return None if unknown == "allow" else "no earnings date (%s)" % (info.get("error") or "none found")
    d = datetime.date.fromisoformat(e)
    lo, hi = d - datetime.timedelta(days=buffer_days), d + datetime.timedelta(days=buffer_days)
    if lo <= expiry and hi >= today:
        return "earnings ~%s within %d days of the %s expiry" % (e, buffer_days, expiry.isoformat())
    return None


def call_blocked(info, today, expiry):
    """Reason a covered call expiring on `expiry` must not be sold: an ex-dividend date before expiry
    (calls get exercised early to capture the dividend), or None."""
    for x in info.get("exdiv") or []:
        d = datetime.date.fromisoformat(x)
        if today <= d <= expiry:
            return "ex-dividend %s before the %s expiry" % (x, expiry.isoformat())
    return None
