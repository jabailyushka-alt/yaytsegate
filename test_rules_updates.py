import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import product
import routing_rules
import updates


class TestRules(unittest.TestCase):
    def test_rule_round_trip_preserves_profile(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
                routing_rules, "FILE", Path(folder) / "rules.json"):
            self.assertEqual(routing_rules.load(), [routing_rules.CLAUDE_SITE, routing_rules.CLAUDE_APP])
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


class TestUpdates(unittest.TestCase):
    def test_worker_waits_for_installation_readiness_before_startup_check(self):
        exe = Path("ClaudeGate.exe")
        ready = {"exe": str(exe), "ready": True}
        checks = [{**ready, "ready": False}, ready, None]
        with patch.object(updates, "get_update", return_value=None) as get_update, patch.object(
                updates.time, "sleep") as sleep, patch("integration.state", side_effect=checks), patch(
                "sys.frozen", True, create=True):
            updates.watch(exe, lambda _: self.fail("No newer release was found"))
        get_update.assert_called_once()
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, updates.INTERVAL])

    def test_update_requires_new_version_authentic_manifest_and_matching_installer(self):
        binary = b"test installer"
        key = Ed25519PrivateKey.generate()
        tag = "v99.0.1"
        base = updates.release_base(tag)
        manifest = json.dumps({"version": tag[1:], "size": len(binary), "file": product.INSTALLER,
                               "sha256": hashlib.sha256(binary).hexdigest()}).encode()
        data = {base + "/release.json": manifest, base + "/release.sig": key.sign(manifest),
                base + "/" + product.INSTALLER: binary}
        with tempfile.TemporaryDirectory() as folder, patch.object(
                product, "UPDATE_PUBLIC_KEY", key.public_key().public_bytes_raw().hex()), patch.object(
                updates, "latest_tag", return_value=tag) as latest, patch.object(
                updates, "open_asset", side_effect=lambda url: BytesIO(data[url])) as fetch:
            cache = Path(folder)
            update = updates.get_update(cache)
            installer, digest = update.installer, update.digest
            self.assertEqual(installer.read_bytes(), binary)
            self.assertEqual(digest, hashlib.sha256(binary).hexdigest())
            fetch.reset_mock()
            self.assertEqual(updates.get_update(cache, update), update)
            fetch.assert_not_called()
            installer.write_bytes(b"corrupt")
            data[base + "/" + product.INSTALLER] = b"x" * len(binary)
            with self.assertRaises(ValueError):
                updates.get_update(cache)
            self.assertEqual(installer.read_bytes(), b"corrupt")
            data[base + "/" + product.INSTALLER] = binary
            self.assertEqual(updates.get_update(cache).installer.read_bytes(), binary)
            data[base + "/release.sig"] = key.sign(manifest + b" ")
            with self.assertRaises(InvalidSignature):
                updates.get_update(cache)
            latest.return_value = "v" + product.VERSION
            self.assertIsNone(updates.get_update(cache))

    def test_update_urls_reject_other_hosts_and_credentials(self):
        for address in ("http://github.com/archive", "https://github.com.example.net/archive",
                        "https://user@github.com/archive", "https://github.com:8080/archive"):
            with self.subTest(address=address):
                self.assertFalse(updates.trusted_url(address))


if __name__ == "__main__":
    unittest.main()
