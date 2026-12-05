"""Watchdog (council loop 1): a stale bot alerts once, recovery alerts once. No network."""
import datetime
import os
import shutil
import tempfile
import unittest

from _load import load

wd = load("trader-autotrade", "watchdog")

NOW = datetime.datetime(2026, 12, 4, 11, 0)


class Check(unittest.TestCase):
    def test_alive_bots_are_quiet(self):
        alerts, st = wd.check(NOW, [("Stock autopilot", NOW - datetime.timedelta(minutes=3))], {})
        self.assertEqual(alerts, [])
        self.assertEqual(st["down"], {})

    def test_stale_bot_alerts_once_then_recovers(self):
        old = NOW - datetime.timedelta(minutes=40)
        alerts, st = wd.check(NOW, [("Options wheel", old)], {})
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0][0], "Options wheel is NOT RUNNING")
        self.assertIn("40 min ago", alerts[0][1])
        self.assertEqual(alerts[0][2], "high")
        later = NOW + datetime.timedelta(minutes=10)
        alerts, st = wd.check(later, [("Options wheel", old)], st)
        self.assertEqual(alerts, [])                                      # not again
        alerts, st = wd.check(later, [("Options wheel", later)], st)
        self.assertEqual([a[0] for a in alerts], ["Options wheel is back"])

    def test_never_started_today(self):
        yesterday = NOW - datetime.timedelta(days=1)
        alerts, _ = wd.check(NOW, [("Stock autopilot", yesterday), ("Options wheel", None)], {})
        self.assertEqual(len(alerts), 2)
        self.assertTrue(all("never today" in a[1] for a in alerts))

    def test_new_day_resets(self):
        _, st = wd.check(NOW, [("Options wheel", None)], {})
        alerts, _ = wd.check(NOW + datetime.timedelta(days=1), [("Options wheel", None)], st)
        self.assertEqual(len(alerts), 1)


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_last_log_time_reads_the_last_stamp(self):
        p = os.path.join(self.dir, "a.log")
        with open(p, "w", encoding="utf-8") as f:
            f.write("2026-12-04 10:00:01 ET  cycle: x\n  traceback line\n2026-12-04 10:05:09 ET  cycle: y\n\n")
        self.assertEqual(wd.last_log_time(p), datetime.datetime(2026, 12, 4, 10, 5, 9))
        self.assertIsNone(wd.last_log_time(os.path.join(self.dir, "missing.log")))

    def test_watch_list_respects_switches(self):
        cwd = os.getcwd()
        os.chdir(self.dir)
        try:
            os.makedirs("trader")
            os.makedirs("options")
            names = lambda **k: [n for n, _ in wd.bots_to_watch({}, k.get("auto", {"enabled": True}),
                                                                 k.get("opt", {"mode": "paper"}))]
            self.assertEqual(names(), ["Stock autopilot", "Options wheel"])
            self.assertEqual(names(auto={"enabled": False}), ["Options wheel"])
            self.assertEqual(names(opt={"mode": "paper", "wheel": {"enabled": False}}), ["Stock autopilot"])
            open("options/STOP", "w").close()
            self.assertEqual(names(), ["Stock autopilot"])
            open("trader/STOP", "w").close()
            self.assertEqual(names(), [])
        finally:
            os.chdir(cwd)


    def test_v1_wheel_watched_only_once_its_keys_exist(self):
        cwd = os.getcwd()
        os.chdir(self.dir)
        old = os.environ.get("TEST_V1_KEY")
        try:
            v1 = {"mode": "paper", "alpaca_key_env": "TEST_V1_KEY"}
            names = lambda: [n for n, _ in wd.bots_to_watch({}, {"enabled": False}, {}, v1)]
            os.environ["TEST_V1_KEY"] = ""
            self.assertEqual(names(), [])                       # no keys yet: the bot can't run
            os.environ["TEST_V1_KEY"] = "x"
            self.assertEqual(names(), ["Wheel V1"])
            os.makedirs("options_v1")
            open("options_v1/STOP", "w").close()
            self.assertEqual(names(), [])
        finally:
            if old is None:
                os.environ.pop("TEST_V1_KEY", None)
            else:
                os.environ["TEST_V1_KEY"] = old
            os.chdir(cwd)

if __name__ == "__main__":
    unittest.main()
