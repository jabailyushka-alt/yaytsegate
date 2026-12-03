import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import winreg as reg

import browser_roles
import diagnostics
import filter_lists
import gate
import privacy_guard
import privacy_tools
import protection_status
import routing_rules
import strict_gate

ROOT = r"Software\YaytsegateTest\Policies"


def drop_test_keys():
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


class TrackerListTest(unittest.TestCase):
    def test_sorted_list_lookup_matches_parents_only(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "trackers.txt"
            raw = b"# header\n" + b"\n".join(f"t{index}.example".encode() for index in range(1200)) + \
                b"\nads.example.com\nmetrics.shop.ru\n"
            target.write_bytes(filter_lists.parse_trackers(raw))
            with mock.patch.object(filter_lists, "TRACKERS", target):
                filter_lists._forget()
                self.assertTrue(filter_lists.listed("ads.example.com"))
                self.assertTrue(filter_lists.listed("x.y.ads.example.com"))
                self.assertFalse(filter_lists.listed("example.com"))
                self.assertFalse(filter_lists.listed("badads.example.com"))
                self.assertTrue(filter_lists.listed("METRICS.shop.ru."))
                self.assertFalse(filter_lists.listed("мой.рф"))
            filter_lists._forget()

    def test_broken_list_is_refused(self):
        with self.assertRaises(ValueError):
            filter_lists.parse_trackers(b"only.one.example\n")


class ClearUrlsTest(unittest.TestCase):
    def test_provider_rules_and_redirections(self):
        rules = {"providers": {f"p{index}": {"urlPattern": f"^https?://p{index}\\.test"} for index in range(20)}}
        rules["providers"]["google"] = {
            "urlPattern": "^https?:\\/\\/(?:[a-z0-9-]+\\.)*?google(?:\\.[a-z]{2,}){1,}",
            "rules": ["ved", "ei"], "referralMarketing": ["referrer"], "rawRules": [],
            "exceptions": ["^https?:\\/\\/mail\\.google\\.com\\/mail\\/u\\/"],
            "redirections": ["^https?:\\/\\/(?:[a-z0-9-]+\\.)*?google(?:\\.[a-z]{2,}){1,}\\/url\\?.*?(?:url|q)=([^&]*)"]}
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "clearurls.json"
            target.write_bytes(filter_lists.parse_links(json.dumps(rules).encode()))
            with mock.patch.object(filter_lists, "LINKS", target):
                filter_lists._forget()
                self.assertEqual(privacy_guard.clean_link("https://www.google.com/search?q=cats&ved=1&ei=2"),
                                 "https://www.google.com/search?q=cats")
                self.assertEqual(privacy_guard.clean_link(
                    "https://www.google.com/url?q=https%3A%2F%2Fexample.com%2F%3Futm_source%3Dx&sa=D"),
                    "https://example.com/")
                self.assertEqual(privacy_guard.clean_link("https://mail.google.com/mail/u/0/?ved=1"),
                                 "https://mail.google.com/mail/u/0/?ved=1")
            filter_lists._forget()


class PrivateBrowserPolicyTest(unittest.TestCase):
    def tearDown(self):
        drop_test_keys()

    def test_options_go_only_to_the_private_browser_and_leave_cleanly(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(privacy_guard, "STATE", Path(folder) / "privacy.json"):
            privacy_guard.update(browser_guard=True)
            privacy_guard.apply_guard(ROOT)
            privacy_guard.set_roles(ROOT, private_browser="Brave")
            self.assertIsNone(privacy_guard._read(ROOT + r"\BraveSoftware\Brave", "IncognitoModeAvailability"))  # off by default
            self.assertIsNone(privacy_guard._read(ROOT + r"\BraveSoftware\Brave", "SavingBrowserHistoryDisabled"))
            privacy_guard.set_roles(ROOT, private_options={"always_private": True})
            applied = privacy_guard.private_applied(ROOT)
            self.assertTrue(applied["always_private"] and applied["no_account"])
            self.assertTrue(applied["fingerprint"])
            self.assertEqual(privacy_guard._read(ROOT + r"\BraveSoftware\Brave", "BraveP3AEnabled"), 0)
            self.assertIsNone(privacy_guard._read(ROOT + r"\Google\Chrome", "DefaultBraveFingerprintingV2Setting"))
            self.assertEqual(privacy_guard._read(ROOT + r"\BraveSoftware\Brave", "IncognitoModeAvailability"), 2)
            self.assertIsNone(privacy_guard._read(ROOT + r"\Google\Chrome", "IncognitoModeAvailability"))
            privacy_guard.set_roles(ROOT, private_browser="Firefox")
            self.assertIsNone(privacy_guard._read(ROOT + r"\BraveSoftware\Brave", "IncognitoModeAvailability"))
            prefs = privacy_guard.firefox_prefs(ROOT)
            self.assertNotIn("privacy.resistFingerprinting", prefs)   # Firefox refuses it through policy
            self.assertTrue(prefs["privacy.fingerprintingProtection"]["Value"])
            self.assertIsNone(privacy_guard._read(ROOT + r"\BraveSoftware\Brave", "BraveP3AEnabled"))
            self.assertTrue(prefs["browser.privatebrowsing.autostart"]["Value"])
            self.assertTrue(all(privacy_guard.guard_status(ROOT).values()))   # the guard survived the switch
            privacy_guard.set_roles(ROOT, private_browser="")
            self.assertNotIn("browser.privatebrowsing.autostart", privacy_guard.firefox_prefs(ROOT))
            self.assertTrue(all(privacy_guard.guard_status(ROOT).values()))


class BlockerTest(unittest.TestCase):
    def tearDown(self):
        drop_test_keys()

    def test_blocker_merges_and_leaves_others(self):
        path = ROOT + r"\Google\Chrome"
        with reg.CreateKey(reg.HKEY_CURRENT_USER, path) as key:
            reg.SetValueEx(key, "ExtensionSettings", 0, reg.REG_SZ, '{"other": {"installation_mode": "blocked"}}')
        self.assertTrue(privacy_guard.set_blocker("Google Chrome", True, ROOT))
        self.assertTrue(privacy_guard.blocker_status("Google Chrome", ROOT))
        privacy_guard.set_blocker("Google Chrome", False, ROOT)
        self.assertEqual(list(privacy_guard._extension_settings(path)), ["other"])
        self.assertFalse(privacy_guard.set_blocker("Firefox", True, ROOT))   # Tor Browser reads Firefox's policies

    def test_old_tracking_value_is_removed(self):
        path = ROOT + r"\Mozilla\Firefox"
        with reg.CreateKey(reg.HKEY_CURRENT_USER, path) as key:
            for name, data in privacy_guard.OLD_FIREFOX_VALUES.items():
                reg.SetValueEx(key, name, 0, reg.REG_SZ, data)
            reg.SetValueEx(key, "Mine", 0, reg.REG_SZ, "x")
        privacy_guard.forget_old(ROOT)
        self.assertIsNone(privacy_guard._read(path, "EnableTrackingProtection"))
        self.assertEqual(privacy_guard._read(path, "Mine"), "x")


class PrivateOnlySiteTest(unittest.TestCase):
    def test_ordinary_browser_is_refused_private_one_passes(self):
        rule = routing_rules.make_rule("site", "Forum", "forum.example", private_only=True)
        policy = strict_gate.Policy(client=lambda: None, rules=lambda: [rule], bypass=lambda: set(),
                                    prepare=lambda profile: None, approvals=lambda: set(),
                                    port_alive=lambda port: True)
        private = r"C:\Brave\brave.exe"
        with mock.patch.object(browser_roles, "private_exe", lambda: private), \
                mock.patch.object(strict_gate, "upstream_hint", lambda: 1080), \
                mock.patch.object(strict_gate, "notice") as noticed:
            refused = policy.decide("forum.example", r"C:\Firefox\firefox.exe")
            self.assertEqual(refused.action, "block")
            noticed.assert_called_once()
            self.assertNotEqual(policy.decide("forum.example", private).reason[:5], refused.reason[:5])
            self.assertIsNone(policy.not_private(rule, "forum.example", r"C:\Telegram\Telegram.exe"))

    def test_leak_risk_holds_rule_site_until_answered(self):
        import risk_check
        rule = routing_rules.make_rule("site", "Bank", "bank.example")
        policy = strict_gate.Policy(client=lambda: None, rules=lambda: [rule], bypass=lambda: set(),
                                    prepare=lambda profile: None, approvals=lambda: set(),
                                    port_alive=lambda port: True)
        risk_check.STATE["zone"] = {"hours": 3, "iana": "Europe/Berlin", "country": "Germany"}
        try:
            with mock.patch.object(strict_gate, "upstream_hint", lambda: 1080),                     mock.patch.object(strict_gate, "warn_enabled", lambda: True):
                held = policy.decide("bank.example", r"C:\Chrome\chrome.exe")
                self.assertEqual(held.action, "block")
                self.assertEqual(risk_check.take()[0]["name"], "Bank")
                self.assertNotEqual(policy.decide("bank.example", r"C:\Telegram\Telegram.exe").reason, held.reason)
                risk_check.accept(rule.id, risk_check.current())
                self.assertNotEqual(policy.decide("bank.example", r"C:\Chrome\chrome.exe").reason, held.reason)
        finally:
            risk_check.STATE["zone"] = None
            risk_check.ACKED.clear()

    def test_flag_only_for_sites(self):
        app = routing_rules.make_rule("app", "N", r"C:\Windows\notepad.exe", private_only=True, must_exist=False)
        self.assertFalse(app.private_only)


class DiagnosticsTest(unittest.TestCase):
    def test_personal_details_are_masked(self):
        text = diagnostics.mask("from 8.8.8.8 to 127.0.0.1:10808 mail a.b@c.ru vless://uuid@1.2.3.4:443?x=y "
                                "id 123e4567-e89b-12d3-a456-426614174000 password=hunter22 " + os.environ.get("USERPROFILE", ""))
        for secret in ("8.8.8.8", "a.b@c.ru", "vless://", "123e4567", "hunter22"):
            self.assertNotIn(secret, text)
        self.assertIn("127.0.0.1:10808", text)
        if os.environ.get("USERPROFILE"):
            self.assertNotIn(os.environ["USERPROFILE"], text)


class V2rayFolderTest(unittest.TestCase):
    def test_settings_in_local_app_data(self):
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "WinGet" / "v2rayN"
            program.mkdir(parents=True)
            (program / "v2rayN.exe").write_bytes(b"")
            local = Path(folder) / "Local"
            (local / "v2rayN" / "guiConfigs").mkdir(parents=True)
            (local / "v2rayN" / "guiConfigs" / "guiNDB.db").write_bytes(b"")
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}):
                self.assertTrue(gate.valid_v2ray(program))
                self.assertEqual(gate.configs(program), local / "v2rayN" / "guiConfigs")


