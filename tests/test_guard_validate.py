"""The fail-closed pre-trade guard (trader-risk/guard.py), its hook in the autopilot, and the
overfitting checks (trader-timemachine/validation.py, validate.py). Nothing touches the network."""
import json
import os
import random
import tempfile
import unittest

from _load import load

guard = load("trader-risk", "guard")
V = load("trader-timemachine", "validation")
validate = load("trader-timemachine", "validate")
at = load("trader-autotrade", "autotrade")

CFG = {"budget": 5000, "max_order_usd": 4000, "max_orders_per_day": 10, "blocked": ["GME"]}
ACCT = {"equity": "100000", "buying_power": "200000"}
ORDER = {"symbol": "TSLA", "side": "buy", "qty": "8", "type": "market", "order_class": "bracket",
         "stop_loss_stop_price": "358.32", "take_profit_limit_price": "370.04"}


def g(order=None, price=364.18, positions=(), account=ACCT, today=0, cfg=CFG):
    return guard.check(dict(ORDER, **(order or {})), price, None if positions is None else list(positions),
                       account, today, cfg)


class GuardTest(unittest.TestCase):
    def test_the_reel_order_passes(self):
        self.assertEqual(g(), (True, "PASS"))

    def test_fail_closed(self):
        for kw in ({"price": None}, {"price": float("nan")}, {"positions": None}, {"account": None},
                   {"account": {"equity": "0", "buying_power": "1"}}, {"account": {"equity": "9000"}},
                   {"positions": [{"symbol": "AMD", "qty": "1"}]}, {"today": None}):
            ok, why = g(**kw)
            self.assertFalse(ok, kw)
            self.assertTrue(why.startswith("guard:"), why)

    def test_shape_and_asset(self):
        self.assertFalse(g({"qty": "0"})[0])
        self.assertFalse(g({"qty": "1.5"})[0])
        self.assertTrue(g({"qty": "1.5"}, cfg=dict(CFG, fractional=True))[0])
        self.assertFalse(g({"side": "short"})[0])
        self.assertFalse(g({"symbol": "TSLA261218C00400000"})[0])
        self.assertFalse(g({"symbol": "BTC/USD"})[0])
        self.assertFalse(g({"symbol": "GME"})[0])

    def test_money_limits(self):
        self.assertFalse(g({"qty": "11"})[0])                                    # $4,006 > max_order_usd
        self.assertFalse(g(positions=[{"symbol": "AMD", "qty": "10", "market_value": "2500"}])[0])  # > budget
        self.assertFalse(g(account={"equity": "2000", "buying_power": "4000"})[0])                 # > 1x equity
        self.assertFalse(g(account={"equity": "100000", "buying_power": "1000"})[0])               # buying power
        self.assertFalse(g(today=10)[0])

    def test_an_exit_is_never_blocked_by_money_limits(self):
        pos = [{"symbol": "TSLA", "qty": "8", "market_value": "99999"}]
        ok, why = g({"side": "sell"}, price=None, positions=pos, account=None)
        self.assertTrue(ok, why)
        self.assertFalse(g({"side": "sell", "qty": "9"}, price=None, positions=pos, account=None)[0])  # would go short

    def test_autopilot_refuses_without_the_guard(self):
        class Api:
            def positions(self):
                raise at.AutoError("down")

            def account(self):
                return ACCT
        ok, why = at.guard_check(Api(), {"traded": []}, {"tool_input": ORDER, "price": 364.18}, CFG)
        self.assertFalse(ok)
        self.assertIn("could not be read", why)


class ValidationTest(unittest.TestCase):
    def test_psr_and_dsr(self):
        self.assertAlmostEqual(V.probabilistic_sharpe_ratio(0.1, 100, 0.1), 0.5)
        self.assertLess(V.deflated_sharpe_ratio(0.1, 50, 500, 0.05)["dsr"], V.probabilistic_sharpe_ratio(0.1, 500))

    def test_benjamini_hochberg(self):
        self.assertEqual(V.benjamini_hochberg([0.01, 0.04, 0.03, 0.2])["rejected"], [True, False, False, False])

    def test_pbo(self):
        rng = random.Random(3)
        noise = [[rng.gauss(0, 1) for _ in range(5)] for _ in range(80)]
        edge = [r[:4] + [r[4] + 1.0] for r in noise]
        self.assertLess(V.probability_of_backtest_overfitting(edge, 8)["pbo"], 0.05)

    def test_cli_on_a_ledger(self):
        rows = []
        for i in range(30):
            d = "2026-%02d-%02d" % (1 + i // 10, 1 + i % 10)
            rows.append({"date": d, "rule": "a", "entry": 100, "stop": 99, "R": 1.0 if i % 2 else -0.5})
            rows.append({"date": d, "rule": "b", "entry": 100, "stop": 99, "R": -0.2})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ledger.json")
            with open(path, "w") as fh:
                json.dump(rows, fh)
            rules = validate.load(path)
            self.assertEqual(sorted(rules), ["a", "b"])
            rep = validate.report(rules["a"], trials=2)
            self.assertAlmostEqual(rep["total_r"], 7.5)
            self.assertEqual(rep["cost_grid"][0]["total_r"], 7.5)
            self.assertAlmostEqual(rep["cost_grid"][1]["total_r"], 7.5 - 30 * 0.04)  # 2 bps x 2 sides / $1 risk
            wf = validate.walkforward(rules, "month", 1, 1)
            self.assertEqual([f["picked"] for f in wf["folds"]], ["a", "a"])
            self.assertEqual(wf["oos_n"], 20)


if __name__ == "__main__":
    unittest.main()
