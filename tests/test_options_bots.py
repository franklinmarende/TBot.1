"""Options bots (trader-options/options_bots.py). No network: the market is a fake, and the
paper broker is only exercised up to its account guard."""
import datetime
import unittest

from _load import load

ob = load("trader-options", "options_bots")

TODAY = datetime.date(2026, 12, 3)


def occ(root, exp, kind, strike):
    return "%s%s%s%08d" % (root, exp.strftime("%y%m%d"), "C" if kind == "call" else "P", round(strike * 1000))


class FakeMarket:
    def __init__(self, prices, iv=0.35):
        self.prices, self.iv, self.over = dict(prices), iv, {}

    def price(self, s):
        return self.prices[s]

    def _q(self, root, exp, kind, k, oi=1000):
        S = self.prices[root]
        T = (exp - TODAY).days / 365.0
        p = ob.bs(S, k, T, self.iv, kind)[0]
        sym = occ(root, exp, kind, k)
        bid, ask = self.over.get(sym, (round(max(p - 0.005, 0.01), 3), round(p + 0.005, 3)))
        return dict(symbol=sym, bid=bid, ask=ask, strike=k, exp=exp, kind=kind, oi=oi)

    def chain(self, root, kind, dmin, dmax, today):
        S = self.prices[root]
        out = []
        for d in (dmin, (dmin + dmax) // 2, dmax):
            exp = today + datetime.timedelta(d)
            for i in range(-10, 11):
                k = round(S * (1 + i * 0.025), 0 if S > 50 else 1)
                out.append(self._q(root, exp, kind, k))
        return out

    def option_quote(self, sym):
        root, exp, kind, k = ob.parse_occ(sym)
        q = self._q(root, exp, kind, k)
        return q["bid"], q["ask"]


W = dict(ob.DEFAULTS["wheel"], symbols=["F", "T"], budget_usd=5000, max_sector_pct=100, max_delta_pct=1000)
G = dict(ob.DEFAULTS["gamma"], underlying="SPY", max_premium_usd=6000)


class Pricing(unittest.TestCase):
    def test_put_call_parity_and_deltas(self):
        S, K, T, v = 100.0, 100.0, 30 / 365.0, 0.3
        c, dc, gc, _ = ob.bs(S, K, T, v, "call")
        p, dp, gp, _ = ob.bs(S, K, T, v, "put")
        self.assertAlmostEqual(c - p, S - K * __import__("math").exp(-ob.R_FREE * T), places=6)
        self.assertTrue(0.5 < dc < 0.6 and -0.5 < dp < -0.4)
        self.assertAlmostEqual(gc, gp)

    def test_implied_vol_round_trip(self):
        price = ob.bs(50, 48, 20 / 365.0, 0.42, "put")[0]
        self.assertAlmostEqual(ob.implied_vol(price, 50, 48, 20 / 365.0, "put"), 0.42, places=3)

    def test_parse_occ(self):
        self.assertEqual(ob.parse_occ("F261211P00012500"), ("F", datetime.date(2026, 12, 11), "put", 12.5))


class Shadow(unittest.TestCase):
    def test_short_option_premium_realized_on_buyback(self):
        st = {}
        b = ob.ShadowBroker(st)
        b.trade("X", -1, 0.80, "sell", mult=100)
        b.trade("X", 1, 0.30, "buy back", mult=100)
        self.assertAlmostEqual(st["realized"], 50.0)
        self.assertEqual(st["positions"], {})

    def test_stock_round_trip(self):
        st = {}
        b = ob.ShadowBroker(st)
        b.trade("SPY", 30, 100.0, "hedge")
        b.trade("SPY", -10, 103.0, "hedge")
        self.assertAlmostEqual(st["realized"], 30.0)
        self.assertEqual(st["positions"]["SPY"]["qty"], 20)


class Wheel(unittest.TestCase):
    def setUp(self):
        self.m = FakeMarket({"F": 11.5, "T": 27.0})
        self.st = {}
        self.b = ob.ShadowBroker(self.st)

    def run_once(self, **kw):
        return ob.wheel_cycle(self.m, self.b, self.st, W, TODAY, 11 * 60, 16 * 60, **kw)

    def test_sells_puts_within_budget_and_delta_range(self):
        acts = self.run_once()
        puts = [s for s in self.st["positions"] if ob.parse_occ(s)[2] == "put"]
        self.assertTrue(puts, acts)
        secured = sum(ob.parse_occ(s)[3] * 100 for s in puts)
        self.assertLessEqual(secured, W["budget_usd"])
        for s in puts:
            _, exp, _, k = ob.parse_occ(s)
            self.assertTrue(7 <= (exp - TODAY).days <= 21)
            self.assertLess(k, self.m.prices[ob.parse_occ(s)[0]])       # out of the money

    def test_no_new_puts_in_last_30_minutes(self):
        acts = ob.wheel_cycle(self.m, self.b, self.st, W, TODAY, 15 * 60 + 45, 16 * 60)
        self.assertEqual(self.st["positions"], {})

    def test_take_profit_and_stop_loss(self):
        self.run_once()
        sym = next(iter(self.st["positions"]))
        self.m.over[sym] = (0.01, 0.02)                                  # premium decayed
        acts = self.run_once()
        self.assertTrue(any(a.startswith("TAKE PROFIT") for a in acts), acts)
        self.assertGreater(self.st["realized"], 0)
        st2 = {}
        b2 = ob.ShadowBroker(st2)
        ob.wheel_cycle(self.m, b2, st2, dict(W, symbols=["F"]), TODAY, 11 * 60, 16 * 60)
        sym2 = next(iter(st2["positions"]))
        self.m.over[sym2] = (5.0, 5.1)                                   # blew through 3x
        acts = ob.wheel_cycle(self.m, b2, st2, dict(W, symbols=[]), TODAY, 11 * 60, 16 * 60)
        self.assertTrue(any(a.startswith("STOP LOSS") for a in acts), acts)
        self.assertLess(st2["realized"], 0)

    def test_no_stop_when_multiple_is_zero(self):
        """V1 (P-18): stop_loss_multiple 0 holds the put through a blow-out; take profit still works."""
        w = dict(W, symbols=["F"], stop_loss_multiple=0)
        ob.wheel_cycle(self.m, self.b, self.st, w, TODAY, 11 * 60, 16 * 60)
        sym = next(iter(self.st["positions"]))
        self.m.over[sym] = (5.0, 5.1)                                    # far past 3x
        acts = ob.wheel_cycle(self.m, self.b, self.st, dict(w, symbols=[]), TODAY, 11 * 60, 16 * 60)
        self.assertFalse(any("STOP LOSS" in a for a in acts), acts)
        self.assertIn(sym, self.st["positions"])
        self.m.over[sym] = (0.0, 0.001)
        acts = ob.wheel_cycle(self.m, self.b, self.st, dict(w, symbols=[]), TODAY, 11 * 60, 16 * 60)
        self.assertTrue(any(a.startswith("TAKE PROFIT") for a in acts), acts)

    def test_assignment_then_covered_call_above_cost(self):
        self.run_once()
        put = next(s for s in self.st["positions"] if s.startswith("F"))
        sold = -self.st["positions"][put]["qty"]                         # per-stock sizing: may be > 1
        root, exp, _, k = ob.parse_occ(put)
        self.m.prices["F"] = k - 1.0                                     # finishes in the money
        acts = ob.wheel_cycle(self.m, self.b, self.st, W, exp, 16 * 60 + 5, 16 * 60, after_close=True)
        self.assertTrue(any(a.startswith("ASSIGNED F") for a in acts), acts)
        self.assertEqual(self.st["positions"]["F"]["qty"], 100 * sold)
        acts = ob.wheel_cycle(self.m, self.b, self.st, dict(W, symbols=[]), exp, 11 * 60, 16 * 60)
        calls = [s for s in self.st["positions"] if s.startswith("F") and len(s) > 15 and ob.parse_occ(s)[2] == "call"]
        self.assertEqual(len(calls), 1, acts)
        self.assertEqual(-self.st["positions"][calls[0]]["qty"], sold)  # one call per 100 shares
        self.assertGreaterEqual(ob.parse_occ(calls[0])[3], k)


class Gamma(unittest.TestCase):
    def setUp(self):
        self.m = FakeMarket({"SPY": 600.0}, iv=0.18)
        self.st = {}
        self.b = ob.ShadowBroker(self.st)

    def test_opens_atm_straddle_under_cap(self):
        acts = ob.gamma_cycle(self.m, self.b, self.st, G, TODAY)
        self.assertTrue(acts[0].startswith("BUY STRADDLE"), acts)
        self.assertLessEqual(self.st["cost"], G["max_premium_usd"])
        kinds = sorted(ob.parse_occ(s)[2] for s in self.st["legs"])
        self.assertEqual(kinds, ["call", "put"])

    def test_skips_when_too_expensive(self):
        acts = ob.gamma_cycle(self.m, self.b, self.st, dict(G, max_premium_usd=100), TODAY)
        self.assertIn("no straddle", acts[0])

    def test_hedges_after_a_move(self):
        ob.gamma_cycle(self.m, self.b, self.st, G, TODAY)
        self.m.prices["SPY"] = 615.0                                     # straddle now long delta
        acts = ob.gamma_cycle(self.m, self.b, self.st, G, TODAY)
        self.assertTrue(any(a.startswith("HEDGE -") for a in acts), acts)
        self.assertLess(self.st["positions"]["SPY"]["qty"], 0)

    def test_closes_on_max_loss(self):
        ob.gamma_cycle(self.m, self.b, self.st, G, TODAY)
        self.m.iv = 0.05                                                 # vol crush
        acts = ob.gamma_cycle(self.m, self.b, self.st, dict(G, max_loss_usd=50), TODAY)
        self.assertTrue(any(a.startswith("CLOSE STRADDLE (max loss") for a in acts), acts)
        self.assertNotIn("legs", self.st)
        self.assertEqual({s: p for s, p in self.st["positions"].items() if p["qty"]}, {})

    def test_kill_switch_closes(self):
        ob.gamma_cycle(self.m, self.b, self.st, G, TODAY)
        acts = ob.gamma_cycle(self.m, self.b, self.st, G, TODAY, force_exit=True)
        self.assertTrue(acts[0].startswith("CLOSE STRADDLE (kill switch)"), acts)


class SlowBroker(ob.ShadowBroker):
    """Like paper mode when limit orders sit unfilled: trade() only adds a working order."""
    name = "paper"

    def __init__(self, st):
        super().__init__(st)
        self.working, self.sent = {}, []

    def pending(self):
        return dict(self.working)

    def trade(self, sym, qty, price, note, mult=1):
        self.working[sym] = self.working.get(sym, 0) + qty
        self.sent.append((sym, qty, note))
        return price


class PendingOrders(unittest.TestCase):
    """Paper-mode bug fix (2026-12-04): an unfilled order must not be placed again."""

    def setUp(self):
        self.m = FakeMarket({"F": 11.5, "T": 27.0})

    def test_unfilled_put_is_not_sold_again_and_counts_against_budget(self):
        st = {}
        b = SlowBroker(st)
        ob.wheel_cycle(self.m, b, st, W, TODAY, 11 * 60, 16 * 60)
        first = list(b.sent)
        self.assertTrue(first)
        ob.wheel_cycle(self.m, b, st, W, TODAY, 11 * 60 + 30, 16 * 60)
        self.assertEqual(b.sent, first)                     # nothing new while they are working
        roots = [ob.parse_occ(s)[0] for s, _, _ in b.sent]
        self.assertEqual(len(roots), len(set(roots)))
        secured = sum(ob.parse_occ(s)[3] * 100 for s, q, _ in b.sent if q < 0)
        self.assertLessEqual(secured, W["budget_usd"])

    def test_working_buyback_is_not_sent_twice(self):
        st = {}
        filled = ob.ShadowBroker(st)
        ob.wheel_cycle(self.m, filled, st, dict(W, symbols=["F"]), TODAY, 11 * 60, 16 * 60)
        sym = next(iter(st["positions"]))
        self.m.over[sym] = (0.01, 0.02)                     # premium decayed: take profit
        b = SlowBroker(st)
        ob.wheel_cycle(self.m, b, st, dict(W, symbols=[]), TODAY, 11 * 60, 16 * 60)
        ob.wheel_cycle(self.m, b, st, dict(W, symbols=[]), TODAY, 11 * 60 + 30, 16 * 60)
        buybacks = [x for x in b.sent if x[0] == sym and x[1] > 0]
        self.assertEqual(len(buybacks), 1)

    def test_shadow_has_nothing_pending(self):
        self.assertEqual(ob.ShadowBroker({}).pending(), {})


class Keys(unittest.TestCase):
    def setUp(self):
        import os
        self.os = os

    def test_configured_key_names(self):
        from unittest import mock
        env = {"ALPACA_P9_API_KEY": "k9", "ALPACA_P9_SECRET_KEY": "s9"}
        cfg = dict(ob.DEFAULTS, mode="paper", alpaca_key_env="ALPACA_P9_API_KEY",
                   alpaca_secret_env="ALPACA_P9_SECRET_KEY")
        with mock.patch.dict(self.os.environ, env), mock.patch.object(ob, "env_value", self.os.environ.get):
            mkt, _ = ob.make_clients(cfg)
        self.assertEqual((mkt.http.key, mkt.http.secret), ("k9", "s9"))

    def test_missing_paper_keys_name_the_variables(self):
        from unittest import mock
        cfg = dict(ob.DEFAULTS, mode="paper", alpaca_key_env="NOPE_KEY", alpaca_secret_env="NOPE_SECRET")
        with mock.patch.object(ob, "env_value", lambda n: ""):
            with self.assertRaises(ob.BotError) as e:
                ob.make_clients(cfg)
        self.assertIn("NOPE_KEY", str(e.exception))


class Sizing(unittest.TestCase):
    """Per-stock sizing (2026-12-04): several puts on a cheap stock, at least one on a dear one."""

    def test_put_contracts_rules(self):
        w = dict(ob.DEFAULTS["wheel"], max_contracts=10)
        self.assertEqual(ob.put_contracts(1100, 100000, 8333, w), 7)          # cheap stock: 7 puts
        self.assertEqual(ob.put_contracts(9400, 100000, 8333, w), 1)          # dearer than the share: 1
        self.assertEqual(ob.put_contracts(9400, 9000, 8333, w), 0)            # no room left for one
        self.assertEqual(ob.put_contracts(1100, 3000, 8333, w), 2)            # budget left caps it
        self.assertEqual(ob.put_contracts(500, 100000, 8333, dict(w, max_contracts=5)), 5)
        self.assertEqual(ob.put_contracts(1100, 100000, 8333, w, open_interest=30), 3)   # a tenth of OI

    def test_wheel_sizes_within_budget(self):
        m = FakeMarket({"F": 11.5, "T": 27.0})
        st = {}
        b = ob.ShadowBroker(st)
        w = dict(W, budget_usd=10000)                                 # 5,000 a stock
        acts = ob.wheel_cycle(m, b, st, w, TODAY, 11 * 60, 16 * 60)
        qty = {ob.parse_occ(s)[0]: -p["qty"] for s, p in st["positions"].items()}
        secured = sum(ob.parse_occ(s)[3] * 100 * -p["qty"] for s, p in st["positions"].items())
        self.assertGreater(qty.get("F", 0), 1, acts)                  # several puts on the cheap stock
        self.assertLessEqual(secured, w["budget_usd"])
        self.assertTrue(any(" x%d @" % qty["F"] in a for a in acts), acts)


class Guard(unittest.TestCase):
    """Checks against Alpaca's own records (2026-12-04): a breach blocks new orders."""
    W = dict(ob.DEFAULTS["wheel"], budget_usd=10000)

    def test_clean_book_passes(self):
        opts = {"F261211P00011000": {"qty": -5, "avg": 0.2, "mult": 100}}
        self.assertEqual(ob.guard_problems(opts, {}, {}, self.W, 1000000), [])

    def test_long_option_is_flagged(self):
        opts = {"F261211P00011000": {"qty": 1, "avg": 0.2, "mult": 100}}
        self.assertIn("long option", ob.guard_problems(opts, {}, {}, self.W, None)[0])

    def test_exposure_over_budget_counts_working_puts(self):
        opts = {"F261211P00011000": {"qty": -5, "avg": 0.2, "mult": 100}}      # $5,500
        pend = {"T261211P00027000": -2}                                         # +$5,400
        self.assertTrue(any("over the" in p for p in ob.guard_problems(opts, {}, pend, self.W, None)))

    def test_new_put_on_a_held_stock(self):
        opts = {"F261211P00011000": {"qty": -1, "avg": 0.2, "mult": 100}}
        pend = {"F261218P00010500": -1}
        self.assertTrue(any("already held: F" in p for p in ob.guard_problems(opts, {}, pend, self.W, None)))

    def test_cash_must_cover_assignment(self):
        opts = {"F261211P00011000": {"qty": -5, "avg": 0.2, "mult": 100}}
        self.assertTrue(any("does not cover" in p for p in ob.guard_problems(opts, {}, {}, self.W, 1000)))

    def test_guard_blocks_new_puts_but_not_exits(self):
        m = FakeMarket({"F": 11.5, "T": 27.0})
        st = {}
        b = SlowBroker(st)
        b.cash = lambda: 100.0                                    # can't cover anything
        st["positions"]["F261211P00011000"] = {"qty": -2, "avg": 0.5, "mult": 100}
        acts = ob.wheel_cycle(m, b, st, W, TODAY, 11 * 60, 16 * 60)
        self.assertTrue(acts[0].startswith("GUARD: no new orders"), acts)
        self.assertFalse(any(q < 0 for _, q, _ in b.sent), b.sent)        # no new put sold


class PaperEvents(unittest.TestCase):
    def test_assignment_expiry_and_own_buyback(self):
        st, meta = {}, {"F261211P00011000": 0.2, "T261211P00027000": 0.3, "BAC261211P00045000": 0.4}
        held = {"F261211P00011000": {"qty": -2, "mult": 100}, "T261211P00027000": {"qty": -1, "mult": 100},
                "BAC261211P00045000": {"qty": -1, "mult": 100}}
        self.assertEqual(ob.paper_events(st, held, {}, meta), [])            # first look: nothing to report
        st["closed_by_bot"] = ["BAC261211P00045000"]                         # we bought this one back
        stocks = {"F": {"qty": 200, "avg": 11.0, "mult": 1}}
        acts = ob.paper_events(st, {}, stocks, meta)
        self.assertTrue(any(a.startswith("ASSIGNED F: put F261211P00011000 x2, now hold 200") for a in acts), acts)
        self.assertTrue(any(a.startswith("CLOSED by Alpaca (expired or assigned) T261211P00027000") for a in acts), acts)
        self.assertFalse(any("BAC" in a for a in acts), acts)
        self.assertEqual(st["closed_by_bot"], [])
        acts = ob.paper_events(st, {}, {}, meta)
        self.assertEqual(acts, ["CALLED AWAY F: shares 200 -> 0"])


class KillSwitch(unittest.TestCase):
    def test_stop_file_means_no_wheel_orders(self):
        import os, shutil, tempfile
        from unittest import mock
        tmp = tempfile.mkdtemp()
        cwd = os.getcwd()
        try:
            os.chdir(tmp)
            os.makedirs("options")
            open(ob.STOP_FILE, "w").close()
            with open(ob.CONFIG, "w") as f:
                f.write('{"gamma": {"enabled": false}}')           # as configured: wheel only
            sent = []

            class Clock:
                def clock(self):
                    return {"is_open": True, "next_close": "2026-12-04T16:00:00-05:00"}

            class B(ob.ShadowBroker):
                def trade(self, *a, **k):
                    sent.append(a)
            with mock.patch.object(ob, "make_clients", lambda cfg: (Clock(), lambda st: B(st))), \
                    mock.patch.object(ob, "log"), mock.patch.object(ob, "phone_push", lambda *a, **k: True), \
                    mock.patch.object(ob, "ny_now", lambda: datetime.datetime(2026, 12, 4, 11, 0)):
                _, out = ob.cycle(force_wheel=True)
            self.assertEqual(out["wheel"], ["kill switch on: no new wheel trades"])
            self.assertEqual(sent, [])
        finally:
            os.chdir(cwd)
            shutil.rmtree(tmp)


class Caps(unittest.TestCase):
    """P-13 (owner's OK 2026-12-04): cash per sector and the book's total delta are capped."""

    def test_sector_of_and_exposure(self):
        w = dict(ob.DEFAULTS["wheel"])
        self.assertEqual(ob.sector_of("BAC", w), "banks")
        self.assertEqual(ob.sector_of("ZZZ", w), "ZZZ")                       # unlisted: its own sector
        opts = {"BAC261211P00045000": {"qty": -2, "avg": 0.5, "mult": 100}}
        stocks = {"WFC": {"qty": 100, "avg": 80.0, "mult": 1}}
        pend = {"SOFI261211P00013000": -3}
        ex = ob.sector_exposure(opts, stocks, pend, w)
        self.assertEqual(ex, {"banks": 9000 + 8000, "fintech": 3900})

    def test_sector_cap_trims_contracts(self):
        m = FakeMarket({"SOFI": 13.0, "NU": 12.0})
        st = {}
        b = ob.ShadowBroker(st)
        w = dict(ob.DEFAULTS["wheel"], symbols=["SOFI", "NU"], budget_usd=20000,
                 max_sector_pct=10, max_delta_pct=1000)                     # fintech cap $2,000
        acts = ob.wheel_cycle(m, b, st, w, TODAY, 11 * 60, 16 * 60)
        secured = sum(ob.parse_occ(s)[3] * 100 * -p["qty"] for s, p in st["positions"].items())
        self.assertLessEqual(secured, 2000, acts)
        self.assertTrue(any("cap" in a for a in acts), acts)

    def test_delta_cap_counts_the_existing_book(self):
        m = FakeMarket({"F": 11.5, "T": 27.0})
        # avg premium 0.10: neither take profit (ask <= 0.05) nor stop (ask >= 0.30) fires
        st = {"positions": {"F261218P00011000": {"qty": -10, "avg": 0.10, "mult": 100}}}
        b = ob.ShadowBroker(st)
        book = ob.book_delta_dollars(m, st["positions"], {}, TODAY)
        self.assertGreater(book, 0)
        w = dict(ob.DEFAULTS["wheel"], symbols=["T"], budget_usd=50000, max_sector_pct=100,
                 max_delta_pct=book / 50000 * 100 + 0.01)                   # no room for more delta
        acts = ob.wheel_cycle(m, b, st, w, TODAY, 11 * 60, 16 * 60)
        self.assertFalse(any(ob.parse_occ(s)[0] == "T" for s in st["positions"]), acts)
        self.assertTrue(any("delta" in a for a in acts), acts)

    def test_defaults_are_25_and_30_percent(self):
        self.assertEqual(ob.DEFAULTS["wheel"]["max_sector_pct"], 25)
        self.assertEqual(ob.DEFAULTS["wheel"]["max_delta_pct"], 30)


class Fills(unittest.TestCase):
    """Council loop 2 (2026-12-05): an order is reported when Alpaca shows the fill, not when sent."""

    def test_filled_partly_filled_not_filled_and_still_working(self):
        st = {"sent": {"INTC261211P00055000": {"qty": -1, "price": 1.03, "note": "cash-secured put", "before": 0},
                       "SOFI261224P00012000": {"qty": -6, "price": 0.22, "note": "cash-secured put", "before": 0},
                       "F261218P00011000": {"qty": -7, "price": 0.11, "note": "cash-secured put", "before": 0},
                       "BAC261218P00045500": {"qty": -1, "price": 0.47, "note": "cash-secured put", "before": 0},
                       "KO261218P00093000": {"qty": 1, "price": 0.20, "note": "take profit", "before": -1}}}
        meta = {"F261218P00011000": 0.11, "INTC261211P00055000": 1.03, "OLD261211P00010000": 0.5}
        opts = {"INTC261211P00055000": {"qty": -1, "mult": 100}, "SOFI261224P00012000": {"qty": -4, "mult": 100}}
        pend = {"BAC261218P00045500": -1}
        acts = ob.fill_events(st, opts, {}, pend, meta)
        self.assertIn("FILLED SELL PUT INTC261211P00055000 x1 @ 1.03", acts)
        self.assertIn("PARTLY FILLED SELL PUT SOFI261224P00012000 4 of 6 @ 0.22", acts)
        self.assertIn("NOT FILLED SELL PUT F261218P00011000 x7 @ 0.11 (expired or cancelled)", acts)
        self.assertIn("FILLED TAKE PROFIT buy-back KO261218P00093000 x1 @ 0.20", acts)
        self.assertEqual(list(st["sent"]), ["BAC261218P00045500"])            # still working: wait
        self.assertEqual(sorted(meta), ["INTC261211P00055000"])               # stale notes dropped

    def test_paper_broker_remembers_what_it_sent(self):
        class Http:
            def call(self, method, url, body=None):
                if url.endswith("/v2/account"):
                    return {"account_number": "PA9OTHER"}
                if url.endswith("/v2/positions"):
                    return [{"symbol": "F261218P00011000", "qty": "-2", "avg_entry_price": "0.1", "asset_class": "us_option"}]
                return {"status": "new"}
        st = {}
        b = ob.PaperBroker(Http(), {"forbid_accounts": ["PA3ZEPONQ"]}, st)
        b.positions()
        from unittest import mock
        with mock.patch.object(ob, "log"):
            b.trade("F261218P00011000", -3, 0.11, "cash-secured put", mult=100)
        self.assertEqual(st["sent"]["F261218P00011000"]["before"], -2)
        self.assertEqual(st["sent"]["F261218P00011000"]["qty"], -3)

    def test_order_lines_are_not_alerted_but_fills_are(self):
        from unittest import mock
        sent = []
        with mock.patch.object(ob, "phone_push", lambda t, b, pr="default": sent.append((b, pr)) or True):
            ob.notify("wheel", ["ORDER SELL PUT F261218P00011000 x7 @ 0.11 (bid/ask 0.11/0.15)",
                                "NOT FILLED SELL PUT F261218P00011000 x7 @ 0.11 (expired or cancelled)",
                                "FILLED STOP LOSS buy-back KO261218P00093000 x1 @ 1.80"],
                      dict(ob.DEFAULTS, mode="paper"), TODAY)
        self.assertEqual([s[0][:10] for s in sent], ["NOT FILLED", "FILLED STO"])
        self.assertEqual(sent[1][1], "high")                                     # stop loss is urgent


class Alerts(unittest.TestCase):
    """Phone alerts (2026-12-04): paper mode only, one per action, errors once a day."""

    def setUp(self):
        from unittest import mock
        self.sent = []
        self.p = [mock.patch.object(ob, "phone_push", lambda t, b, pr="default": self.sent.append((t, b, pr)) or True),
                  mock.patch.object(ob, "log")]
        for p in self.p:
            p.start()
        ob._ALERTED.clear()
        del ob._TRADES_TODAY[:]
        self.paper = dict(ob.DEFAULTS, mode="paper")

    def tearDown(self):
        for p in self.p:
            p.stop()

    def test_shadow_sends_nothing(self):
        ob.notify("wheel", ["SELL PUT F261211P00011000 @ 0.20"], dict(ob.DEFAULTS, mode="shadow"), TODAY)
        self.assertEqual(self.sent, [])

    def test_alerts_off_sends_nothing(self):
        ob.notify("wheel", ["SELL PUT F261211P00011000 @ 0.20"], dict(self.paper, alerts=False), TODAY)
        self.assertEqual(self.sent, [])

    def test_one_alert_per_action_and_skips_are_quiet(self):
        acts = ["SELL PUT F261211P00011000 @ 0.20 (delta -0.25)", "skip T: no quote",
                "STOP LOSS F261211P00011000: sold 0.20, bought back 0.65"]
        n = ob.notify("wheel", acts, self.paper, TODAY)
        self.assertEqual(n, 2)
        self.assertEqual([s[2] for s in self.sent], ["default", "high"])
        self.assertTrue(all(s[0] == "Options wheel [PAPER]" for s in self.sent))
        self.assertEqual(len(ob._TRADES_TODAY), 2)

    def test_same_error_alerts_once_a_day(self):
        for _ in range(5):
            ob.notify("wheel", ["ERROR: cannot reach Alpaca"], self.paper, TODAY)
        ob.notify("wheel", ["ERROR: cannot reach Alpaca"], self.paper, TODAY + datetime.timedelta(1))
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(ob._TRADES_TODAY, [])

    def test_day_summary_flags_long_options(self):
        from unittest import mock

        class B:
            def positions(self):
                return {"F261211P00011000": {"qty": -2, "avg": 0.2, "mult": 100},
                        "T261211C00030000": {"qty": 1, "avg": 0.5, "mult": 100},
                        "KO": {"qty": 100, "avg": 60.0, "mult": 1}}

            def pending(self):
                return {"BAC261218P00045000": -1}
        with mock.patch.object(ob, "load_config", lambda: self.paper), \
                mock.patch.object(ob, "make_clients", lambda cfg: (None, lambda st: B())):
            ob.day_summary()
        title, body, pr = self.sent[-1]
        self.assertEqual(title, "Options wheel day over [PAPER]")
        self.assertIn("Short puts 2 (secures $2200)", body)
        self.assertIn("KO 100", body)
        self.assertIn("Open orders: 1", body)
        self.assertTrue(body.startswith("CHECK: long options T261211C00030000"))
        self.assertEqual(pr, "high")


class PaperGuard(unittest.TestCase):
    class Http:
        def __init__(self, num):
            self.num = num

        def call(self, method, url, body=None):
            assert method == "GET"
            return {"account_number": self.num}

    def test_refuses_the_autopilot_account(self):
        with self.assertRaises(ob.BotError):
            ob.PaperBroker(self.Http("PA3ZEPONQ"), {"forbid_accounts": ["PA3ZEPONQ"]})

    def test_refuses_a_live_account(self):
        with self.assertRaises(ob.BotError):
            ob.PaperBroker(self.Http("123456789"), {"forbid_accounts": []})

    def test_accepts_another_paper_account(self):
        ob.PaperBroker(self.Http("PA9OTHER"), {"forbid_accounts": ["PA3ZEPONQ"]})


if __name__ == "__main__":
    unittest.main()


class BotDir(unittest.TestCase):
    def tearDown(self):
        ob.set_bot_dir("options")

    def test_second_bot_has_its_own_files(self):
        ob.set_bot_dir("options_v1")
        self.assertEqual((ob.CONFIG, ob.STATE_DIR, ob.LOG, ob.HEARTBEAT, ob.STOP_FILE), (
            "options_v1/config.json", "options_v1/state", "options_v1/state/options.log",
            "options_v1/state/heartbeat.json", "options_v1/STOP"))
        ob.set_bot_dir("options")
        self.assertEqual(ob.CONFIG, "options/config.json")

    def test_v1_config_matches_the_tested_rules(self):
        import json, os
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        v1 = json.load(open(os.path.join(root, "trading", "options_v1", "config.json")))
        live = json.load(open(os.path.join(root, "trading", "options", "config.json")))
        w = v1["wheel"]
        self.assertEqual(w["stop_loss_multiple"], 0)
        self.assertEqual(sorted(w["symbols"]), sorted(["XLF", "EEM", "SLV", "XLE", "GDX", "TLT"]))
        self.assertFalse(w["earnings_gate"])
        self.assertFalse(v1["gamma"]["enabled"])
        self.assertEqual(v1["mode"], "paper")
        # never the stock bot's or the live wheel's account, never their keys
        self.assertNotEqual(v1["alpaca_key_env"], live["alpaca_key_env"])
        self.assertNotIn(v1["alpaca_key_env"], ("ALPACA_API_KEY", "ALPACA_P9_API_KEY"))
        self.assertIn("PA3ZEPONQ", v1["forbid_accounts"])
        self.assertIn("PA3ZVKVCS", v1["forbid_accounts"])
        self.assertEqual(v1["require_account"], "PA3O3LSN7")
        for k in ("delta_min", "delta_max", "dte_min", "dte_max", "take_profit_pct"):
            self.assertEqual(w[k], live["wheel"][k], k)


class AccountLock(unittest.TestCase):
    class FakeHttp:
        def __init__(self, num):
            self.num = num

        def call(self, method, url, body=None):
            assert method == "GET"
            return {"account_number": self.num}

    def test_locked_bot_refuses_any_other_account(self):
        cfg = {"forbid_accounts": [], "require_account": "PA3O3LSN7"}
        ob.PaperBroker(self.FakeHttp("PA3O3LSN7"), cfg)                 # the right one is fine
        with self.assertRaises(ob.BotError):
            ob.PaperBroker(self.FakeHttp("PA3ZVKVCS"), cfg)
        ob.PaperBroker(self.FakeHttp("PA3ZVKVCS"), {"forbid_accounts": []})   # no lock: as before