class ToolsTest(unittest.TestCase):
    def test_scrub(self):
        text, found = privacy_tools.scrub("пиши ivan@mail.ru или +7 912 345-67-89, карта 4111 1111 1111 1111")
        self.assertNotIn("ivan@mail.ru", text)
        self.assertNotIn("4111", text)
        self.assertEqual(found, {"email": 1, "phone": 1, "card": 1})
        same, none = privacy_tools.scrub("заказ 1234 5678 9012 3456")   # not a valid card number
        self.assertEqual(none, {})

    def test_v2rayn_dns_is_set_and_backed_up(self):
        import v2rayn_dns
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            exe = root / "yg-fake-v2rayn-test.exe"   # a name no real process has: nothing gets stopped
            exe.write_bytes(b"")
            (root / "guiConfigs").mkdir()
            (root / "guiConfigs" / "guiNDB.db").write_bytes(b"")
            config = root / "guiConfigs" / "guiNConfig.json"
            config.write_text(json.dumps({"SimpleDNSItem": {"DirectDNS": "119.29.29.29", "RemoteDNS": "x"},
                                          "Other": 1}), encoding="utf-8")
            pending = root / "pending.json"
            self.assertEqual(v2rayn_dns.set_direct(exe, "1.1.1.1", pending), "done")
            data = json.loads(config.read_text(encoding="utf-8"))
            self.assertEqual(data["SimpleDNSItem"], {"DirectDNS": "1.1.1.1", "RemoteDNS": "x"})
            self.assertEqual(data["Other"], 1)
            self.assertTrue((root / "guiConfigs" / "guiNConfig.json.yg-backup").exists())
            with self.assertRaises(ValueError):
                v2rayn_dns.set_direct(exe, "6.6.6.6", pending)
            with mock.patch.object(v2rayn_dns, "running", lambda _exe: True):   # VPN on: nothing is stopped
                self.assertEqual(v2rayn_dns.set_direct(exe, "9.9.9.9", pending), "waiting")
                self.assertIsNone(v2rayn_dns.apply_pending(pending))
            self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["SimpleDNSItem"]["DirectDNS"], "1.1.1.1")
            self.assertEqual(v2rayn_dns.apply_pending(pending), "9.9.9.9")
            self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["SimpleDNSItem"]["DirectDNS"], "9.9.9.9")

    def test_zone_mapping(self):
        import clock
        self.assertEqual(clock.windows_zone("Europe/Berlin"), "W. Europe Standard Time")
        self.assertIsNone(clock.windows_zone(""))

    def test_ip_kind(self):
        self.assertEqual(protection_status.ip_kind("203.0.113.5"), "fixed")
        self.assertEqual(protection_status.ip_kind("[2001:db8::1]"), "fixed")


