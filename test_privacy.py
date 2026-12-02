import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import winreg as reg

import catalog
import global_mode
import privacy_guard
import routing_rules
import site_profiles
import strict_gate

ROOT = r"Software\YaytsegateTest\Policies"


class CleanLinksTest(unittest.TestCase):
    def test_tracking_tags_go_and_the_rest_stays(self):
        self.assertEqual(privacy_guard.clean_link("https://youtu.be/abc?si=XYZ&t=42"), "https://youtu.be/abc?t=42")
        self.assertEqual(privacy_guard.clean_link("https://shop.ru/item?id=5&utm_source=tg&fbclid=1"),
                         "https://shop.ru/item?id=5")
        self.assertEqual(privacy_guard.clean_link("https://example.com/?q=1"), "https://example.com/?q=1")
        self.assertEqual(privacy_guard.clean_link("mailto:a@b.c?subject=utm_x"), "mailto:a@b.c?subject=utm_x")

    def test_trackers_match_subdomains_only_of_listed_hosts(self):
        self.assertTrue(privacy_guard.is_tracker("www.google-analytics.com"))
        self.assertTrue(privacy_guard.is_tracker("mc.yandex.ru"))
        self.assertFalse(privacy_guard.is_tracker("yandex.ru"))
        self.assertFalse(privacy_guard.is_tracker("notdoubleclick.net"))


class BrowserGuardTest(unittest.TestCase):
    """Uses a throwaway key, never the real policy keys."""

    def tearDown(self):
        def drop(path):
            try:
                with reg.OpenKey(reg.HKEY_CURRENT_USER, path) as key:
                    names = []
                    index = 0
                    while True:
                        try:
                            names.append(reg.EnumKey(key, index))
                        except OSError:
                            break
                        index += 1
                for name in names:
                    drop(path + "\\" + name)
                reg.DeleteKey(reg.HKEY_CURRENT_USER, path)
            except OSError:
                pass
        drop(r"Software\YaytsegateTest")

    def test_turn_on_and_off_keeps_foreign_settings(self):
        with reg.CreateKey(reg.HKEY_CURRENT_USER, ROOT + r"\Google\Chrome") as key:
            reg.SetValueEx(key, "HomepageLocation", 0, reg.REG_SZ, "https://example.com")
        with reg.CreateKey(reg.HKEY_CURRENT_USER, ROOT + r"\Mozilla\Firefox") as key:
            reg.SetValueEx(key, "Preferences", 0, reg.REG_MULTI_SZ,
                           [json.dumps({"browser.startup.page": {"Value": 1, "Status": "default"}})])
        self.assertFalse(any(privacy_guard.guard_status(ROOT).values()))
        privacy_guard.apply_guard(ROOT)
        self.assertTrue(all(privacy_guard.guard_status(ROOT).values()))
        privacy_guard.remove_guard(ROOT)
        self.assertFalse(any(privacy_guard.guard_status(ROOT).values()))
        self.assertEqual(privacy_guard._read(ROOT + r"\Google\Chrome", "HomepageLocation"), "https://example.com")
        self.assertEqual(set(privacy_guard.firefox_prefs(ROOT)), {"browser.startup.page"})
        self.assertIsNone(privacy_guard._read(ROOT + r"\Microsoft\Edge", "QuicAllowed"))


class LevelsTest(BrowserGuardTest):
    def test_strict_level_is_separate_from_the_guard(self):
        privacy_guard.apply_level("strict", ROOT)
        self.assertTrue(all(privacy_guard.level_status("strict", ROOT).values()))
        self.assertFalse(any(privacy_guard.guard_status(ROOT).values()))
        privacy_guard.apply_guard(ROOT)
        privacy_guard.remove_level("strict", ROOT)
        self.assertTrue(all(privacy_guard.guard_status(ROOT).values()))
        self.assertFalse(any(privacy_guard.level_status("strict", ROOT).values()))

    def test_windows_settings_come_back_as_they_were(self):
        items = ((r"Software\YaytsegateTest\Ads", "Enabled", reg.REG_DWORD, 0),
                 (r"Software\YaytsegateTest\Lang", "OptOut", reg.REG_DWORD, 1))
        with reg.CreateKey(reg.HKEY_CURRENT_USER, r"Software\YaytsegateTest\Ads") as key:
            reg.SetValueEx(key, "Enabled", 0, reg.REG_DWORD, 1)
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(privacy_guard, "STATE", Path(folder) / "privacy.json"):
            privacy_guard.set_windows(True, items)
            self.assertTrue(privacy_guard.windows_status(items))
            privacy_guard.set_windows(False, items)
            self.assertEqual(privacy_guard._read(r"Software\YaytsegateTest\Ads", "Enabled"), 1)
            self.assertIsNone(privacy_guard._read(r"Software\YaytsegateTest\Lang", "OptOut"))


