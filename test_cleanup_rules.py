"""Per-site cookie and cache rules."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import browser_cache
import privacy_cleanup as cleanup
from privacy_cleanup import CleanupPolicy, SiteRule


class PolicyTests(unittest.TestCase):
    def test_most_specific_rule_wins_and_defaults_apply(self):
        policy = CleanupPolicy("clear", "keep", (SiteRule("google.com", "keep", "keep"),
                                                 SiteRule("ads.google.com", "clear", "clear")))
        self.assertFalse(policy.removes("cookies", "mail.google.com"))
        self.assertTrue(policy.removes("cookies", "x.ads.google.com"))
        self.assertTrue(policy.removes("cookies", "example.org"))
        self.assertFalse(policy.removes("cache", "example.org"))
        self.assertTrue(policy.removes("cache", "ads.google.com"))
        self.assertFalse(policy.removes("cookies", "cdn.other.net", "https://google.com"))

    def test_keep_everything_except_listed_sites(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "Cookies"
            with closing(sqlite3.connect(file)) as db:
                db.execute("CREATE TABLE cookies (host_key TEXT, top_frame_site_key TEXT)")
                db.executemany("INSERT INTO cookies VALUES (?,?)", [
                    (".youtube.com", ""), ("accounts.google.com", ""), ("tracker.net", "https://youtube.com")])
                db.commit()
            policy = CleanupPolicy("keep", "keep", (SiteRule("youtube.com", "clear", "keep"),))
            self.assertEqual(cleanup.cookie_rows(file, exceptions=policy), 2)
            with closing(sqlite3.connect(file)) as db:
                self.assertEqual(db.execute("SELECT host_key FROM cookies").fetchall(), [("accounts.google.com",)])

    def test_rules_round_trip_and_migrate_old_exceptions(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
                cleanup, "COOKIE_EXCEPTIONS", Path(folder) / "old.json"), patch.object(
                cleanup, "CLEANUP_RULES", Path(folder) / "rules.json"):
            cleanup.save_exceptions(["mail.ru"])
            migrated = cleanup.load_policy()
            self.assertEqual(migrated.sites, (SiteRule("mail.ru", "keep", "keep"),))
            policy = CleanupPolicy("keep", "clear", (SiteRule("YouTube.com", "clear", "keep"),))
            cleanup.save_policy(policy)
            self.assertEqual(cleanup.load_policy(), CleanupPolicy("keep", "clear", (SiteRule("youtube.com", "clear", "keep"),)))

    def test_chromium_scope_lists_only_sites_to_clear_when_keeping_by_default(self):
        profile = object()
        with patch.object(browser_cache, "protected_origins", side_effect=lambda _p, domains:
                          {f"https://{name}" for name in domains} | ({"https://music.youtube.com"} if domains else set())):
            scope = browser_cache.chromium_scope(profile, CleanupPolicy("keep", "keep", (
                SiteRule("youtube.com", "keep", "clear"), SiteRule("music.youtube.com", "keep", "keep"))))
            self.assertEqual(scope, {"origins": ["https://youtube.com"]})
            scope = browser_cache.chromium_scope(profile, CleanupPolicy("clear", "clear", (
                SiteRule("mail.ru", "keep", "keep"),)))
            self.assertEqual(scope["excludeOrigins"], ["https://mail.ru", "https://music.youtube.com"])


if __name__ == "__main__":
    unittest.main()
