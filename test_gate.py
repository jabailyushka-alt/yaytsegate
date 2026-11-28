import os
import json
from pathlib import Path
import socket
import threading
from unittest.mock import MagicMock, patch

import browser_policy
import gate
from gate import Gate, Snapshot, Closed


def relay_test():
    listed = gate.DEFAULT[0]
    unlisted = ("192.0.2.100", 443, "raw")
    state = {"node": listed, "phase": 1}

    def sample(_):
        return Snapshot(os.getpid(), state["phase"], str(state["phase"]), state["node"])

    old = gate.UPSTREAM, gate.LISTENER
    tested = Gate(Path("."), [listed], sample)
    with socket.socket() as fixture:
        fixture.bind(("127.0.0.1", 0))
        fixture.listen()
        gate.UPSTREAM, gate.LISTENER = fixture.getsockname(), ("127.0.0.1", 0)
        received = []
        finished = threading.Event()

        def serve():
            with fixture.accept()[0] as sock:
                sock.settimeout(4)
                received.append(sock.recv(4096))
                sock.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                while sock.recv(4096):
                    pass
            finished.set()

        threading.Thread(target=serve, daemon=True).start()
        with gate.Server(tested) as relay:
            threading.Thread(target=relay.serve_forever, daemon=True).start()

            def visit():
                sock = socket.create_connection(relay.server_address, timeout=2)
                sock.sendall(b"CONNECT claude.ai:443 HTTP/1.1\r\nHost: claude.ai\r\n\r\n")
                return sock

            try:
                with visit() as sock:
                    assert b"502" in sock.recv(1024)
                assert not received
                tested.arm()
                with visit() as sock:
                    assert b"200 Connection Established" in sock.recv(1024)
                    state.update(node=unlisted, phase=2)
                    assert not sock.recv(1)
                assert finished.wait(2)
                with visit() as sock:
                    assert b"502" in sock.recv(1024)
                assert len(received) == 1
                try:
                    tested.arm()
                except Closed:
                    pass
                else:
                    raise AssertionError("Armed while unlisted")
                state.update(node=listed, phase=3)
                with visit() as sock:
                    assert b"502" in sock.recv(1024)
            finally:
                relay.shutdown()
                gate.UPSTREAM, gate.LISTENER = old


if __name__ == "__main__":
    fixture = {"inbounds": [{"port": 10808, "listen": "127.0.0.1", "protocol": "mixed"}],
               "outbounds": [{"protocol": "vless", "tag": "proxy",
                              "streamSettings": {"network": "raw", "security": "reality"}}]}
    for settings in ({"address": gate.DEFAULT[0][0], "port": 443},
                     {"vnext": [{"address": gate.DEFAULT[0][0], "port": 443}]}):
        fixture["outbounds"][0]["settings"] = settings
        assert gate.inspect_config(json.dumps(fixture)) == gate.DEFAULT[0]
    with (patch.object(gate.winreg, "OpenKey", return_value=MagicMock()),
          patch.object(gate.winreg, "QueryValueEx", return_value=(0, 4)),
          patch.object(gate, "listener_owner") as listener):
        try:
            gate.snapshot(gate.ROOT)
        except Closed as error:
            assert "выключен" in str(error)
        else:
            raise AssertionError("Clear System Proxy should close the gate")
        listener.assert_not_called()
    relay_test()
    try:
        current = gate.snapshot(gate.ROOT)
        print("Real Xray snapshot:", "approved" if current.node in gate.DEFAULT else "outside the allowlist")
    except Closed as error:
        print("Real Xray snapshot closed:", error)
    if not browser_policy.policy_status():
        before, after = browser_policy.changes()
        assert len(before) == len(after) == 3 and all(a != b for a, b in zip(before, after))
    print("PASS: CONNECT to verified peer; default deny; close on profile change; no automatic rearm; PAC policies")
