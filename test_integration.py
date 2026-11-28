"""Check first-run, rollback and cookie policy isolation without changing Windows."""
from pathlib import Path
import json
import ssl
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import winreg

import automatic
import browser_setup as b
import desktop
import integration as setup


class TestPolicies(unittest.TestCase):
    def test_single_outbound_uses_compatible_vless_shape(self):
        profile = Mock(node=("example.invalid", 443, "raw"))
        config = automatic.configuration(profile, {"PublicKey": "test-key", "Password": "test-id"}, 12345)
        protocol = config["inbounds"][0]
        self.assertEqual((protocol["listen"], protocol["protocol"]), ("127.0.0.1", "http"))
        self.assertEqual(len(config["outbounds"]), 1)
        route = config["outbounds"][0]
        self.assertEqual(route["protocol"], "vless")
        self.assertEqual(route["streamSettings"]["network"], "tcp")
        self.assertEqual(len(route["settings"]["vnext"]), 1)

    def test_https_probe_uses_alternate_destination(self):
        core = Mock()
        core.process.poll.return_value = None
        core.listening.return_value = True
        failed, good = Mock(), Mock()
        failed.connect.side_effect = ssl.SSLCertVerificationError()
        with patch.object(automatic, "HealthConnection", side_effect=[failed, good]) as factory:
            result = automatic.measure(core)
        self.assertIsNotNone(result.delay)
        self.assertEqual(factory.call_count, 2)
        failed.close.assert_called_once()
        good.close.assert_called_once()
        good.request.assert_not_called()

    def test_failed_route_report_omits_private_profile_identifiers(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            worker = folder / "background.json"
            worker.write_text(json.dumps({"time": time.time(), "active": None, "selected": 1, "loaded": 1,
                                          "delay": {}, "issues": {"PRIVATE-PROFILE-ID": "core"}}))
            with (patch.object(setup, "state", return_value={"ready": True, "cookies": False}),
                  patch.object(setup, "protected_paths", return_value=[Path("msedge.exe")]),
                  patch.object(setup.wfp, "status", return_value=True),
                  patch.object(automatic, "STATUS", worker),
                  patch.object(automatic, "PURGING", folder / "paused"),
                  patch.object(automatic, "HealthConnection") as network):
                report = setup.connection_report()
            self.assertIn("Xray не запустился", report)
            self.assertNotIn("PRIVATE-PROFILE-ID", report)
            network.assert_not_called()

    def test_ordinary_desktop_detects_only_unprotected_main_process(self):
        helper = Mock(pid=10)
        helper.cmdline.return_value = ["Claude.exe", "--type=renderer"]
        native = Mock(pid=20)
        native.cmdline.return_value = ["Claude.exe"]
        native.create_time.return_value = 100
        protected = Mock(pid=30)
        protected.cmdline.return_value = ["Claude.exe", desktop.PROXY_ARG]
        with patch.object(desktop, "processes", return_value=[helper, native]):
            self.assertEqual(desktop.ordinary_launch(), (100, 20))
        with patch.object(desktop, "processes", return_value=[helper, native, protected]):
            self.assertIsNone(desktop.ordinary_launch())

    def test_cookie_append_and_restore_preserves_other_sites(self):
        browser = next(item for item in b.KNOWN if item.name == "Edge")
        key = b.SOFTWARE + browser.policy + r"\CookiesBlockedForUrls"
        other = ["https://example.com", winreg.REG_SZ]
        settings = {(key, "1"): other}

        def read(path, name):
            return settings.get((path, name))

        def write(path, name, value):
            if value is None:
                settings.pop((path, name), None)
            else:
                settings[path, name] = value

        def values(hive, path):
            return {name: item for (current, name), item in settings.items() if current == path} if (
                hive == winreg.HKEY_CURRENT_USER) else {}

        with patch.object(b, "read", read), patch.object(b, "write", write), patch.object(b, "values", values):
            changes = b.cookie_changes(browser)
            self.assertEqual([change["name"] for change in changes], ["2"])
            b.apply(changes)
            self.assertEqual(settings[key, "2"][0], "[*.]claude.ai")
            self.assertEqual(b.restore(changes), [])
            self.assertEqual(settings, {(key, "1"): other})

    def test_do_not_revert_external_changes(self):
        rules = [{"path": "key", "name": "1", "before": None, "after": ["site", winreg.REG_SZ]}]
        with patch.object(b, "read", return_value=["changed", winreg.REG_SZ]), patch.object(b, "write") as write:
            self.assertEqual(b.restore(rules), rules)
            write.assert_not_called()

    def test_install_journals_changes_then_rolls_back(self):
        with tempfile.TemporaryDirectory() as folder:
            env = Path(folder)
            exe = env / "ClaudeGate.exe"
            edits = [{"path": "key", "name": "ProxySettings", "before": None, "after": ["value", winreg.REG_SZ]}]
            with (
                patch.object(setup, "STATE", env / "installation.json"),
                patch.object(automatic, "PREFS", env / "preferences.json"),
                patch.object(setup, "inspect_task", return_value=None),
                patch.object(setup, "rules_for_browsers", return_value=([], [], edits)),
                patch.object(setup.browsers, "apply") as apply,
                patch.object(setup, "install_task") as task,
                patch.object(setup, "verify_worker"),
                patch.object(setup.catalog, "profiles", return_value=[]),
                patch.object(automatic, "preferences", return_value=(set(), None)),
                patch("desktop.package_sid", return_value="test-sid"),
                patch.object(setup.wfp, "status", side_effect=[False, True]),
                patch.object(setup, "change_firewall") as firewall,
                patch.object(setup, "replace_task") as replace,
                patch.object(setup.browsers, "restore", return_value=[]) as restore,
            ):
                record = setup.initialize(env, exe)
                self.assertTrue(record["ready"])
                apply.assert_called_once_with(edits)
                task.assert_called_once_with(exe)
                firewall.assert_called_once_with(True)
                setup.rollback()
                self.assertIsNone(setup.state())
                restore.assert_called_once_with(edits)
                replace.assert_called_once_with(None, str(exe))
                self.assertEqual([call.args for call in firewall.call_args_list], [(True,), (False,)])


if __name__ == "__main__":
    unittest.main()
