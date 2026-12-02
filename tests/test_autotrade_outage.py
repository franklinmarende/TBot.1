"""The autopilot's outage alert (P-4). No network and no real notifications: the clock
and the notifier are fakes."""
import datetime
import unittest

from _load import load

at = load("trader-autotrade", "autotrade")


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Watch(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.clock = Clock()
        self.w = at.OutageWatch(lambda title, body: self.sent.append((title, body)), 5, self.clock)

    def fail_for(self, minutes, in_hours=True, traded=()):
        for _ in range(minutes + 1):
            self.w.failed(in_hours, traded)
            self.clock.t += 60

    def test_alerts_once_after_five_minutes(self):
        self.fail_for(4)
        self.assertEqual(self.sent, [])
        self.fail_for(30)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("can't reach Alpaca", self.sent[0][0])

    def test_back_online_message_only_after_an_alert(self):
        self.fail_for(2)
        self.w.ok()
        self.assertEqual(self.sent, [])
        self.fail_for(6)
        self.w.ok()
        self.assertEqual([s[0] for s in self.sent], ["Autopilot can't reach Alpaca", "Autopilot back online"])

    def test_new_outage_after_recovery_alerts_again(self):
        self.fail_for(6)
        self.w.ok()
        self.fail_for(6)
        self.assertEqual(sum(1 for s in self.sent if "can't reach" in s[0]), 2)

    def test_silent_outside_market_hours(self):
        self.fail_for(60, in_hours=False)
        self.assertEqual(self.sent, [])

    def test_names_traded_symbols(self):
        self.fail_for(6, traded=("AMD", "PLTR"))
        self.assertIn("AMD, PLTR", self.sent[0][1])
        self.assertIn("16:00", self.sent[0][1])


class Helpers(unittest.TestCase):
    def test_connectivity_errors(self):
        self.assertTrue(at.is_connectivity_error(
            "cannot reach Alpaca (GET /v2/clock): [Errno 11001] getaddrinfo failed"))
        self.assertTrue(at.is_connectivity_error("Alpaca GET /v2/clock -> 503 unavailable"))
        self.assertFalse(at.is_connectivity_error("Alpaca DELETE /v2/positions/AMD -> 403 {}"))
        self.assertFalse(at.is_connectivity_error('"autotrade.enabled" is false'))

    def test_market_hours_guess(self):
        d = datetime.datetime
        self.assertTrue(at.market_hours_guess(d(2026, 12, 2, 9, 45)))     # Wednesday
        self.assertTrue(at.market_hours_guess(d(2026, 12, 2, 15, 59)))
        self.assertFalse(at.market_hours_guess(d(2026, 12, 2, 8, 0)))
        self.assertFalse(at.market_hours_guess(d(2026, 12, 2, 16, 30)))
        self.assertFalse(at.market_hours_guess(d(2026, 12, 5, 10, 0)))    # Saturday


class Notify(unittest.TestCase):
    def test_never_raises_and_logs(self):
        lines, saved = [], (at.log, at.subprocess.run, at.os.name)
        at.log = lines.append

        def boom(*a, **k):
            raise OSError("no powershell")
        at.subprocess.run = boom
        try:
            at.notify_user("T", "it's down")        # the quote must not break anything
        finally:
            at.log, at.subprocess.run, _ = saved
        self.assertTrue(lines[0].startswith("ALERT: T."))


if __name__ == "__main__":
    unittest.main()
