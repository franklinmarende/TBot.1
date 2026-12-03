"""The autopilot's news gate (P-3): a retry when the news can't be read, exit 1 meaning
"nothing new", and headlines that don't name the company not blocking a trade.
No network: step() and time.sleep are fakes."""
import json
import unittest
from unittest import mock

from _load import load

at = load("trader-autotrade", "autotrade")
news = load("trader-news", "news")

AUTO = {"news_hours": 18, "skip_news_tags": ["halt", "risk", "legal", "capital"],
        "skip_if_moved_pct": 15.0}


def out(items=(), notes=(), moves=()):
    return json.dumps({"items": list(items), "notes": list(notes), "moves": list(moves)})


def headline(title, sym="NVDA", tags=("capital",)):
    return {"kind": "headline", "ticker": sym, "title": title, "tags": list(tags)}


class FakeStep:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, script, *args, **kw):
        self.calls.append((script,) + args)
        return self.results.pop(0)


class NewsCheck(unittest.TestCase):
    def run_check(self, *results):
        fake = FakeStep(*results)
        with mock.patch.object(at, "step", fake), mock.patch.object(at.time, "sleep"), \
                mock.patch.object(at, "log"):
            got = at.news_check("NVDA", AUTO)
        return got, fake.calls

    def test_ok_first_time(self):
        (got, why), calls = self.run_check((0, out()))
        self.assertEqual(got["items"], [])
        self.assertEqual(why, "")
        self.assertEqual(len(calls), 1)
        self.assertIn("--all", calls[0])
        self.assertIn("--dry-run", calls[0])

    def test_exit_1_means_nothing_new_not_a_failure(self):
        (got, why), calls = self.run_check((1, out()))
        self.assertIsNotNone(got)
        self.assertEqual(len(calls), 1)

    def test_crash_then_ok_retries_once(self):
        (got, why), calls = self.run_check((1, ""), (0, out()))
        self.assertIsNotNone(got)
        self.assertEqual(len(calls), 2)

    def test_headlines_unreadable_twice_fails(self):
        note = "headlines for NVDA: could not read https://x: TimeoutError"
        (got, why), calls = self.run_check((0, out(notes=[note])), (0, out(notes=[note])))
        self.assertIsNone(got)
        self.assertIn("TimeoutError", why)
        self.assertEqual(len(calls), 2)

    def test_sec_note_alone_is_not_a_failure(self):
        (got, why), calls = self.run_check((0, out(notes=["SEC 8-K for NVDA: HTTP 503"])))
        self.assertIsNotNone(got)
        self.assertEqual(len(calls), 1)

    def test_vet_says_why_the_check_failed(self):
        with mock.patch.object(at, "news_check", return_value=(None, "news.py exit 124")):
            ok, reason = at.vet("NVDA", AUTO, {})
        self.assertFalse(ok)
        self.assertEqual(reason, "news check failed (news.py exit 124)")


class NamesCompany(unittest.TestCase):
    def test_dec_3_false_positives_no_longer_block(self):
        goog = headline("3 Energy Stocks With Big Dividends to Buy Before Year-End", "GOOGL")
        coin = headline("Kalshi halts sports trading for under-21s", "COIN", ("halt",))
        self.assertEqual(at.headline_tags(goog, "GOOGL"), set())
        self.assertEqual(at.headline_tags(coin, "COIN"), set())

    def test_dec_1_meta_dividend_story_no_longer_blocks_meta(self):
        it = headline("Own Nvidia by Dec. 2 to Qualify for Its Dec. 23 Dividend", "META")
        self.assertEqual(at.headline_tags(it, "META"), set())

    def test_a_headline_that_names_the_company_still_blocks(self):
        cases = [("NVDA", "Nvidia's China sales probe widens", "legal"),
                 ("COIN", "Coinbase halts withdrawals after outage", "halt"),
                 ("GOOGL", "Alphabet announces $70 billion buyback", "capital"),
                 ("AMD", "AMD announces a chip recall", "risk"),
                 ("INTC", "INTEL hit with antitrust lawsuit", "legal")]
        for sym, title, tag in cases:
            with self.subTest(sym=sym):
                self.assertIn(tag, at.headline_tags(headline(title, sym, ()), sym))

    def test_ticker_must_be_in_capitals(self):
        self.assertTrue(at.names_company("COIN", "COIN slides 5% after halt"))
        self.assertFalse(at.names_company("COIN", "Collectors coin market halts sales"))

    def test_unknown_symbol_keeps_the_old_strict_rule(self):
        it = headline("Regulators halt trading in rival exchange", "XYZ", ("halt",))
        self.assertIsNone(at.names_company("XYZ", it["title"]))
        self.assertEqual(at.headline_tags(it, "XYZ"), {"halt"})

    def test_extra_names_from_config(self):
        it = headline("Xyzzy Corp faces SEC probe", "XYZ", ())
        self.assertEqual(at.headline_tags(it, "XYZ", {"XYZ": ["Xyzzy"]}), {"legal"})
        other = headline("Rival faces SEC probe", "XYZ", ())
        self.assertEqual(at.headline_tags(other, "XYZ", {"XYZ": ["Xyzzy"]}), set())

    def test_sec_filings_keep_their_tags(self):
        it = {"kind": "filing", "ticker": "NVDA", "title": "8-K", "tags": ["capital"]}
        self.assertEqual(at.headline_tags(it, "NVDA"), {"capital"})

    def test_vet_skips_only_on_a_named_headline(self):
        named = headline("Nvidia faces new antitrust probe", "NVDA", ())
        other = headline("Kalshi halts sports trading", "NVDA", ())
        with mock.patch.object(at, "news_check", return_value=({"items": [named]}, "")):
            ok, reason = at.vet("NVDA", AUTO, {})
        self.assertFalse(ok)
        self.assertIn("legal", reason)
        entry_fail = mock.patch.object(at, "step", return_value=(1, "not json"))
        with mock.patch.object(at, "news_check", return_value=({"items": [other]}, "")), entry_fail:
            ok, reason = at.vet("NVDA", AUTO, {})
        self.assertEqual(reason, "entry check failed")   # got past the news gate


class FetcherTimeout(unittest.TestCase):
    def test_read_timeout_becomes_a_news_error(self):
        f = news.Fetcher(None)
        with mock.patch.object(news.urllib.request, "urlopen", side_effect=TimeoutError("timed out")):
            with self.assertRaises(news.NewsError) as cm:
                f.get("https://example.invalid/x", "x.xml")
        self.assertIn("TimeoutError", str(cm.exception))

    def test_main_reports_the_timeout_in_notes(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with mock.patch.object(news.urllib.request, "urlopen", side_effect=TimeoutError("timed out")), \
                mock.patch.object(news.time, "sleep"), redirect_stdout(buf):
            code = news.main(["--tickers", "NVDA", "--no-sec", "--json", "--dry-run", "--all",
                              "--state", "nonexistent-dir-for-test/news.json"])
        data = json.loads(buf.getvalue())
        self.assertEqual(code, 1)
        self.assertTrue(any(n.startswith("headlines for NVDA") for n in data["notes"]))


if __name__ == "__main__":
    unittest.main()