class WeakServerTest(unittest.TestCase):
    def test_weak_and_fine_servers(self):
        self.assertTrue(catalog.risk(5, ""))             # VLESS without TLS
        self.assertTrue(catalog.risk(1, ""))             # VMess without TLS
        self.assertTrue(catalog.risk(3, "", "aes-256-cfb"))
        self.assertTrue(catalog.risk(5, "tls", insecure=True))
        self.assertFalse(catalog.risk(5, "reality"))
        self.assertFalse(catalog.risk(3, "", "chacha20-ietf-poly1305"))
        self.assertFalse(catalog.risk(2, ""))            # custom configs: unknown, not flagged

    def test_automatic_choice_skips_weak_servers(self):
        Row = lambda id, risk="": mock.Mock(id=id, approval=(id, "x"), risk=risk)
        rows = [Row("fast", "weak"), Row("slow")]
        chosen = global_mode.select_profile(rows, {("fast", "x"), ("slow", "x")}, None, None, {"fast": 10, "slow": 90})
        self.assertEqual(chosen.id, "slow")


class KeepServerTest(unittest.TestCase):
    def test_first_server_sticks_while_ticked(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(global_mode, "STICKY", Path(folder) / "sticky.json"):
            rule = routing_rules.make_rule("site", "Mail", "mail.example.com", keep_server=True)
            self.assertIsNone(global_mode.rule_profile(rule, {("a", "1"), ("b", "2")}))
            global_mode.remember(rule, "a")
            self.assertEqual(global_mode.rule_profile(rule, {("a", "1"), ("b", "2")}), "a")
            self.assertIsNone(global_mode.rule_profile(rule, {("b", "2")}))  # unticked: picks again
            global_mode.forget_rules(set())
            self.assertIsNone(global_mode.rule_profile(rule))


class OwnProfileTest(unittest.TestCase):
    def test_commands(self):
        rule = routing_rules.make_rule("site", "Mail", "mail.example.com", isolated=True)
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(site_profiles, "ROOT", Path(folder)):
            chrome = site_profiles.command(r"C:\Chrome\chrome.exe", "https://mail.example.com", rule)
            self.assertIn(f"--user-data-dir={Path(folder) / rule.id}", chrome)
            firefox = site_profiles.command(r"C:\Firefox\firefox.exe", "https://mail.example.com", rule)
            self.assertEqual(firefox[1:3], ["-profile", str(Path(folder) / rule.id)])
            text = (Path(folder) / rule.id / "user.js").read_text(encoding="utf-8")
            self.assertIn('user_pref("privacy.resistFingerprinting", true);', text)
            site_profiles.reset(rule)
            self.assertFalse((Path(folder) / rule.id).exists())

    def test_only_sites_get_an_own_profile(self):
        app = routing_rules.make_rule("app", "N", r"C:\Windows\notepad.exe", isolated=True, must_exist=False)
        self.assertFalse(app.isolated)


class TrackerGateTest(unittest.TestCase):
    def policy(self, rules=()):
        return strict_gate.Policy(client=lambda: None, rules=lambda: list(rules), bypass=lambda: set(),
                                  prepare=lambda profile: None, approvals=lambda: set(), port_alive=lambda port: True)

    def test_trackers_blocked_unless_a_rule_wants_them(self):
        with mock.patch.object(strict_gate, "trackers_blocked", lambda: True), \
                mock.patch.object(strict_gate, "upstream_hint", lambda: 1080):
            decision = self.policy().decide("www.google-analytics.com")
            self.assertEqual((decision.action, decision.tracker), ("block", True))
            ruled = routing_rules.make_rule("site", "GA", "google-analytics.com")
            self.assertFalse(self.policy([ruled]).decide("www.google-analytics.com").tracker)


if __name__ == "__main__":
    unittest.main()
