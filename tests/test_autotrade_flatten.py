"""The autopilot's close-out (flatten). Alpaca is a fake in memory: nothing is sent anywhere.

Regression for 2026-12-01 15:55 ET: the bracket legs were cancelled, but Alpaca still held
the shares for those orders a second later, DELETE /v2/positions/AMD answered 403
"insufficient qty available", and that error stopped the close-out before PLTR.
"""
import datetime
import unittest

from _load import load

at = load("trader-autotrade", "autotrade")


class FakeAlpaca:
    """Positions with bracket legs. A cancel takes `cancel_lag` position reads to free
    the shares; a close takes `close_lag` reads to fill. `stuck` symbols never close."""

    def __init__(self, positions, cancel_lag=0, close_lag=0, refuse_close=(), stuck=(), stop_hits=()):
        self.pos = {s: {"symbol": s, "qty": str(q), "qty_available": "0"} for s, q in positions.items()}
        self.orders = {s: [{"id": s + "-stop"}, {"id": s + "-target"}] for s in positions}
        self.cancel_lag, self.close_lag = cancel_lag, close_lag
        self.refuse_close, self.stuck, self.stop_hits = set(refuse_close), set(stuck), set(stop_hits)
        self.pending_cancel, self.pending_close = {}, {}
        self.closes = []

    def _tick(self):
        for s in list(self.pending_cancel):
            self.pending_cancel[s] -= 1
            if self.pending_cancel[s] <= 0:
                del self.pending_cancel[s]
                self.orders[s] = []
                if s in self.pos:
                    self.pos[s]["qty_available"] = self.pos[s]["qty"]
                if s in self.stop_hits:          # the stop filled before the cancel landed
                    self.pos.pop(s, None)
        for s in list(self.pending_close):
            self.pending_close[s] -= 1
            if self.pending_close[s] <= 0:
                del self.pending_close[s]
                if s not in self.stuck:
                    self.pos.pop(s, None)

    def positions(self):
        self._tick()
        return [dict(p) for p in self.pos.values()]

    def open_orders(self, sym):
        return list(self.orders.get(sym, []))

    def cancel(self, oid):
        sym = oid.split("-")[0]
        self.pending_cancel[sym] = self.cancel_lag
        if self.cancel_lag == 0:
            self._tick()
        return {}

    def close_position(self, sym):
        p = self.pos.get(sym)
        if sym in self.refuse_close or p is None or float(p["qty_available"]) < float(p["qty"]):
            raise at.AutoError('Alpaca DELETE /v2/positions/%s -> 403 {"message":"insufficient qty available"}' % sym)
        self.closes.append(sym)
        self.pending_close[sym] = self.close_lag
        if self.close_lag == 0:
            self._tick()
        return {"id": "close-" + sym}


class Base(unittest.TestCase):
    def setUp(self):
        self.lines = []
        self.alerts = []
        self._log, self._sleep, self._notify = at.log, at.time.sleep, at.notify_user
        at.log = self.lines.append
        at.time.sleep = lambda s: None
        at.notify_user = lambda title, body, priority="high": self.alerts.append((title, priority))

    def tearDown(self):
        at.log, at.time.sleep, at.notify_user = self._log, self._sleep, self._notify

    def text(self):
        return "\n".join(self.lines)


class Flatten(Base):
    def test_waits_for_slow_cancels_then_closes_both(self):
        api = FakeAlpaca({"AMD": 2, "PLTR": 5}, cancel_lag=3, close_lag=2)
        left = at.flatten(api, {"traded": ["AMD", "PLTR"]}, "flat by 15:55")
        self.assertEqual(left, [])
        self.assertEqual(api.closes, ["AMD", "PLTR"])
        self.assertEqual(api.pos, {})
        self.assertIn("FLAT AMD 2 shares", self.text())
        self.assertIn("FLAT PLTR 5 shares", self.text())

    def test_one_failure_does_not_stop_the_rest(self):
        api = FakeAlpaca({"AMD": 2, "PLTR": 5}, refuse_close={"AMD"})
        left = at.flatten(api, {"traded": ["AMD", "PLTR"]}, "flat by 15:55")
        self.assertEqual(left, ["AMD"])
        self.assertNotIn("PLTR", api.pos)
        self.assertIn("NOT FLAT: AMD", self.text())
        self.assertEqual(self.alerts, [("Autopilot could not close AMD", "urgent")])

    def test_position_still_there_after_close_is_reported(self):
        api = FakeAlpaca({"AMD": 2}, stuck={"AMD"})
        left = at.flatten(api, {"traded": ["AMD"]}, "flat by 15:55")
        self.assertEqual(left, ["AMD"])
        self.assertIn("still open", self.text())

    def test_closed_by_its_stop_needs_no_close_order(self):
        api = FakeAlpaca({"AMD": 2}, cancel_lag=1, stop_hits={"AMD"})
        left = at.flatten(api, {"traded": ["AMD"]}, "flat by 15:55")
        self.assertEqual(left, [])
        self.assertEqual(api.closes, [])
        self.assertIn("already closed", self.text())

    def test_only_touches_what_the_bot_traded(self):
        api = FakeAlpaca({"AMD": 2, "AAPL": 1})
        left = at.flatten(api, {"traded": ["AMD"]}, "flat by 15:55")
        self.assertEqual(left, [])
        self.assertIn("AAPL", api.pos)
        self.assertEqual(api.orders["AAPL"], [{"id": "AAPL-stop"}, {"id": "AAPL-target"}])


class CycleAfterFlatBy(Base):
    """Past flat_by, the cycle must not report "done" (which ends the loop) while
    anything is still open."""

    def run_cycle(self, api):
        saved = {k: getattr(at, k) for k in ("load_config", "make_api", "ny_now", "today_state",
                                              "write_json", "sync_portfolio", "session_times")}
        at.load_config = lambda: ({"paper": True}, dict(at.DEFAULTS, enabled=True))
        at.make_api = lambda cfg: api
        at.ny_now = lambda: datetime.datetime(2026, 12, 1, 15, 56)
        at.today_state = lambda today: {"date": today, "traded": ["AMD"], "skipped": {}, "daily_scan": False}
        at.write_json = lambda *a, **k: None
        at.sync_portfolio = lambda *a, **k: None
        at.session_times = lambda cfg, clock: (15 * 60 + 55, 10 * 60 + 30)
        api.clock = lambda: {"is_open": True, "next_open": "", "next_close": "2026-12-01T16:00:00-05:00"}
        try:
            return at.cycle()
        finally:
            for k, v in saved.items():
                setattr(at, k, v)

    def test_not_done_while_open(self):
        status, msg = self.run_cycle(FakeAlpaca({"AMD": 2}, refuse_close={"AMD"}))
        self.assertEqual(status, "wait")
        self.assertIn("still open: AMD", msg)

    def test_done_once_flat(self):
        status, _ = self.run_cycle(FakeAlpaca({"AMD": 2}, cancel_lag=2))
        self.assertEqual(status, "done")


if __name__ == "__main__":
    unittest.main()
