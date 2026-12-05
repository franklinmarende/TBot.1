"""Nightly prep (council loop 2): review.py runs, a failure alerts, the PC is held awake. No network."""
import os
import unittest
from unittest import mock

from _load import load

np_ = load("trader-autotrade", "nightly_prep")


class StayAwake(unittest.TestCase):
    def test_sleeps_until_the_end(self):
        slept = []
        np_.stay_awake(2.5, sleep=slept.append)
        self.assertEqual(slept, [60, 60, 30])


class Main(unittest.TestCase):
    def run_main(self, ok, msg):
        pushes = []
        cwd = os.getcwd()
        with mock.patch.object(np_, "run_review", lambda project, day: (ok, msg)), \
                mock.patch.object(np_, "stay_awake", lambda m: None), \
                mock.patch.object(np_.at, "log"), \
                mock.patch.object(np_.at, "phone_push", lambda *a, **k: pushes.append((a, k))), \
                mock.patch.object(np_.os, "chdir"):
            code = np_.main(["--project", cwd, "--date", "2026-12-04"])
        return code, pushes

    def test_success_is_quiet(self):
        code, pushes = self.run_main(True, "review.py exit 0")
        self.assertEqual((code, pushes), (0, []))

    def test_failure_alerts_high(self):
        code, pushes = self.run_main(False, "review.py failed: URLError")
        self.assertEqual(code, 1)
        self.assertEqual(pushes[0][0][0], "Nightly prep failed 2026-12-04")
        self.assertEqual(pushes[0][1]["priority"], "high")


if __name__ == "__main__":
    unittest.main()