if __name__ == "__main__":
    unittest.main()


class OwnClockTest(unittest.TestCase):
    def test_own_clock_added_and_removed(self):
        import winreg as reg
        import clock
        import privacy_guard
        root = r"Software\YaytsegateTest\Clocks"
        privacy_guard.update(zone_clock="")
        slot = clock.show_own("Russian Standard Time", root)
        with reg.OpenKey(reg.HKEY_CURRENT_USER, root + "\\" + slot) as key:
            self.assertEqual(reg.QueryValueEx(key, "TzRegKeyName")[0], "Russian Standard Time")
            self.assertEqual(reg.QueryValueEx(key, "Enable")[0], 1)
        clock.hide_own(root)
        with self.assertRaises(OSError):
            reg.OpenKey(reg.HKEY_CURRENT_USER, root + "\\" + slot)
        reg.DeleteKey(reg.HKEY_CURRENT_USER, root)


class ZoneBrowserTest(unittest.TestCase):
    def test_only_chromium_and_fresh_zone(self):
        import os
        import zone_browser
        self.assertTrue(zone_browser.supported(r"C:\Brave\brave.exe"))
        self.assertFalse(zone_browser.supported(r"D:\Tor Browser\Browser\firefox.exe"))
        self.assertFalse(zone_browser.supported(r"C:\LibreWolf\librewolf.exe"))
        zone_browser.ZONE_FILE.parent.mkdir(parents=True, exist_ok=True)
        zone_browser.remember_zone("Europe/Berlin")
        self.assertEqual(zone_browser.wanted(), "Europe/Berlin")
        old = zone_browser.ZONE_FILE.stat().st_mtime - 3600
        os.utime(zone_browser.ZONE_FILE, (old, old))
        self.assertIsNone(zone_browser.wanted())
        zone_browser.remember_zone("")
        self.assertIsNone(zone_browser.wanted())
