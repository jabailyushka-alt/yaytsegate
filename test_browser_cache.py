import hashlib
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import browser_cache
import browser_setup
import global_mode
from gate import Closed
from privacy_cleanup import Profile


class CacheTests(unittest.TestCase):
    def test_gecko_preserves_configured_partitions_invalid_entries_and_profile_data(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            gecko = Profile("Firefox", root / "firefox.exe", root)
            entries = root / "cache2" / "entries"
            entries.mkdir(parents=True)

            def entry(key, version=3):
                key = key.encode()
                file = entries / hashlib.sha1(key).hexdigest().upper()
                content = b"a" * (256 * 1024 + 1)
                header = struct.pack(">8I", version, 0, 0, 0, 0, 0, len(key), 0)
                file.write_bytes(content + b"\x00" * 8 + header + key + b"\x00" + struct.pack(">I", len(content)))
                return file

            files = [entry(":https://keep.test/test"), entry(":https://assets.keep.test/test"),
                     entry("O^partitionKey=%28https%2Ckeep.test%29,:https://cdn.example/test"),
                     entry(":https://example.com/future", version=99)]
            unrelated = entry(":https://keep.test.example/test")
            cookies = root / "cookies.sqlite"
            cookies.write_bytes(b"cookies")
            with patch.object(browser_cache, "gecko_entries", return_value=[entries]):
                self.assertEqual(browser_cache.clean_gecko(gecko, ("keep.test",)), (1, 1))
            self.assertTrue(all(path.is_file() for path in files))
            self.assertFalse(unrelated.exists())
            self.assertEqual(cookies.read_bytes(), b"cookies")

    def test_running_browser_prevents_any_cleanup(self):
        browser = browser_setup.Browser("Brave", "brave.exe")
        with patch.object(browser_cache.privacy, "profiles_for", return_value=[object()]), patch.object(
                browser_cache.privacy, "browser_processes", return_value=[object()]), patch.object(
                browser_cache, "clean_chromium") as chromium:
            with self.assertRaises(ValueError):
                browser_cache.clean(browser, Path("brave.exe"), lambda *_: None)
            chromium.assert_not_called()

    def test_configured_chromium_partition_protects_external_resource(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            profile = Profile("Brave", root / "brave.exe", root, root.parent)
            entries = root / "Cache" / "Cache_Data"
            entries.mkdir(parents=True)
            (entries / "data_1").write_bytes(b"\0" * (256 * 1024 - 15) +
                    b"1/0/_dk_https://keep.test https://keep.test https://cdn.example:8080/a\0" +
                    b"1/0/_dk_https://example.org https://example.org https://ads.example/a\0" +
                    b"1/0/https://sub.keep.test/b\0")
            self.assertEqual(browser_cache.protected_origins(profile, ()), set())
            origins = browser_cache.protected_origins(profile, ("keep.test",))
            self.assertIn("https://cdn.example:8080", origins)
            self.assertIn("https://sub.keep.test", origins)
            self.assertNotIn("https://ads.example", origins)


class DownloadProtectionTests(unittest.TestCase):
    def test_gate_refuses_to_change_proxy_with_a_protected_process(self):
        rule = type("App", (), {"name": "Yaytsatube"})()
        with patch.object(global_mode, "protected_apps", return_value=[rule]), patch.object(
                global_mode.routing_rules, "processes", return_value={123: rule}), patch.object(
                global_mode, "protecting_downloads", return_value=True):
            with self.assertRaisesRegex(Closed, "Yaytsatube"):
                global_mode.check_protected_apps()

    def test_rule_server_wins_over_downloads_by_default(self):
        rule = type("App", (), {"name": "Yaytsatube"})()
        with tempfile.TemporaryDirectory() as folder, patch.object(
                global_mode, "OPTIONS", Path(folder) / "options.json"), patch.object(
                global_mode, "protected_apps", return_value=[rule]), patch.object(
                global_mode.routing_rules, "processes", return_value={123: rule}):
            global_mode.check_protected_apps()
            global_mode.set_protecting_downloads(True)
            with self.assertRaises(Closed):
                global_mode.check_protected_apps()
