"""Strict gate: rule traffic only through the right server, fail-closed otherwise."""
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import routing_rules
import strict_gate


def serve(handler):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(16)

    def loop():
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=handler, args=(connection,), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    return listener


def echo(connection):
    with connection:
        while data := connection.recv(4096):
            connection.sendall(b"echo:" + data)


class Fake:
    """A VPN client whose local proxy forwards every CONNECT to the echo server."""

    def __init__(self, echo_port):
        self.selected_id = "nl"
        self.echo_port = echo_port
        self.seen = []
        self.proxy = serve(self.forward)
        self.port = self.proxy.getsockname()[1]
        self.running = True

    def forward(self, connection):
        head, _ = strict_gate.read_head(connection)
        self.seen.append(head.split("\r\n")[0])
        target = socket.create_connection(("127.0.0.1", self.echo_port))
        connection.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
        strict_gate.pipe(connection, target)
        connection.close()
        target.close()

    def proxy_port(self):
        return self.port

    def selected(self):
        return self.selected_id


def through_gate(port, host):
    connection = socket.create_connection(("127.0.0.1", port), timeout=5)
    connection.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode())
    head, rest = strict_gate.read_head(connection)
    status = head.split(" ")[1]
    if status == "200":
        connection.sendall(b"hello")
        rest += connection.recv(100)
    connection.close()
    return status, rest


class GateTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.state = patch.object(strict_gate, "STATE", Path(self.folder.name) / "strict.json")
        self.state.start()
        self.echo = serve(echo)
        self.client = Fake(self.echo.getsockname()[1])
        self.rules = [routing_rules.make_rule("site", "YouTube", "https://www.youtube.com", "de", id="yt"),
                      routing_rules.make_rule("site", "Any", "chatgpt.com", None, id="gpt")]
        self.switches = []

        def prepare(profile):
            self.switches.append(profile)
            self.client.selected_id = profile

        self.policy = strict_gate.Policy(client=lambda: self.client, rules=lambda: self.rules,
                                         bypass=lambda: {"discord.exe"}, prepare=prepare,
                                         approvals=lambda: {("nl", "x"), ("de", "y")},
                                         port_alive=lambda port: self.client.running)
        self.gate = strict_gate.Gate(self.policy, 0, owner=lambda peer: self.owner)
        self.owner = None

    def tearDown(self):
        self.gate.stop()
        self.client.proxy.close()
        self.echo.close()
        self.state.stop()
        self.folder.cleanup()

    def test_rule_site_switches_server_and_goes_through_vpn(self):
        status, data = through_gate(self.gate.port, "rr3.googlevideo.com")
        self.assertEqual(status, "200")
        self.assertEqual(data, b"echo:hello")
        self.assertEqual(self.switches, ["de"])
        self.assertEqual(self.client.seen, ["CONNECT rr3.googlevideo.com:443 HTTP/1.1"])

    def test_rule_site_is_blocked_while_vpn_is_down(self):
        self.client.running = False
        status, _ = through_gate(self.gate.port, "youtube.com")
        self.assertEqual(status, "403")
        self.assertEqual(self.gate.counts["block"], 1)

    def test_other_sites_fall_back_to_direct_unless_kill_switch(self):
        self.client.running = False
        decision = self.policy.decide("example.org")
        self.assertEqual(decision.action, "direct")
        strict_gate.update(kill_all=True)
        self.assertEqual(self.policy.decide("example.org").action, "block")

    def test_any_server_rule_accepts_a_ticked_server(self):
        self.assertEqual(self.policy.decide("chatgpt.com").action, "vpn")
        self.assertEqual(self.switches, [])

    def test_coexisting_app_goes_direct(self):
        self.owner = r"C:\Users\me\AppData\Local\Discord\app-1\Discord.exe"
        self.assertEqual(self.policy.decide("discord.com", self.owner).action, "direct")

    def test_failed_switch_blocks(self):
        def broken(profile):
            raise RuntimeError("server offline")
        self.policy.prepare = broken
        decision = self.policy.decide("youtube.com")
        self.assertEqual(decision.action, "block")
        self.assertIn("server offline", decision.reason)

    def test_tunnels_close_when_the_server_changes(self):
        connection = socket.create_connection(("127.0.0.1", self.gate.port), timeout=5)
        connection.sendall(b"CONNECT youtube.com:443 HTTP/1.1\r\n\r\n")
        strict_gate.read_head(connection)
        time.sleep(.2)
        self.client.selected_id = "nl"
        self.policy.forget("selected")
        self.gate.drop_unsatisfied()
        connection.settimeout(3)
        self.assertEqual(connection.recv(10), b"")
        connection.close()


class KeeperTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.state = patch.object(strict_gate, "STATE", Path(self.folder.name) / "strict.json")
        self.state.start()
        self.registry = [1, "127.0.0.1:10808", "localhost"]

    def tearDown(self):
        self.state.stop()
        self.folder.cleanup()

    def keeper(self):
        policy = strict_gate.Policy(client=lambda: None, rules=lambda: [], bypass=set, prepare=None,
                                    approvals=set, port_alive=lambda port: False)
        keeper = strict_gate.Keeper(policy=policy, registry=(lambda: tuple(self.registry),
                                                            lambda *values: self.registry.__setitem__(slice(None), values)),
                                    scan=list)
        keeper.holder = lambda port: None
        return keeper

    def test_claims_proxy_learns_client_port_and_restores_it(self):
        keeper = self.keeper()
        strict_gate.update(enabled=True, port=0)
        keeper.tick()
        ours = f"127.0.0.1:{keeper.gate.port}"
        self.assertEqual(self.registry[:2], [1, ours])
        self.assertIn("<local>", self.registry[2])
        self.assertEqual(strict_gate.settings()["upstream"], 10808)
        self.assertEqual(strict_gate.upstream_hint(), 10808)
        self.registry[:2] = [1, "127.0.0.1:10808"]  # the VPN app grabbed it back
        keeper.tick()
        self.assertEqual(self.registry[1], ours)
        strict_gate.update(enabled=False)
        keeper.tick()
        self.assertEqual(self.registry, [1, "127.0.0.1:10808", "localhost"])
        self.assertIsNone(keeper.gate)

    def test_leaves_the_proxy_to_a_coexisting_tool(self):
        keeper = self.keeper()
        keeper.holder = lambda port: "ByeDPI"
        strict_gate.update(enabled=True, port=0)
        keeper.tick()
        self.assertEqual(self.registry[1], "127.0.0.1:10808")
        self.assertIn("ByeDPI", keeper.issue)
        keeper.gate.stop()


if __name__ == "__main__":
    unittest.main()
