"""Strict mode: a local gate in front of the proxy client.

The Windows system proxy points to this gate. For every connection the gate decides:

* the site or app has a rule → it goes only through the client's local proxy, and only while the
  rule's server is active. The gate switches the server itself and holds the connection until the
  switch is confirmed. If the VPN is down or the switch fails, the connection is refused, so the
  site behaves as if there were no internet;
* the app is served by a neighbouring tool the user keeps ("coexist") → straight out;
* anything else → through the VPN while it works, otherwise straight out (or refused when the
  user asked for a full kill switch).

Open tunnels of a rule are closed as soon as its server stops being active.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import select
import socket
import threading

ZONED = threading.local()   # set per connection: the client is a browser on the VPN zone
import time
from urllib.parse import urlsplit
import winreg

import automatic
import gate
from i18n import tr

STATE = gate.ENV / "strict.json"
DEFAULT_PORT = 10850
HEAD_LIMIT = 64 * 1024
FAMILIES = {
    "youtube.com": ("youtu.be", "googlevideo.com", "ytimg.com", "ggpht.com", "youtube-nocookie.com",
                    "youtubei.googleapis.com", "youtube.googleapis.com", "yt.be"),
    "instagram.com": ("cdninstagram.com", "fbcdn.net", "igcdn.com"),
    "facebook.com": ("fbcdn.net", "fb.com", "facebook.net", "fbsbx.com"),
    "x.com": ("twitter.com", "twimg.com", "t.co"),
    "twitter.com": ("x.com", "twimg.com", "t.co"),
    "discord.com": ("discord.gg", "discordapp.com", "discordapp.net", "discord.media", "discordcdn.com"),
    "chatgpt.com": ("openai.com", "oaistatic.com", "oaiusercontent.com", "chat.openai.com"),
    "openai.com": ("chatgpt.com", "oaistatic.com", "oaiusercontent.com"),
    "claude.ai": ("anthropic.com", "claudeusercontent.com", "claude.com"),
    "netflix.com": ("nflxvideo.net", "nflximg.net", "nflxext.com", "nflxso.net"),
    "tiktok.com": ("tiktokcdn.com", "tiktokv.com", "ttwstatic.com", "byteoversea.com", "ibytedtos.com"),
    "spotify.com": ("scdn.co", "spotifycdn.com", "spotify.net"),
    "twitch.tv": ("ttvnw.net", "jtvnw.net", "twitchcdn.net"),
    "linkedin.com": ("licdn.com",),
    "soundcloud.com": ("sndcdn.com",),
    "medium.com": ("medium.org",),
    "notion.so": ("notion.site", "notion.com"),
    "figma.com": ("figma.net",),
    "gemini.google.com": ("bard.google.com",),
}
BLOCK_PAGE = """<!doctype html><meta charset="utf-8"><title>Яйцегейт</title>
<body style="font:16px system-ui;background:#171614;color:#f1ede6;display:grid;place-items:center;height:90vh">
<div style="max-width:460px;text-align:center"><div style="font-size:54px">🥚</div>
<h2>Яйцегейт закрыл доступ</h2><p style="color:#b9b2a7">{reason}</p></div></body>"""


# ------------------------------------------------------------------ state

def settings():
    try:
        data = automatic.read_json(STATE)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def update(**changes):
    data = settings()
    data.update(changes)
    automatic.write_json(STATE, data)
    return data


def enabled():
    return settings().get("enabled") is True


def upstream_hint():
    data = settings()
    if data.get("enabled") and data.get("claimed") and isinstance(data.get("upstream"), int):
        return data["upstream"]
    return None


# ------------------------------------------------------------------ registry

INET = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"


def read_proxy():
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INET) as key:
        values = {}
        for name, default in (("ProxyEnable", 0), ("ProxyServer", ""), ("ProxyOverride", "")):
            try:
                values[name] = winreg.QueryValueEx(key, name)[0]
            except OSError:
                values[name] = default
    return int(values["ProxyEnable"] or 0), str(values["ProxyServer"] or ""), str(values["ProxyOverride"] or "")


def write_proxy(enable, server, override):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INET, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, int(enable))
        winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, server)
        winreg.SetValueEx(key, "ProxyOverride", 0, winreg.REG_SZ, override)
    try:
        import ctypes
        wininet = ctypes.WinDLL("wininet")
        wininet.InternetSetOptionW(None, 39, None, 0)  # settings changed
        wininet.InternetSetOptionW(None, 37, None, 0)  # refresh
    except OSError:
        pass


def local_port(server):
    for part in server.split(";"):
        value = part.split("=", 1)[-1].strip()
        host, _, port = value.rpartition(":")
        if host.casefold() in ("127.0.0.1", "localhost", "[::1]") and port.isdigit():
            return int(port)
    return None


# ------------------------------------------------------------------ decisions

@dataclass(frozen=True)
class Decision:
    action: str  # "vpn", "direct" or "block"
    reason: str = ""
    rule: object = None
    tracker: bool = False


def site_domains(rule):
    host = (urlsplit(rule.target).hostname or "").casefold().strip(".")
    if host.startswith("www."):
        host = host[4:]
    domains = {host}
    for root, related in FAMILIES.items():
        if host == root or host.endswith("." + root):
            domains |= set(related)
    return domains


def matches(host, domains):
    host = host.casefold().strip(".")
    return any(host == item or host.endswith("." + item) for item in domains)


class Policy:
    """Decides where each connection goes. All collaborators are replaceable for tests."""

    def __init__(self, *, client=None, rules=None, bypass=None, prepare=None, approvals=None, port_alive=None):
        import clients
        import global_mode
        import neighbors
        import routing_rules
        self.client = client or (lambda: clients.active(clients.discover(30.0)))   # VPN apps rarely change
        self.rules = rules or routing_rules.load
        self.bypass = bypass or neighbors.bypass_apps
        self.prepare = prepare or global_mode.prepare
        self.approvals = approvals or (lambda: automatic.preferences()[0])
        self.port_alive = port_alive or alive
        self.lock = threading.Lock()
        self.cache = {}
        self.last_switch = (0.0, None)

    def cached(self, name, seconds, produce):
        value, stamp = self.cache.get(name, (None, 0.0))
        if time.monotonic() - stamp > seconds:
            value = produce()
            self.cache[name] = (value, time.monotonic())
        return value

    def forget(self, *names):
        for name in names:
            self.cache.pop(name, None)

    def upstream(self):
        def find():
            try:
                port = self.client().proxy_port()
            except Exception:
                port = upstream_hint() or settings().get("upstream")
            return port if isinstance(port, int) and self.port_alive(port) else None
        return self.cached("upstream", 2.0, find)

    def selected(self):
        def read():
            try:
                client = self.client()
                return client.selected() if client.running else None
            except Exception:
                return None
        return self.cached("selected", .4, read)

    def rule_for(self, host, exe):
        rules = self.cached("rules", 2.0, lambda: list(self.rules()))
        for rule in rules:
            if rule.kind == "app" and exe and os.path.normcase(rule.target) == os.path.normcase(exe):
                return rule
        for rule in rules:
            if rule.kind == "site" and matches(host, site_domains(rule)):
                return rule
        return None

    def risky(self, rule, host, name):
        """A rule site in a browser waits while a leak risk is unanswered; the window asks the user."""
        import browser_roles
        import risk_check
        if rule.kind != "site" or name not in browser_roles.BROWSER_EXES or getattr(ZONED, "value", False):
            return None
        if not self.cached("warn", 5.0, warn_enabled):
            return None
        risk = risk_check.blocking(rule)
        if not risk:
            return None
        risk_check.warn(host, rule, risk)
        return Decision("block", tr("Сайт подождёт: Яйцегейт заметил риск утечки и спрашивает, что делать.",
                                    "The site waits: Yaytsegate noticed a leak risk and asks what to do."), rule)

    def not_private(self, rule, host, exe):
        """A private-only site asked for by an ordinary browser: refused, with a notice offering the private one."""
        import browser_roles
        if Path(exe).name.casefold() not in browser_roles.BROWSER_EXES:
            return None
        private = self.cached("private", 10.0, browser_roles.private_exe)
        if not private or os.path.normcase(os.path.abspath(private)) == os.path.normcase(os.path.abspath(exe)):
            return None
        notice(host, rule, private)
        return Decision("block", tr(f"«{rule.name}» открывается только в приватном браузере "
                                    f"({Path(private).stem}). Так этот сайт не свяжут с тобой.",
                                    f"“{rule.name}” opens only in the private browser ({Path(private).stem}), "
                                    "so the site can't be tied to you."), rule)

    def profile(self, rule):
        import global_mode
        return global_mode.rule_profile(rule, self.approvals())

    def satisfied(self, rule):
        import global_mode
        if not global_mode.satisfied(self.selected(), self.profile(rule), self.approvals()):
            return False
        global_mode.remember(rule, self.selected())  # "keep the server": the first fitting server becomes its own
        return True

    def decide(self, host, exe=None):
        name = Path(exe).name.casefold() if exe else ""
        if name and name in self.cached("bypass", 5.0, lambda: set(self.bypass())):
            return Decision("direct")
        rule = self.rule_for(host, exe)
        if rule is not None and getattr(rule, "private_only", False) and name:
            refusal = self.not_private(rule, host, exe)
            if refusal:
                return refusal
        if rule is None and self.cached("trackers", 3.0, trackers_blocked):
            import privacy_guard
            if privacy_guard.is_tracker(host):
                return Decision("block", tr("Трекер заблокирован.", "Tracker blocked."), tracker=True)
        upstream = self.upstream()
        if rule is None:
            if upstream:
                return Decision("vpn")
            if settings().get("kill_all"):
                return Decision("block", tr("VPN выключен, а интернет без VPN запрещён.",
                                            "The VPN is off and traffic without it is blocked."))
            return Decision("direct")
        if not upstream:
            return Decision("block", tr(f"«{rule.name}» открывается только через VPN, а он сейчас выключен.",
                                        f"“{rule.name}” works only through the VPN, which is off."), rule)
        refusal = self.risky(rule, host, name)
        if refusal:
            return refusal
        if self.satisfied(rule):
            return Decision("vpn", rule=rule)
        with self.lock:
            self.forget("selected")
            if self.satisfied(rule):
                return Decision("vpn", rule=rule)
            moment, previous = self.last_switch
            profile = self.profile(rule)
            if previous and previous != profile and time.monotonic() - moment < 4:
                return Decision("block", tr("Сервер только что переключён для другого правила.",
                                            "The server was just switched for another rule."), rule)
            try:
                self.prepare(profile)
            except Exception as error:
                import diagnostics
                diagnostics.log_error("strict switch", error)
                return Decision("block", tr(f"Не удалось включить сервер для «{rule.name}»: {error}",
                                            f"Could not switch the server for “{rule.name}”: {error}"), rule)
            self.last_switch = (time.monotonic(), profile)
            self.forget("selected", "upstream")
            if not self.satisfied(rule) or not self.upstream():
                return Decision("block", tr("Нужный сервер не подтвердил подключение.",
                                            "The required server did not confirm the connection."), rule)
            return Decision("vpn", rule=rule)


NOTICES = []
NOTICE_LOCK = threading.Lock()
_LAST_NOTICE = {}


def notice(host, rule, browser):
    """Remember a refused private-only site for the tray, at most once a minute per site."""
    now = time.monotonic()
    if now - _LAST_NOTICE.get(rule.id, -999) < 60:
        return
    _LAST_NOTICE[rule.id] = now
    with NOTICE_LOCK:
        NOTICES.append({"host": host, "name": rule.name, "browser": browser, "url": rule.target})
        del NOTICES[:-5]


def take_notices():
    with NOTICE_LOCK:
        items = list(NOTICES)
        NOTICES.clear()
    return items


def warn_enabled():
    import privacy_guard
    return privacy_guard.settings()["warn_risks"]


def trackers_blocked():
    import privacy_guard
    return privacy_guard.settings()["block_trackers"]


def alive(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=.4):
            return True
    except OSError:
        return False


# ------------------------------------------------------------------ the gate

def read_head(connection):
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = connection.recv(8192)
        if not chunk:
            return None, b""
        data += chunk
        if len(data) > HEAD_LIMIT:
            return None, b""
    head, _, rest = data.partition(b"\r\n\r\n")
    return head.decode("latin-1"), rest


def pipe(left, right):
    sockets = [left, right]
    try:
        while True:
            readable, _, broken = select.select(sockets, [], sockets, 30)
            if broken:
                return
            if not readable:
                continue
            for source in readable:
                data = source.recv(65536)
                if not data:
                    return
                (right if source is left else left).sendall(data)
    except (OSError, ValueError):
        return


def close(*items):
    for item in items:
        try:
            item.close()
        except OSError:
            pass


class Gate:
    def __init__(self, policy, port=DEFAULT_PORT, *, owner=None):
        self.policy = policy
        self.owner = owner or self.find_owner
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.listener.bind(("127.0.0.1", port))
        except OSError:
            self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(256)
        self.port = self.listener.getsockname()[1]
        self.tunnels = {}
        self.guard = threading.Lock()
        self.running = True
        self.counts = {"vpn": 0, "direct": 0, "block": 0, "trackers": 0}
        self.last_block = ""
        threading.Thread(target=self.serve, daemon=True, name="strict-gate").start()

    def find_owner(self, peer):
        try:
            pid = gate.connection_owner(peer, ("127.0.0.1", self.port))
            ZONED.value = False
            if pid:
                import zone_browser
                ZONED.value = zone_browser.controlled(pid)
            return str(gate.process_details(pid)[0]) if pid else None
        except (OSError, gate.Closed):
            return None

    def serve(self):
        while self.running:
            try:
                connection, peer = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(connection, peer), daemon=True).start()

    def stop(self):
        self.running = False
        close(self.listener)
        with self.guard:
            for sockets in self.tunnels.values():
                close(*sockets)
            self.tunnels.clear()

    def drop_unsatisfied(self):
        """Close open tunnels whose rule no longer has its server active."""
        with self.guard:
            rules = [rule for rule in self.tunnels if rule is not None]
        for rule in rules:
            if not self.policy.satisfied(rule) or not self.policy.upstream():
                with self.guard:
                    close(*self.tunnels.pop(rule, set()))

    def track(self, rule, *sockets):
        with self.guard:
            self.tunnels.setdefault(rule, set()).update(sockets)

    def untrack(self, rule, *sockets):
        with self.guard:
            bucket = self.tunnels.get(rule)
            if bucket:
                bucket.difference_update(sockets)
                if not bucket:
                    self.tunnels.pop(rule, None)

    def handle(self, client, peer):
        upstream = None
        decision = None
        try:
            client.settimeout(20)
            head, rest = read_head(client)
            if not head:
                return
            lines = head.split("\r\n")
            method, target, _version = (lines[0].split(" ") + ["", ""])[:3]
            connect = method.upper() == "CONNECT"
            if connect:
                host, _, port = target.rpartition(":")
                host, port = host.strip("[]"), int(port or 443)
            else:
                parts = urlsplit(target)
                if parts.scheme != "http" or not parts.hostname:
                    client.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
                    return
                host, port = parts.hostname, parts.port or 80
            decision = self.policy.decide(host, self.owner(peer))
            self.counts[decision.action] += 1
            if decision.tracker:
                self.counts["trackers"] += 1
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                return
            if decision.action == "block":
                self.last_block = f"{host} · {decision.reason}"
                body = BLOCK_PAGE.format(reason=decision.reason).encode("utf-8")
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/html; charset=utf-8\r\n"
                               b"Connection: close\r\nContent-Length: " + str(len(body)).encode() +
                               b"\r\n\r\n" + body)
                return
            headers = [line for line in lines[1:] if line and not line.casefold().startswith(
                ("proxy-connection:", "connection:", "keep-alive:"))]
            if decision.action == "vpn":
                upstream = socket.create_connection(("127.0.0.1", self.policy.upstream()), timeout=10)
                if connect:
                    upstream.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
                    reply, extra = read_head(upstream)
                    if not reply or reply.split(" ")[1:2] != ["200"]:
                        client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
                        return
                    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n" + extra)
                else:
                    upstream.sendall(f"{method} {target} HTTP/1.1\r\n".encode("latin-1") +
                                     "\r\n".join([*headers, "Connection: close"]).encode("latin-1") +
                                     b"\r\n\r\n")
            else:
                upstream = socket.create_connection((host, port), timeout=10)
                if connect:
                    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                else:
                    parts = urlsplit(target)
                    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                    upstream.sendall(f"{method} {path} HTTP/1.1\r\n".encode("latin-1") +
                                     "\r\n".join([*headers, "Connection: close"]).encode("latin-1") +
                                     b"\r\n\r\n")
            if rest:
                upstream.sendall(rest)
            client.settimeout(None)
            upstream.settimeout(None)
            self.track(decision.rule, client, upstream)
            pipe(client, upstream)
        except (OSError, ValueError, IndexError):
            try:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
        finally:
            if decision is not None and upstream is not None:
                self.untrack(decision.rule, client, upstream)
            close(client, *(item for item in (upstream,) if item))


# ------------------------------------------------------------------ keeper (runs in the background worker)

class Keeper:
    """Starts the gate, keeps the system proxy pointed at it and restores everything when disabled."""

    def __init__(self, *, policy=None, registry=(None, None), scan=None):
        self.gate = None
        self.policy = policy
        self.read, self.write = registry[0] or read_proxy, registry[1] or write_proxy
        self.scan = scan
        self.issue = ""
        self.yielded = ""
        self.checked = 0.0
        self.found = []

    def neighbours(self):
        if time.monotonic() - self.checked > 10:
            import neighbors
            self.found = (self.scan or neighbors.scan)()
            self.checked = time.monotonic()
        return self.found

    def tick(self):
        state = settings()
        if not state.get("enabled"):
            if self.gate or state.get("claimed"):
                self.release(state)
            self.issue = ""
            return
        if self.gate is None:
            self.gate = Gate(self.policy or Policy(), int(state.get("port") or DEFAULT_PORT))
            if state.get("port") != self.gate.port:
                state = update(port=self.gate.port)
        ours = f"127.0.0.1:{self.gate.port}"
        enable, server, override = self.read()
        self.yielded = ""
        if not (enable == 1 and server == ours):
            port = local_port(server) if enable == 1 else None
            holder = self.holder(port) if port else None
            if holder is not None:
                self.yielded = holder
            else:
                if not state.get("claimed"):
                    state = update(saved={"enable": enable, "server": server, "override": override})
                if port and port != self.gate.port:
                    state = update(upstream=port)
                if "<local>" not in override:
                    override = ";".join(item for item in (override, "localhost;127.*;<local>") if item)
                self.write(1, ours, override)
                state = update(claimed=True)
        self.gate.drop_unsatisfied()
        self.issue = tr(f"Системный прокси занят программой {self.yielded}. Строгий режим ждёт.",
                        f"{self.yielded} holds the system proxy. Strict mode is waiting.") if self.yielded else ""

    def holder(self, port):
        """Name of a neighbouring tool that owns the proxy port and should be left alone."""
        import neighbors
        try:
            pid = next((row.pid for row in gate.tcp_table()
                        if row.state == 2 and gate.local_side(row)[1] == port), None)
        except (OSError, gate.Closed):
            return None
        if pid is None:
            return None
        tool = neighbors.owner_tool(pid, self.neighbours())
        if tool and neighbors.mode(tool.key) == "coexist":
            return tool.name
        return None

    def release(self, state):
        if self.gate:
            self.gate.stop()
            self.gate = None
        saved = state.get("saved") or {}
        if state.get("claimed"):
            try:
                enable, server, _override = self.read()
                if server.endswith(f":{state.get('port')}"):
                    self.write(saved.get("enable", 0), saved.get("server", ""), saved.get("override", ""))
            finally:
                update(claimed=False, saved=None)

    def snapshot(self):
        if not self.gate:
            return {"enabled": False}
        return {"enabled": True, "port": self.gate.port, "upstream": self.gate.policy.upstream(),
                "yielded": self.yielded, "counts": dict(self.gate.counts), "last_block": self.gate.last_block}
