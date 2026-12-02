"""Clash API clients (Hiddify, Clash Verge, Mihomo...) against a local fake controller."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import unquote

import clients


class FakeController(BaseHTTPRequestHandler):
    secret = "s3cret"
    state = {}

    def log_message(self, *args):
        pass

    def reply(self, code, data=None):
        body = json.dumps(data).encode() if data is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        if self.headers.get("Authorization") != f"Bearer {self.secret}":
            self.reply(401, {"message": "Unauthorized"})
            return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        if self.path == "/version":
            self.reply(200, {"version": "sing-box 1.11", "meta": True})
        elif self.path == "/configs":
            self.reply(200, {"mode": "rule", "mixed-port": 12334})
        elif self.path == "/proxies":
            self.reply(200, {"proxies": self.state})
        else:
            self.reply(404, {})

    def do_PUT(self):
        if not self.authorized():
            return
        group = unquote(self.path.removeprefix("/proxies/"))
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body["name"] not in self.state[group]["all"]:
            self.reply(400, {"message": "not found"})
            return
        self.state[group]["now"] = body["name"]
        self.reply(204)


def fake_state():
    return {
        "select": {"type": "Selector", "now": "NL Amsterdam", "all": ["auto", "NL Amsterdam", "DE Frankfurt", "direct"]},
        "auto": {"type": "URLTest", "now": "DE Frankfurt", "all": ["NL Amsterdam", "DE Frankfurt"]},
        "NL Amsterdam": {"type": "VLESS", "history": [{"delay": 84}]},
        "DE Frankfurt": {"type": "Trojan", "history": []},
        "direct": {"type": "Direct"},
        "GLOBAL": {"type": "Selector", "now": "select", "all": ["select", "direct"]},
    }


class ClashTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeController)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeController.state = fake_state()
        self.folder = tempfile.TemporaryDirectory()
        self.prefs = patch.object(clients, "PREFS", Path(self.folder.name) / "client.json")
        self.prefs.start()

    def tearDown(self):
        self.prefs.stop()
        self.folder.cleanup()

    def backend(self, secret="s3cret"):
        info = clients.Detected("hiddify", "Hiddify", "clash", pids={1},
                                controller=f"http://127.0.0.1:{self.port}", secret=secret)
        return clients.Clash(info)

    def test_probe_finds_controller_and_reports_a_locked_one(self):
        self.assertEqual(clients.probe(self.port, ["wrong", "s3cret"]), ("s3cret", False))
        self.assertEqual(clients.probe(self.port, ["wrong", ""]), ("", True))

    def test_servers_selection_and_delays(self):
        client = self.backend()
        self.assertEqual(client.group(), "select")
        servers = client.servers()
        self.assertEqual([row.name for row in servers], ["auto", "NL Amsterdam", "DE Frankfurt"])
        self.assertEqual(client.selected(), "hiddify|NL Amsterdam")
        self.assertEqual(client.delays(), {"hiddify|NL Amsterdam": 84})
        client.select(servers[2])
        self.assertEqual(FakeController.state["select"]["now"], "DE Frankfurt")
        self.assertEqual(client.selected(), "hiddify|DE Frankfurt")
        self.assertEqual(client.proxy_port(), 12334)

    def test_user_can_pick_another_group(self):
        clients.save_preferences(groups={"hiddify": "GLOBAL"})
        self.assertEqual(self.backend().group(), "GLOBAL")

    def test_wrong_key_is_reported(self):
        with self.assertRaisesRegex(clients.Closed, "ключ|key"):
            self.backend("bad").servers()

    def test_config_hints_read_hiddify_secret(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / "hiddify" / "data"
            data.mkdir(parents=True)
            (data / "current-config.json").write_text(json.dumps({"experimental": {"clash_api": {
                "external_controller": "127.0.0.1:16756", "secret": "abc-123"}}}), encoding="utf-8")
            known = clients.Known("hiddify", "Hiddify", (), configs=(folder,))
            self.assertEqual(clients.config_hints(known), (["abc-123"], [16756]))

    def test_active_prefers_choice_then_v2rayn_then_running(self):
        items = [clients.Detected("hiddify", "Hiddify", "clash", pids={5}),
                 clients.Detected("clash-verge", "Clash Verge", "clash")]
        self.assertEqual(clients.active(items).key, "hiddify")
        clients.save_preferences(client="clash-verge")
        self.assertEqual(clients.active(items).key, "clash-verge")
        clients.save_preferences(client="missing")
        with self.assertRaises(clients.Closed):
            clients.active(items)


if __name__ == "__main__":
    unittest.main()
