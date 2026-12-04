"""P-9 breadth filter: the check itself, the shadow log, and that shadow mode never changes
what the bot trades. No network: Alpaca, the scan and vet() are fakes."""
import csv
import datetime
import os
import shutil
import tempfile
import unittest
from unittest import mock

from _load import load

at = load("trader-autotrade", "autotrade")

AUTO = dict(at.DEFAULTS, p9_min_breakout_time="10:00", p9_min_breadth=4)


def hit(sym, bar_start):
    return {"symbol": sym, "bar_start": bar_start, "price": 100.0, "or_high": 99.5, "or_low": 98.0}


# 9:45 TSLA, 9:50 HOOD, 10:00 MRVL + AAPL, 10:15 AMD, 10:20 INTC
HITS = [hit("TSLA", "09:45"), hit("HOOD", "09:50"), hit("MRVL", "10:00"), hit("AAPL", "10:00"),
        hit("AMD", "10:15"), hit("INTC", "10:20")]


class Check(unittest.TestCase):
    def check(self, sym, hits=HITS, auto=AUTO):
        h = next(x for x in hits if x["symbol"] == sym)
        return at.p9_check(h, hits, auto)

    def test_early_breakout_fails_on_time(self):
        ok, breadth, why = self.check("TSLA")
        self.assertFalse(ok)
        self.assertEqual(breadth, 1)
        self.assertIn("09:50, not after 10:00", why)

    def test_bar_closing_exactly_at_10_fails(self):
        hits = [hit("A", "09:45"), hit("B", "09:50"), hit("C", "09:50"), hit("D", "09:55")]
        ok, breadth, why = self.check("D", hits)
        self.assertFalse(ok)
        self.assertEqual(breadth, 4)
        self.assertIn("10:00, not after 10:00", why)

    def test_breadth_counts_same_bar_and_earlier(self):
        ok, breadth, _ = self.check("MRVL")
        self.assertTrue(ok)
        self.assertEqual(breadth, 4)              # TSLA, HOOD, MRVL, AAPL

    def test_late_but_narrow_fails_on_breadth(self):
        hits = [hit("TSLA", "09:45"), hit("AMD", "10:15")]
        ok, breadth, why = self.check("AMD", hits)
        self.assertFalse(ok)
        self.assertEqual(breadth, 2)
        self.assertIn("2 broken out by then, needs 4", why)

    def test_later_breakouts_do_not_count(self):
        _, breadth, _ = self.check("AMD")
        self.assertEqual(breadth, 5)              # INTC at 10:20 is not counted


class Record(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "journal", "shadow_p9.csv")
        self.p = [mock.patch.object(at, "P9_LOG", self.path), mock.patch.object(at, "log")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()
        shutil.rmtree(self.dir)

    def rows(self):
        with open(self.path, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def test_one_row_per_breakout_per_day(self):
        st = {}
        at.p9_record(st, "2026-12-04", HITS[:2], AUTO)    # the 9:55 scan
        at.p9_record(st, "2026-12-04", HITS[:4], AUTO)    # 10:05: both 10:00 bars are in
        at.p9_record(st, "2026-12-04", HITS, AUTO)        # 10:25
        rows = self.rows()
        self.assertEqual([r["symbol"] for r in rows], ["TSLA", "HOOD", "MRVL", "AAPL", "AMD", "INTC"])
        self.assertEqual({r["symbol"]: r["p9"] for r in rows},
                         {"TSLA": "skip", "HOOD": "skip", "MRVL": "take", "AAPL": "take",
                          "AMD": "take", "INTC": "take"})
        self.assertEqual(st["p9"]["TSLA"], "skip")

    def test_header_written_once(self):
        st = {}
        at.p9_record(st, "2026-12-04", HITS[:1], AUTO)
        at.p9_record(st, "2026-12-04", HITS[1:2], AUTO)
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(sum(1 for line in f if line.startswith("date,")), 1)


class CycleModes(unittest.TestCase):
    """shadow: vets exactly what "off" vets. on: P-9 failures are skipped before vet()."""

    def run_cycle(self, mode):
        vetted = []
        state = {"date": "2026-12-04", "traded": [], "skipped": {}, "daily_scan": False}
        auto = dict(AUTO, enabled=True, symbols=["X"], p9_mode=mode, max_candidates_per_cycle=10)
        api = mock.Mock()
        api.clock.return_value = {"is_open": True, "next_open": "", "next_close": "2026-12-04T16:00:00-05:00"}
        wl = {"as_of": "2026-12-04 10:25 ET", "hits": HITS}

        def fake_vet(sym, auto, cfg):
            vetted.append(sym)
            return False, "time machine: test"

        tmp = tempfile.mkdtemp()
        with mock.patch.object(at, "load_config", lambda: ({"paper": True, "no_entries_before": "09:45",
                                                           "max_trades_per_day": 6}, auto)), \
                mock.patch.object(at, "make_api", lambda cfg: api), \
                mock.patch.object(at, "ny_now", lambda: datetime.datetime(2026, 12, 4, 10, 25)), \
                mock.patch.object(at, "today_state", lambda today: state), \
                mock.patch.object(at, "write_json", lambda *a, **k: None), \
                mock.patch.object(at, "sync_portfolio", lambda *a, **k: None), \
                mock.patch.object(at, "session_times", lambda cfg, clock: (955, 630)), \
                mock.patch.object(at, "step", lambda *a, **k: (0, "")), \
                mock.patch.object(at, "read_json", lambda path, default=None: wl), \
                mock.patch.object(at, "vet", fake_vet), \
                mock.patch.object(at, "log"), \
                mock.patch.object(at, "P9_LOG", os.path.join(tmp, "shadow_p9.csv")):
            try:
                at.cycle()
            finally:
                shutil.rmtree(tmp)
        return vetted, state

    def test_shadow_vets_the_same_as_off(self):
        off, _ = self.run_cycle("off")
        shadow, st = self.run_cycle("shadow")
        self.assertEqual(off, shadow)
        self.assertEqual(off, ["TSLA", "HOOD", "MRVL", "AAPL", "AMD", "INTC"])
        self.assertEqual(st["p9"]["TSLA"], "skip")

    def test_off_writes_nothing(self):
        _, st = self.run_cycle("off")
        self.assertNotIn("p9", st)

    def test_on_skips_before_vetting(self):
        vetted, st = self.run_cycle("on")
        self.assertEqual(vetted, ["MRVL", "AAPL", "AMD", "INTC"])
        self.assertTrue(st["skipped"]["TSLA"].startswith("P-9: "))


if __name__ == "__main__":
    unittest.main()
