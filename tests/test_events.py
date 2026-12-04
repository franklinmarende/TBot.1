"""P-12 earnings / ex-dividend gate (events.py). No network: fetches are fakes."""
import datetime
import os
import shutil
import tempfile
import unittest

from _load import load

ev = load("trader-options", "events")
D = datetime.date


class Estimates(unittest.TestCase):
    def test_next_earnings_from_last_year(self):
        reports = [D(2025, 10, 21), D(2026, 2, 10), D(2026, 4, 28), D(2026, 7, 28), D(2026, 10, 27)]   # KO
        self.assertEqual(ev.estimate_next_earnings(reports, D(2026, 12, 4)), D(2027, 2, 9))

    def test_next_earnings_falls_back_to_91_days(self):
        self.assertEqual(ev.estimate_next_earnings([D(2026, 10, 14)], D(2026, 12, 4)), D(2027, 1, 13))
        self.assertIsNone(ev.estimate_next_earnings([], D(2026, 12, 4)))

    def test_filings_8k_and_6k_bursts(self):
        recent = {"form": ["8-K", "8-K", "10-Q"], "filingDate": ["2026-10-14", "2026-11-02", "2026-10-30"],
                  "items": ["2.02,9.01", "8.01", ""]}
        self.assertEqual(ev.earnings_dates_from_filings(recent), {D(2026, 10, 14)})
        nu = {"form": ["6-K"] * 4 + ["6-K"], "filingDate": ["2026-11-12"] * 4 + ["2026-10-23"], "items": [""] * 5}
        self.assertEqual(ev.earnings_dates_from_filings(nu), {D(2026, 11, 12)})

    def test_exdiv_declared_or_estimated(self):
        self.assertEqual(ev.estimate_next_exdiv([D(2026, 9, 15), D(2026, 12, 15)], D(2026, 12, 4)), [D(2026, 12, 15)])
        self.assertEqual(ev.estimate_next_exdiv([D(2026, 9, 4), D(2026, 12, 4)], D(2026, 12, 5)), [D(2027, 3, 5)])
        self.assertEqual(ev.estimate_next_exdiv([], D(2026, 12, 5)), [])


class Gate(unittest.TestCase):
    T = D(2026, 12, 4)

    def test_put_spanning_earnings_is_blocked(self):
        info = {"earnings": "2026-12-20", "exdiv": []}
        self.assertIn("earnings ~2026-12-20", ev.put_blocked(info, self.T, D(2026, 12, 18)))

    def test_put_expiring_well_before_earnings_is_fine(self):
        info = {"earnings": "2027-01-14", "exdiv": []}
        self.assertIsNone(ev.put_blocked(info, self.T, D(2026, 12, 24)))      # 21 days of clearance

    def test_buffer_catches_a_near_miss(self):
        info = {"earnings": "2026-12-30", "exdiv": []}
        self.assertIsNotNone(ev.put_blocked(info, self.T, D(2026, 12, 24), buffer_days=7))
        self.assertIsNone(ev.put_blocked(info, self.T, D(2026, 12, 24), buffer_days=3))

    def test_unknown_earnings_fails_closed(self):
        self.assertIn("no earnings date", ev.put_blocked({"earnings": None, "error": "SEC: URLError"}, self.T, D(2026, 12, 18)))
        self.assertIsNone(ev.put_blocked({"earnings": None}, self.T, D(2026, 12, 18), unknown="allow"))

    def test_call_across_exdiv_is_blocked(self):
        info = {"earnings": None, "exdiv": ["2026-12-15"]}
        self.assertIn("ex-dividend", ev.call_blocked(info, self.T, D(2026, 12, 18)))
        self.assertIsNone(ev.call_blocked(info, self.T, D(2026, 12, 11)))


class Fetching(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.calls = []

    def tearDown(self):
        shutil.rmtree(self.dir)

    def fake(self, url):
        self.calls.append(url)
        if url == ev.SEC_TICKERS:
            return {"0": {"ticker": "KO", "cik_str": 21344}}
        return {"filings": {"recent": {"form": ["8-K", "8-K"], "filingDate": ["2026-10-27", "2025-12-15"],
                                       "items": ["2.02", "2.02"]}}}

    def test_info_is_cached_per_day_and_errors_fail_closed(self):
        class Http:
            def call(self, m, url):
                return {"corporate_actions": {"cash_dividends": [{"ex_date": "2026-12-15"}]}}
        e = ev.Events("test agent", alpaca_http=Http(), fetch=self.fake, cache_path=os.path.join(self.dir, "e.json"))
        info = e.info("KO", D(2026, 12, 4))
        self.assertEqual(info["earnings"], "2026-12-14")                    # 2025-12-15 + 364
        self.assertEqual(info["exdiv"], ["2026-12-15"])
        n = len(self.calls)
        e.info("KO", D(2026, 12, 4))
        self.assertEqual(len(self.calls), n)                                 # cached

        def boom(url):
            raise OSError("down")
        e2 = ev.Events("test agent", fetch=boom, cache_path=os.path.join(self.dir, "e2.json"))
        info = e2.info("KO", D(2026, 12, 4))
        self.assertIsNone(info["earnings"])
        self.assertIn("no earnings date", ev.put_blocked(info, D(2026, 12, 4), D(2026, 12, 18)))


if __name__ == "__main__":
    unittest.main()
