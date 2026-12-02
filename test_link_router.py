import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import link_router
import routing_rules
import site_icons


class LinkRouterTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.chrome = Path(self.folder.name) / "chrome.exe"
        self.edge = Path(self.folder.name) / "msedge.exe"
        for path in (self.chrome, self.edge):
            path.write_bytes(b"")

    def tearDown(self):
        self.folder.cleanup()

    def test_most_specific_site_rule_picks_the_browser(self):
        rules = [routing_rules.make_rule("site", "YouTube", "youtube.com", None, browser=str(self.chrome)),
                 routing_rules.make_rule("site", "Music", "music.youtube.com", None, browser=str(self.edge)),
                 routing_rules.make_rule("site", "Plain", "example.org", None)]
        self.assertEqual(link_router.browser_for("https://www.youtube.com/watch?v=1", rules), str(self.chrome))
        self.assertEqual(link_router.browser_for("https://i.ytimg.com/vi/1.jpg", rules), str(self.chrome))
        self.assertEqual(link_router.browser_for("https://music.youtube.com/", rules), str(self.edge))
        self.assertIsNone(link_router.browser_for("https://example.org/", rules))
        self.assertIsNone(link_router.browser_for("https://wikipedia.org/", rules))

    def test_other_links_go_to_the_fallback_browser(self):
        rules = [routing_rules.make_rule("site", "YouTube", "youtube.com", None, browser=str(self.chrome))]
        with patch.object(routing_rules, "load", return_value=rules), patch.object(
                link_router, "fallback", return_value=str(self.edge)), patch.object(link_router.subprocess, "Popen") as run:
            link_router.open_url("https://wikipedia.org/")
            link_router.open_url("https://youtube.com/")
        self.assertEqual([call.args[0][0] for call in run.call_args_list], [str(self.edge), str(self.chrome)])

    def test_browser_is_kept_only_for_sites(self):
        app = routing_rules.make_rule("app", "Tool", str(self.chrome), None, browser=str(self.edge))
        self.assertIsNone(app.browser)


class SiteIconsTest(unittest.TestCase):
    def test_keyword_for_linked_apps(self):
        self.assertEqual(site_icons.keyword(site_icons.host_of("https://www.discord.com/app")), "discord")
        self.assertEqual(site_icons.keyword(site_icons.host_of("web.telegram.org")), "telegram")
        self.assertEqual(site_icons.keyword(site_icons.host_of("chatgpt.com")), "chatgpt")
        self.assertEqual(site_icons.keyword(site_icons.host_of("mail.google.com")), "")
        self.assertEqual(site_icons.keyword(site_icons.host_of("bbc.co.uk")), "bbc")


if __name__ == "__main__":
    unittest.main()
