"""Second paper account support: keys from configurable environment variable names, the
refuse_accounts guard, and labelled alerts. No network: the account call is faked."""
import os
import unittest
from unittest import mock

from _load import load

at = load("trader-autotrade", "autotrade")


class Keys(unittest.TestCase):
    def test_default_names(self):
        with mock.patch.dict(os.environ, {"ALPACA_API_KEY": "k1", "ALPACA_SECRET_KEY": "s1"}):
            api = at.make_api({"paper": True})
        self.assertEqual((api.key, api.secret), ("k1", "s1"))
        self.assertEqual(api.base, at.PAPER_URL)

    def test_configured_names(self):
        env = {"ALPACA_API_KEY": "k1", "ALPACA_SECRET_KEY": "s1",
               "ALPACA_P9_API_KEY": "k2", "ALPACA_P9_SECRET_KEY": "s2"}
        with mock.patch.dict(os.environ, env):
            api = at.make_api({"paper": True, "alpaca_key_env": "ALPACA_P9_API_KEY",
                               "alpaca_secret_env": "ALPACA_P9_SECRET_KEY"})
        self.assertEqual((api.key, api.secret), ("k2", "s2"))

    def test_missing_keys_name_the_variables_not_the_values(self):
        with mock.patch.dict(os.environ, {"ALPACA_API_KEY": "k1", "ALPACA_SECRET_KEY": "s1"}, clear=True), \
                mock.patch.object(at, "env_value", lambda n: os.environ.get(n, "")):
            with self.assertRaises(at.AutoError) as e:
                at.make_api({"alpaca_key_env": "ALPACA_P9_API_KEY", "alpaca_secret_env": "ALPACA_P9_SECRET_KEY"})
        self.assertIn("ALPACA_P9_API_KEY", str(e.exception))
        self.assertNotIn("k1", str(e.exception))

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_falls_back_to_saved_user_variable(self):
        import winreg

        class Key:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(winreg, "OpenKey", lambda *a: Key()), \
                mock.patch.object(winreg, "QueryValueEx", lambda k, n: ("saved-" + n, 1)):
            self.assertEqual(at.env_value("ALPACA_P9_API_KEY"), "saved-ALPACA_P9_API_KEY")


class Refuse(unittest.TestCase):
    CFG = {"paper": True, "refuse_accounts": ["PA3ZEPONQ"]}

    def setUp(self):
        at._ACCOUNTS_OK.clear()
        self.env = mock.patch.dict(os.environ, {"ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        at._ACCOUNTS_OK.clear()

    def test_refuses_the_listed_account(self):
        with mock.patch.object(at.Alpaca, "account", lambda self: {"account_number": "PA3ZEPONQ"}):
            with self.assertRaises(at.AutoError) as e:
                at.make_api(self.CFG)
        self.assertIn("must not trade", str(e.exception))
        self.assertIn("ALPACA_", str(e.exception))      # makes the run loop exit, not retry forever

    def test_allows_another_account_and_checks_once(self):
        calls = []

        def account(self):
            calls.append(1)
            return {"account_number": "PA9OTHER"}
        with mock.patch.object(at.Alpaca, "account", account):
            at.make_api(self.CFG)
            at.make_api(self.CFG)
        self.assertEqual(len(calls), 1)

    def test_unknown_account_number_is_refused(self):
        with mock.patch.object(at.Alpaca, "account", lambda self: {}):
            with self.assertRaises(at.AutoError):
                at.make_api(self.CFG)

    def test_no_list_no_account_call(self):
        with mock.patch.object(at.Alpaca, "account", side_effect=AssertionError("called")):
            at.make_api({"paper": True})


class Label(unittest.TestCase):
    def label(self, cfg, title):
        with mock.patch.object(at, "read_json", lambda path, default=None: cfg):
            return at.labelled(title)

    def test_no_label_keeps_title(self):
        self.assertEqual(self.label({}, "Autopilot bought AMD [PAPER]"), "Autopilot bought AMD [PAPER]")

    def test_label_replaces_autopilot(self):
        self.assertEqual(self.label({"label": "Autopilot P-9"}, "Autopilot bought AMD [PAPER]"),
                         "Autopilot P-9 bought AMD [PAPER]")

    def test_label_prefixes_other_titles(self):
        self.assertEqual(self.label({"label": "P-9 bot"}, "Nightly review"), "P-9 bot: Nightly review")


if __name__ == "__main__":
    unittest.main()
