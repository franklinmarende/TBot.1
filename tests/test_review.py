"""Tests for trader-autotrade/review.py. No network: Alpaca is never called."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "trader-autotrade"))
import review  # noqa: E402


def o(side, typ, qty, px, status="filled", **kw):
    d = {"side": side, "type": typ, "filled_qty": str(qty) if status == "filled" else "0",
         "filled_avg_price": str(px) if status == "filled" else None, "status": status, "symbol": "NVDA"}
    d.update(kw)
    return d


PRED = {"exit_plan": "or-mid/1R", "sim": -0.05, "p_target": 0.4, "past": 0.01, "past_n": 25}


class TradeRow(unittest.TestCase):
    def test_stop_hit(self):
        orders = [o("buy", "market", 10, 100.0),
                  o("sell", "stop", 10, 98.0, stop_price="98"),
                  o("sell", "limit", 0, 0, status="canceled", limit_price="102")]
        r = review.trade_row("2026-12-01", "NVDA", orders, PRED, "09:50:00")
        self.assertEqual(r["exit_type"], "stop")
        self.assertEqual(r["pnl_usd"], -20.0)
        self.assertEqual(r["risk_usd"], 20.0)
        self.assertEqual(r["R"], -1.0)
        self.assertEqual(r["target"], 102.0)
        self.assertEqual(r["pred_sim_R"], -0.05)

    def test_target_hit(self):
        orders = [o("buy", "market", 10, 100.0),
                  o("sell", "stop", 0, 0, status="canceled", stop_price="98"),
                  o("sell", "limit", 10, 103.0, limit_price="103")]
        r = review.trade_row("2026-12-01", "NVDA", orders, PRED, "09:50:00")
        self.assertEqual(r["exit_type"], "target")
        self.assertEqual(r["R"], 1.5)

    def test_flattened_at_close(self):
        orders = [o("buy", "market", 10, 100.0),
                  o("sell", "stop", 0, 0, status="canceled", stop_price="98"),
                  o("sell", "market", 10, 101.0)]
        r = review.trade_row("2026-12-01", "NVDA", orders, PRED, "09:50:00")
        self.assertEqual(r["exit_type"], "flat by close")
        self.assertEqual(r["R"], 0.5)

    def test_still_open_is_flagged(self):
        orders = [o("buy", "market", 10, 100.0), o("sell", "stop", 0, 0, status="expired", stop_price="98")]
        r = review.trade_row("2026-12-01", "NVDA", orders, PRED, "09:50:00")
        self.assertEqual(r["status"], "open")
        self.assertEqual(r["pnl_usd"], "")


class Buckets(unittest.TestCase):
    def test_reasons(self):
        self.assertEqual(review.bucket("time machine: simulated avg -0.21R below 0.05R"), "time machine: simulated R")
        self.assertEqual(review.bucket("DRY RUN, would place: buy 3 NVDA"), "dry run (would place)")
        self.assertEqual(review.bucket("risk BLOCK: daily loss"), "risk check")
        self.assertEqual(review.bucket("news: CEO sued (legal)"), "news")


class ParseLog(unittest.TestCase):
    def test_pass_line(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False, encoding="utf-8") as f:
            f.write("2026-12-01 09:50:01 ET  PASS NVDA gates: exit or-mid/1R: sim -0.05R (target 40%), past 0.01R over 25 trades\n")
            f.write("2026-12-01 09:50:09 ET  BUY  NVDA [PAPER] buy 10 NVDA  (Alpaca accepted, abc)\n")
            f.write("2026-11-30 10:01:20 ET  SKIP AMD: time machine: simulated avg -0.04R below 0.05R\n")
        try:
            lg = review.parse_log(f.name, "2026-12-01")
        finally:
            os.remove(f.name)
        self.assertEqual(lg["passes"]["NVDA"]["sim"], -0.05)
        self.assertEqual(lg["passes"]["NVDA"]["past_n"], 25)
        self.assertEqual([b[1] for b in lg["buys"]], ["NVDA"])
        self.assertEqual(lg["skips"], [])


if __name__ == "__main__":
    unittest.main()
