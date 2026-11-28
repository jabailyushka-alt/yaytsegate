"""Use synthetic profile data to check the boundaries of destructive cleanup."""
from pathlib import Path
from contextlib import closing
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import os

import automatic
from gate import Closed
import privacy_cleanup as cleanup


class CleanupTests(unittest.TestCase):
    def test_cookies_and_partitions_preserve_unrelated_sites(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "Cookies"
            with closing(sqlite3.connect(file)) as db:
                db.execute("CREATE TABLE cookies (host_key TEXT, top_frame_site_key TEXT)")
                db.executemany("INSERT INTO cookies VALUES (?,?)", [
                    (".claude.ai", ""),
                    ("auth.claude.ai", "https://unrelated.test"),
                    ("id.example.test", "https://claude.ai"),
                    ("notclaude.ai", ""),
                    ("claude.ai.unrelated.test", ""),
                    ("id.example.test", "https://unrelated.test"),
                ])
                db.commit()
            self.assertEqual(cleanup.cookie_rows(file), 3)
            self.assertEqual(cleanup.cookie_rows(file), 0)
            with closing(sqlite3.connect(file)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM cookies").fetchone()[0], 3)

    def test_browser_storage_removal_is_scoped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = cleanup.Profile("Firefox", root / "firefox.exe", root)
            archive = root / "storage" / "default"
            indexed = root / "IndexedDB"
            directories = [archive / "https+++claude.ai", archive / "https+++claude.ai.unrelated.test",
                           archive / "https+++unrelated.test^partitionKey=%28https%2Cclaude.ai%29",
                           indexed / "https_auth.claude.ai_0.indexeddb.leveldb",
                           indexed / "https_unrelated.test_0.indexeddb.leveldb"]
            for entry in directories:
                entry.mkdir(parents=True)
                (entry / "synthetic").write_text("local data", encoding="utf-8")
            cleanup.gecko_data(profile)
            cleanup.chromium_indexeddb(profile)
            self.assertEqual([entry.exists() for entry in directories], [False, True, False, False, True])

    def test_live_relay_refuses_connections_during_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "cleanup.lock"
            marker.touch()
            with patch.object(automatic, "PURGING", marker):
                with self.assertRaisesRegex(Closed, "being cleared"):
                    automatic.AutomaticGate().checked()

    def test_desktop_reset_is_limited_to_the_claude_package(self):
        with (patch.object(cleanup.desktop, "package_processes", return_value=[]),
              patch.object(cleanup.integration, "ps", return_value="RESET") as command,
              patch.object(cleanup, "remove_tree")):
            self.assertTrue(cleanup.reset_desktop().complete)
            text = command.call_args.args[0]
            self.assertIn("Claude_pzs8sxrjxfjjc", text)
            self.assertIn("Reset-AppxPackage", text)
            self.assertIn("$app.PackageFullName", text)

    def test_failed_windows_reset_clears_only_the_target_package(self):
        with tempfile.TemporaryDirectory() as directory:
            local = Path(directory)
            home = local / "Packages" / cleanup.desktop.FAMILY
            parent = home / "LocalState"
            parent.mkdir(parents=True)
            file = parent / "token"
            file.write_text("synthetic data", encoding="utf-8")
            unrelated = home / "SystemAppData"
            unrelated.mkdir()
            keep = unrelated / "registration"
            keep.write_text("metadata", encoding="utf-8")
            with (patch.dict(os.environ, {"LOCALAPPDATA": directory}),
                  patch.object(cleanup.desktop, "package_processes", return_value=[]),
                  patch.object(cleanup.integration, "ps", return_value="ERROR 80070005")):
                result = cleanup.reset_desktop()
            self.assertTrue(result.complete, result.note)
            self.assertFalse(file.exists())
            self.assertTrue(parent.is_dir())
            self.assertTrue(keep.exists())

    def test_custom_claude_code_path_prevents_desktop_reset(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            code = directory / "Packages" / cleanup.desktop.FAMILY / "LocalState" / ".claude"
            with (patch.dict(os.environ, {"LOCALAPPDATA": folder, "CLAUDE_CONFIG_DIR": str(code)}),
                  patch.object(cleanup.desktop, "package_processes") as processes,
                  patch.object(cleanup.integration, "ps") as native_reset):
                result = cleanup.reset_desktop()
            self.assertFalse(result.complete)
            self.assertIn("Claude Code", result.note)
            processes.assert_not_called()
            native_reset.assert_not_called()

    def test_all_cookie_mode_clears_all_sites_and_skips_desktop(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = root / "Cookies"
            with closing(sqlite3.connect(data)) as db:
                db.execute("CREATE TABLE cookies (host_key TEXT)")
                db.executemany("INSERT INTO cookies VALUES (?)", [("claude.ai",), ("other.test",)])
                db.commit()
            browser = next(item for item in cleanup.browser_setup.KNOWN if item.name == "Chrome")
            exe = root / "chrome.exe"
            progress = []
            with (patch.object(cleanup.browser_setup, "discover", return_value=[(browser, exe)]),
                  patch.object(cleanup, "profiles_for", return_value=[cleanup.Profile("Chrome", exe, root)]),
                  patch.object(cleanup, "browser_processes", return_value=[]),
                  patch.object(cleanup, "reset_desktop") as reset,
                  patch.object(cleanup, "chromium_clear") as runtime):
                results = cleanup.clear_local(lambda *args: progress.append(args), all_sites=True)
            self.assertEqual(results[0].cookies, 2)
            self.assertEqual(progress[-1][:2], (1, 1))
            reset.assert_not_called()
            runtime.assert_not_called()

    def test_cookie_exceptions_preserve_subdomains_and_partitions(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "Cookies"
            with closing(sqlite3.connect(file)) as db:
                db.execute("CREATE TABLE cookies (host_key TEXT, top_frame_site_key TEXT)")
                db.executemany("INSERT INTO cookies VALUES (?,?)", [
                    ("higgsfield.ai", ""),
                    (".auth.higgsfield.ai", ""),
                    ("inside.other.test", "https://higgsfield.ai"),
                    ("higgsfield.ai.other.test", ""),
                    ("claude.ai", ""),
                ])
                db.commit()
            exceptions = (cleanup.normalize_exception("https://HIGGSFIELD.ai/profile"),)
            self.assertEqual(exceptions, ("higgsfield.ai",))
            self.assertEqual(cleanup.cookie_rows(file, all_sites=True, exceptions=exceptions), 2)
            with closing(sqlite3.connect(file)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM cookies").fetchone()[0], 3)


if __name__ == "__main__":
    unittest.main()
