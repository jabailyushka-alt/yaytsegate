import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import product
import routing_rules
import updates


class TestRules(unittest.TestCase):
    def test_rule_round_trip_preserves_profile(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
                routing_rules, "FILE", Path(folder) / "rules.json"):
            self.assertEqual(routing_rules.load(), [])
            rule = routing_rules.make_rule("site", "", "example.com/path?q=test", "profile-id")
            routing_rules.save([rule])
            self.assertEqual(routing_rules.find(rule.id), rule)
            self.assertEqual(rule.target, "https://example.com/path?q=test")
            with self.assertRaises(ValueError):
                routing_rules.save([rule, rule])

    def test_rule_rejects_non_http_or_user_info(self):
        for value in ("file:///C:/secret.txt", "https://@example.com", "https://exa mple.com"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                routing_rules.website(value)

    def test_application_rule_is_created_from_a_user_selected_executable(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
                routing_rules, "FILE", Path(folder) / "rules.json"):
            path = Path(folder) / "Reader.exe"
            path.touch()
            app = routing_rules.make_rule("app", "", str(path), "profile-id")
            routing_rules.save([app])
            self.assertEqual(routing_rules.load(), [app])
            self.assertEqual(app.name, "Reader")
            self.assertEqual(app.target, str(path.resolve()))


class TestUpdates(unittest.TestCase):
    def test_only_the_current_brand_release_tag_is_accepted(self):
        key = Ed25519PrivateKey.generate()
        tag = updates.TAG_PREFIX + product.VERSION
        data = json.dumps({"version": product.VERSION, "size": 1, "file": product.INSTALLER,
                           "sha256": hashlib.sha256(b"a").hexdigest()}).encode()
        signature = key.sign(data)
        with patch.object(product, "UPDATE_PUBLIC_KEY", key.public_key().public_bytes_raw().hex()):
            self.assertEqual(updates.verify_manifest(data, signature, tag)["file"], product.INSTALLER)
            with self.assertRaises(ValueError):
                updates.verify_manifest(data, signature, "v" + product.VERSION)
            other = json.dumps({**json.loads(data), "file": "OtherSetup.exe"}).encode()
            with self.assertRaises(ValueError):
                updates.verify_manifest(other, key.sign(other), tag)

    def test_latest_release_accepts_only_the_current_brand(self):
        class ReleasePage(BytesIO):
            def __init__(self, tag):
                super().__init__()
                self.tag = tag

            def geturl(self):
                return f"https://github.com/{product.REPOSITORY}/releases/tag/{self.tag}"

        with patch.object(updates, "open_asset", side_effect=[ReleasePage("v9.0.0"),
                                                             ReleasePage("yaytsegate-v9.0.0")]):
            self.assertIsNone(updates.latest_tag())
            self.assertEqual(updates.latest_tag(), "yaytsegate-v9.0.0")
