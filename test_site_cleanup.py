import unittest

import routing_rules
import site_cleanup


def site(id, days, target="https://www.youtube.com/watch"):
    return routing_rules.make_rule("site", id, target, id=id, cache_days=days)


class SiteCleanupTest(unittest.TestCase):
    def test_site_domain_drops_www_and_path(self):
        self.assertEqual(routing_rules.site_domain("https://www.YouTube.com/watch?v=1"), "youtube.com")
        self.assertEqual(routing_rules.site_domain("music.youtube.com"), "music.youtube.com")

    def test_new_rules_start_their_period_and_old_ones_become_due(self):
        rules = [site("a", 7), site("b", 1), site("c", 0)]
        now = 1_000_000.0
        ready, fresh = site_cleanup.due(rules, {"b": now - 2 * site_cleanup.DAY}, now)
        self.assertEqual([rule.id for rule in ready], ["b"])
        self.assertEqual(fresh, {"a": now})

    def test_not_due_before_the_period(self):
        now = 1_000_000.0
        ready, fresh = site_cleanup.due([site("a", 7)], {"a": now - 6 * site_cleanup.DAY}, now)
        self.assertEqual((ready, fresh), ([], {}))

    def test_cleanup_settings_only_for_sites_and_known_periods(self):
        rule = routing_rules.make_rule("site", "x", "x.com", clean_before=True, cache_days=5)
        self.assertTrue(rule.clean_before)
        self.assertEqual(rule.cache_days, 0)
        app = routing_rules.make_rule("app", "x", r"C:\Windows\notepad.exe", clean_before=True, cache_days=7,
                                      must_exist=False)
        self.assertEqual((app.clean_before, app.cache_days), (False, 0))

    def test_policy_touches_only_one_site(self):
        policy = site_cleanup.only("youtube.com", cache="clear")
        self.assertTrue(policy.removes("cache", "i.ytimg.youtube.com"))
        self.assertFalse(policy.removes("cache", "github.com"))
        self.assertFalse(policy.removes("cookies", "youtube.com"))


if __name__ == "__main__":
    unittest.main()
