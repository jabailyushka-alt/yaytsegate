"""Find proxy clients on this computer and drive them through one interface.

Two families are supported:

* v2rayN (its own database and window), kept compatible with earlier versions;
* every client that exposes the Clash API: Hiddify (sing-box), Clash Verge, Mihomo Party,
  FlClash, Clash Nyanpasu, Koala Clash, Clash for Windows, a bare sing-box or mihomo core, and
  any unknown program whose core answers the same API.

Nothing here turns the Windows system proxy on or off. Switching a server only changes which
outbound the client itself uses.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener
import winreg

import psutil

import automatic
import gate
from gate import Closed
from i18n import tr

PREFS = gate.ENV / "client.json"
LEAF_SKIP = {"direct", "reject", "reject-drop", "block", "pass", "dns", "compatible", "rejectdrop"}
GROUP_TYPES = {"selector"}
LOCAL = build_opener(ProxyHandler({}))  # never send controller requests through a proxy


@dataclass(frozen=True)
class Known:
    key: str
    name: str
    processes: tuple
    family: str = "clash"
    installs: tuple = ()
    configs: tuple = ()


KNOWN = (
    Known("v2rayn", "v2rayN", ("v2rayN.exe",), "v2rayn"),
    Known("hiddify", "Hiddify", ("Hiddify.exe", "HiddifyCli.exe", "hiddify-core.exe", "HiddifyService.exe"),
          installs=("Hiddify/Hiddify.exe",), configs=("%APPDATA%/Hiddify", "%LOCALAPPDATA%/Hiddify")),
    Known("clash-verge", "Clash Verge", ("clash-verge.exe", "Clash Verge.exe", "verge-mihomo.exe",
                                         "verge-mihomo-alpha.exe", "clash-verge-service.exe"),
          installs=("Clash Verge/clash-verge.exe", "Clash Verge/Clash Verge.exe"),
          configs=("%APPDATA%/io.github.clash-verge-rev.clash-verge-rev",)),
    Known("mihomo-party", "Mihomo Party", ("mihomo-party.exe", "Mihomo Party.exe"),
          installs=("mihomo-party/mihomo-party.exe", "Mihomo Party/Mihomo Party.exe"),
          configs=("%APPDATA%/mihomo-party",)),
    Known("flclash", "FlClash", ("FlClash.exe", "FlClashCore.exe", "FlClashHelperService.exe"),
          installs=("FlClash/FlClash.exe",), configs=("%APPDATA%/com.follow/clash",)),
    Known("nyanpasu", "Clash Nyanpasu", ("clash-nyanpasu.exe", "Clash Nyanpasu.exe"),
          installs=("Clash Nyanpasu/clash-nyanpasu.exe",), configs=("%APPDATA%/clash-nyanpasu",)),
    Known("koala", "Koala Clash", ("koala-clash.exe", "Koala Clash.exe"),
          installs=("Koala Clash/koala-clash.exe",), configs=("%APPDATA%/koala-clash",)),
    Known("cfw", "Clash for Windows", ("Clash for Windows.exe",),
          installs=("Clash for Windows/Clash for Windows.exe",), configs=("%USERPROFILE%/.config/clash",)),
    Known("karing", "Karing", ("karing.exe", "karingService.exe"), installs=("karing/karing.exe",),
          configs=("%APPDATA%/karing",)),
    Known("throne", "Throne / NekoRay", ("Throne.exe", "nekoray.exe", "nekobox.exe"), "other",
          installs=("Throne/Throne.exe", "nekoray/nekoray.exe")),
    Known("sing-box", "sing-box", ("sing-box.exe",)),
    Known("mihomo", "Mihomo", ("mihomo.exe", "clash.exe", "clash-meta.exe", "mihomo-windows-amd64.exe")),
)
BY_PROCESS = {name.casefold(): known for known in KNOWN for name in known.processes}


@dataclass(frozen=True)
class Server:
    id: str
    name: str
    group: str
    address: str
    port: int
    transport: str
    approval: tuple
    client: str = "v2rayn"
    risk: str = ""  # why the server is weak, "" when it is fine
    bare_tls: bool = False  # TLS or Reality without a uTLS fingerprint


@dataclass
class Detected:
    key: str
    name: str
    family: str
    exe: Path | None = None
    pids: set = field(default_factory=set)
    controller: str | None = None
    secret: str = ""
    locked: bool = False  # the controller answered but rejected every known secret

    @property
    def running(self):
        return bool(self.pids)


# ---------------------------------------------------------------- preferences

def preferences():
    try:
        data = automatic.read_json(PREFS)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_preferences(**changes):
    data = preferences()
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key] = {**data[key], **value}
        else:
            data[key] = value
    automatic.write_json(PREFS, data)
    invalidate()


def chosen_key():
    value = preferences().get("client")
    if isinstance(value, str) and value.casefold() == "other:yaytsegate":
        return None   # an older version could pick itself by mistake
    return value if isinstance(value, str) else None


# ---------------------------------------------------------------- discovery helpers

def expand(path):
    return Path(os.path.expandvars(path))


def program_roots():
    roots = []
    for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        if os.environ.get(name):
            roots.append(Path(os.environ[name]))
    if os.environ.get("LOCALAPPDATA"):
        roots += [Path(os.environ["LOCALAPPDATA"]) / "Programs", Path(os.environ["LOCALAPPDATA"])]
    for letter in "CDEFG":
        drive = Path(f"{letter}:/")
        if drive.exists():
            roots += [drive / "Program Files", drive / "Programs", drive]
    return list(dict.fromkeys(roots))


def uninstall_entries():
    base = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for flags in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, base, 0, winreg.KEY_READ | flags) as key:
                    names = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
            except OSError:
                continue
            for name in names:
                try:
                    with winreg.OpenKey(hive, base + "\\" + name, 0, winreg.KEY_READ | flags) as item:
                        values = {}
                        for value in ("DisplayName", "InstallLocation", "DisplayIcon"):
                            try:
                                values[value] = str(winreg.QueryValueEx(item, value)[0])
                            except OSError:
                                values[value] = ""
                        yield values
                except OSError:
                    continue


def installed(known, registry):
    for root in program_roots():
        for relative in known.installs:
            candidate = root / relative
            if candidate.is_file():
                return candidate
    words = {known.name.casefold(), known.key.replace("-", " ")}
    for entry in registry:
        if not any(word in entry["DisplayName"].casefold() for word in words):
            continue
        icon = entry["DisplayIcon"].split(",")[0].strip('"')
        if icon.casefold().endswith(".exe") and Path(icon).is_file():
            return Path(icon)
        folder = Path(entry["InstallLocation"].strip('"')) if entry["InstallLocation"] else None
        for exe in known.processes:
            if folder and (folder / exe).is_file():
                return folder / exe
    return None


def listening():
    ports = {}
    try:
        for row in gate.tcp_table():
            if row.state == 2:
                address, port = gate.local_side(row)
                if address in ("127.0.0.1", "0.0.0.0"):
                    ports.setdefault(row.pid, set()).add(port)
    except (OSError, Closed):
        pass
    return ports


def system_proxy_port():
    from browser_setup import INET
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INET) as key:
            if winreg.QueryValueEx(key, "ProxyEnable")[0] != 1:
                return None
            setting = str(winreg.QueryValueEx(key, "ProxyServer")[0])
    except OSError:
        return None
    match = re.search(r"(?:^|;)(?:https?=)?(?:127\.0\.0\.1|localhost|\[::1\]):(\d+)(?:;|$)", setting, re.I)
    return int(match[1]) if match else None


_HINTS = {}


def config_hints(known):
    """Secrets and controller ports written in a client's own configuration files (read at most once a minute:
    it walks the client's folders and reads its files)."""
    cached = _HINTS.get(known.key)
    if cached and time.monotonic() - cached[0] < 60:
        return cached[1]
    result = _config_hints(known)
    _HINTS[known.key] = (time.monotonic(), result)
    return result


def _config_hints(known):
    secrets, ports = [], []
    for folder in known.configs:
        root = expand(folder)
        if not root.is_dir():
            continue
        files = []
        for depth in ("*", "*/*", "*/*/*", "*/*/*/*"):
            files += [path for path in root.glob(depth) if path.suffix.casefold() in (".json", ".yaml", ".yml")]
        for path in sorted(files, key=lambda item: -item.stat().st_mtime if item.exists() else 0)[:60]:
            try:
                if path.stat().st_size > 3_000_000:
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "controller" not in text and "clash_api" not in text:
                continue
            secrets += re.findall(r'"secret"\s*:\s*"([^"\n]{0,200})"', text)
            secrets += [value.strip("'\"") for value in
                        re.findall(r"(?m)^\s*secret\s*:\s*([^\s#]{0,200})", text)]
            ports += [int(port) for port in re.findall(
                r"external[-_]controller[\"']?\s*[:=]\s*[\"']?[\w.\[\]:]*?:(\d{2,5})", text)]
    return list(dict.fromkeys(secrets)), list(dict.fromkeys(ports))


def call(controller, secret, method="GET", path="/", body=None, timeout=1.5):
    headers = {"Content-Type": "application/json"}
    if secret:
        headers["Authorization"] = "Bearer " + secret
    data = json.dumps(body).encode() if body is not None else None
    request = Request(controller + path, data=data, method=method, headers=headers)
    with LOCAL.open(request, timeout=timeout) as response:
        content = response.read(8_000_000)
    return json.loads(content) if content.strip() else None


def probe(port, secrets):
    """Return (secret, locked) when a Clash-compatible controller listens on this port."""
    controller = f"http://127.0.0.1:{port}"
    locked = False
    for secret in secrets:
        try:
            data = call(controller, secret, path="/version", timeout=.45)
        except HTTPError as error:
            if error.code == 401:
                locked = True
                continue
            return None
        except (URLError, OSError, ValueError):
            return None
        if isinstance(data, dict) and "version" in data:
            return secret, False
        return None
    return ("", True) if locked else None


# ---------------------------------------------------------------- discovery

_cache = {"time": 0.0, "items": []}
_lock = threading.Lock()


def invalidate():
    _cache["time"] = 0.0


def process_tree(process):
    pids = {process.pid}
    try:
        pids |= {child.pid for child in process.children(recursive=True)}
    except psutil.Error:
        pass
    return pids


def ours(pid):
    """Yaytsegate's own processes: its strict-mode gate holds the system proxy port, but it is no VPN client."""
    import product
    try:
        process = psutil.Process(pid)
        names = {process.name().casefold()}
        parent = process.parent()
        if parent:
            names.add(parent.name().casefold())
    except (psutil.Error, OSError):
        return False
    return product.EXECUTABLE.casefold() in names or (pid == os.getpid())


def discover(max_age=5.0):
    with _lock:
        if time.monotonic() - _cache["time"] < max_age:
            return list(_cache["items"])
        items = scan()
        _cache.update(time=time.monotonic(), items=items)
        return list(items)


_PROBED = {}


def scan():
    found = {}
    user = psutil.Process().username().casefold()
    for process in psutil.process_iter(["name"]):   # the owner is asked only for the few matches: it is slow
        known = BY_PROCESS.get((process.info.get("name") or "").casefold())
        if not known:
            continue
        item = found.setdefault(known.key, Detected(known.key, known.name, known.family))
        item.pids |= process_tree(process)
        if item.exe is None:
            try:
                if (process.username() or "").casefold() == user:
                    item.exe = Path(process.exe())
            except (psutil.Error, OSError):
                pass
    # Merge bare cores into the GUI that started them (sing-box under Hiddify and so on).
    for core in ("sing-box", "mihomo"):
        if core in found:
            for other in list(found.values()):
                if other.key != core and found[core].pids & other.pids:
                    other.pids |= found.pop(core).pids
                    break
    ports = listening()
    proxy_port = system_proxy_port()
    owner = next((pid for pid, values in ports.items() if proxy_port in values), None)
    if owner and owner != os.getpid() and not any(owner in item.pids for item in found.values())             and not ours(owner):
        try:
            process = psutil.Process(owner)
            parent = process.parent()
            gui = parent if parent and parent.pid > 4 and parent.name().casefold() not in (
                "explorer.exe", "services.exe", "svchost.exe") else process
            name = Path(gui.exe()).stem
            item = Detected("other:" + name.casefold(), name, "clash", Path(gui.exe()))
            item.pids = process_tree(gui)
            found[item.key] = item
        except (psutil.Error, OSError):
            pass
    registry = list(uninstall_entries())
    for known in KNOWN:
        if known.key == "v2rayn":
            continue
        if known.key not in found:
            exe = installed(known, registry)
            if exe:
                found[known.key] = Detected(known.key, known.name, known.family, exe)
    root = gate.root()
    if not gate.valid_v2ray(root):
        root = gate.find_v2ray(deep=True)
    if gate.valid_v2ray(root):
        item = found.setdefault("v2rayn", Detected("v2rayn", "v2rayN", "v2rayn"))
        item.exe = root / gate.V2RAY_NAME
    elif "v2rayn" in found:
        found["v2rayn"].family = "other"
    stored = preferences().get("secrets", {})
    for item in found.values():
        if item.family != "clash" or not item.running:
            continue
        known = next((entry for entry in KNOWN if entry.key == item.key), None)
        secrets, hinted = config_hints(known) if known else ([], [])
        candidates = list(dict.fromkeys([stored.get(item.key, ""), *secrets, ""]))
        own = sorted({port for pid in item.pids for port in ports.get(pid, ())} | set(hinted))
        own = [port for port in own if port != proxy_port][:40]
        memo = (item.key, tuple(own), tuple(candidates))
        known_result = _PROBED.get(memo)
        if known_result and time.monotonic() - known_result[0] < 60:
            results = known_result[1]   # the ports were asked a minute ago: asking again costs threads and waits
        else:
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda port: (port, probe(port, candidates)), own))
            _PROBED[memo] = (time.monotonic(), results)
        for port, result in results:
            if result and not result[1]:
                item.controller, item.secret, item.locked = f"http://127.0.0.1:{port}", result[0], False
                break
            if result:
                item.controller, item.locked = f"http://127.0.0.1:{port}", True
    order = {known.key: index for index, known in enumerate(KNOWN)}
    return sorted(found.values(), key=lambda item: (not item.running, order.get(item.key, 99), item.name))


# ---------------------------------------------------------------- backends

def clash_risk(kind, item):
    """The same weak-server check for what a Clash API reports about a proxy."""
    import catalog
    numbers = {"vmess": 1, "ss": 3, "shadowsocks": 3, "socks5": 4, "socks": 4, "vless": 5, "http": 10}
    if kind not in numbers:
        return ""
    stream = "tls" if item.get("tls") else ""
    if item.get("reality-opts") or item.get("reality"):
        stream = "reality"
    return catalog.risk(numbers[kind], stream, str(item.get("cipher") or ""), bool(item.get("skip-cert-verify")))


class Backend:
    family = "other"

    def __init__(self, detected):
        self.info = detected
        self.key = detected.key
        self.name = detected.name

    @property
    def running(self):
        return self.info.running

    def status(self):
        if not self.running:
            return tr("не запущен", "not running")
        return tr("запущен", "running")

    def servers(self):
        return []

    def selected(self):
        return None

    def delays(self):
        return {}

    def stamp(self):
        return None

    def launch(self):
        if not self.info.exe or not Path(self.info.exe).is_file():
            raise Closed(tr(f"Запусти {self.name} вручную.", f"Start {self.name} manually."))
        subprocess.Popen([str(self.info.exe)], cwd=Path(self.info.exe).parent,
                         creationflags=subprocess.CREATE_NO_WINDOW)

    def select(self, server):
        raise Closed(tr(f"{self.name} не поддерживает переключение серверов извне.",
                        f"{self.name} cannot switch servers from outside."))

    def describe(self):
        return f"{self.name} · {self.status()}"


def v2rayn_core(root):
    try:
        data = json.loads((gate.configs(root) / "guiNConfig.json").read_bytes())
        return data.get("CoreBasicItem") or {}
    except (OSError, ValueError, AttributeError):
        return {}


class V2rayN(Backend):
    family = "v2rayn"

    def __init__(self, detected):
        super().__init__(detected)
        self.root = Path(detected.exe).parent

    def stamp(self):
        folder = gate.configs(self.root)
        return (self.root, *((path.stat().st_mtime_ns, path.stat().st_size) if path.exists() else None
                             for path in (folder / "guiNDB.db", folder / "guiNDB.db-wal")))

    def servers(self):
        import catalog
        rows = catalog.profiles(self.root)
        default = (v2rayn_core(self.root).get("DefFingerprint") or "") if any(row.bare_tls for row in rows) else ""
        return [Server(row.id, row.name, row.group, row.address, row.port, row.transport, row.approval,
                       risk=row.risk, bare_tls=row.bare_tls and not default) for row in rows]

    def selected(self):
        import catalog
        return catalog.selected(self.root)

    def delays(self):
        import catalog
        import sqlite3
        try:
            with catalog.db(self.root) as db:
                return {key: value for key, value in
                        db.execute("SELECT IndexId,Delay FROM ProfileExItem WHERE Delay>0")}
        except sqlite3.Error:
            return {}

    @property
    def running(self):
        return gate.v2ray_running(self.root)

    def launch(self):
        subprocess.Popen([str(self.root / gate.V2RAY_NAME)], cwd=self.root)

    def select(self, server):
        import catalog
        import global_mode
        previous = catalog.selected(self.root)
        old = global_mode.system_proxy(self.root)
        global_mode.switch(self.root, server)
        deadline = time.monotonic() + 14
        while time.monotonic() < deadline:
            try:
                if catalog.selected(self.root) == server.id:
                    route = global_mode.system_proxy(self.root)
                    if server.id == previous or route.pid != old.pid:
                        return
            except (OSError, ValueError, Closed):
                pass
            time.sleep(.25)
        raise Closed(tr("v2rayN не подтвердил смену профиля. Проверь активный сервер в его окне.",
                        "v2rayN did not confirm the change. Check the active server in v2rayN."))

    def wait_ready(self, seconds=12):
        import global_mode
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                global_mode.system_proxy(self.root)
                return
            except (OSError, Closed):
                time.sleep(.25)

    def proxy_port(self):
        try:
            config = json.loads((gate.configs(self.root) / "guiNConfig.json").read_bytes())
            inbound = config.get("Inbound") or config.get("inbound") or []
            port = inbound[0].get("LocalPort") if inbound else None
            if isinstance(port, int) and port > 0:
                return port
        except (OSError, ValueError, AttributeError, IndexError):
            pass
        import global_mode
        return global_mode.local_port()


class Clash(Backend):
    family = "clash"

    def __init__(self, detected):
        super().__init__(detected)
        self._proxies = None
        self._read = 0.0

    def status(self):
        if not self.running:
            return tr("не запущен", "not running")
        if self.info.locked:
            return tr("нужен ключ API", "API key needed")
        if not self.info.controller:
            return tr("Clash API не найден", "Clash API not found")
        return tr("подключён", "connected")

    def request(self, method="GET", path="/", body=None):
        if not self.info.controller:
            raise Closed(tr(f"Не найден Clash API у {self.name}. Включи внешний контроллер в его настройках.",
                            f"{self.name} exposes no Clash API. Enable the external controller in its settings."))
        try:
            return call(self.info.controller, self.info.secret, method, path, body)
        except HTTPError as error:
            if error.code == 401:
                self.info.locked = True
                raise Closed(tr(f"{self.name} отклонил ключ API. Укажи его в настройках Яйцегейта.",
                                f"{self.name} rejected the API key. Enter it in Yaytsegate settings.")) from error
            raise Closed(f"{self.name}: HTTP {error.code}") from error
        except (URLError, OSError, ValueError) as error:
            invalidate()
            raise Closed(tr(f"{self.name} не отвечает.", f"{self.name} is not responding.")) from error

    def proxies(self, fresh=False):
        if fresh or self._proxies is None or time.monotonic() - self._read > .8:
            data = self.request(path="/proxies") or {}
            self._proxies = data.get("proxies", {}) if isinstance(data, dict) else {}
            self._read = time.monotonic()
        return self._proxies

    def groups(self):
        proxies = self.proxies()
        names = [name for name, item in proxies.items() if str(item.get("type", "")).casefold() in GROUP_TYPES]
        ordered = list((proxies.get("GLOBAL") or {}).get("all") or [])
        return sorted(names, key=lambda name: (name == "GLOBAL", ordered.index(name) if name in ordered else 999))

    def group(self):
        groups = self.groups()
        if not groups:
            raise Closed(tr(f"В {self.name} нет группы для выбора сервера.", f"{self.name} has no selectable group."))
        chosen = preferences().get("groups", {}).get(self.key)
        if chosen in groups:
            return chosen
        try:
            mode = str((self.request(path="/configs") or {}).get("mode", "")).casefold()
        except Closed:
            mode = ""
        if mode == "global" and "GLOBAL" in groups:
            return "GLOBAL"
        for preferred in ("select", "proxy", "Proxy", "PROXY"):
            if preferred in groups:
                return preferred
        return groups[0]

    def make_id(self, name):
        return f"{self.key}|{name}"

    def servers(self):
        proxies = self.proxies()
        group = self.group()
        rows = []
        for name in proxies[group].get("all") or []:
            item = proxies.get(name, {})
            kind = str(item.get("type", "")).casefold()
            if kind in LEAF_SKIP:
                continue
            digest = hashlib.sha256(f"{name}\0{kind}".encode()).hexdigest()[:16]
            rows.append(Server(self.make_id(name), name, group, "", 0, kind or "proxy",
                               (self.make_id(name), digest), self.key, clash_risk(kind, item)))
        return rows

    def selected(self):
        group = self.group()
        now = self.proxies().get(group, {}).get("now")
        return self.make_id(now) if now else None

    def delays(self):
        result = {}
        for name, item in self.proxies().items():
            history = item.get("history") or []
            if history and isinstance(history[-1], dict) and history[-1].get("delay"):
                result[self.make_id(name)] = int(history[-1]["delay"])
        return result

    def stamp(self):
        try:
            return json.dumps(self.proxies(), sort_keys=True, default=str)
        except Closed:
            return None

    def select(self, server):
        name = server.name
        group = self.group()
        self.request("PUT", "/proxies/" + quote(group, safe=""), {"name": name})
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if self.proxies(fresh=True).get(group, {}).get("now") == name:
                return
            time.sleep(.2)
        raise Closed(tr(f"{self.name} не подтвердил смену сервера.", f"{self.name} did not confirm the switch."))

    def wait_ready(self, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            invalidate()
            fresh = next((item for item in discover(0) if item.key == self.key), None)
            if fresh and fresh.controller and not fresh.locked:
                self.info = fresh
                return
            time.sleep(.5)
        raise Closed(tr(f"{self.name} запустился, но его Clash API не ответил.",
                        f"{self.name} started but its Clash API did not answer."))

    def proxy_port(self):
        data = self.request(path="/configs") or {}
        for key in ("mixed-port", "port", "socks-port"):
            if data.get(key):
                return int(data[key])
        return system_proxy_port()


def backend(detected):
    if detected.family == "v2rayn":
        return V2rayN(detected)
    if detected.family == "clash":
        return Clash(detected)
    return Backend(detected)


def active(items=None):
    """The client chosen by the user, or the best guess when nothing was chosen yet."""
    items = discover() if items is None else items
    if not items:
        raise Closed(tr("Не найдено ни одной программы для прокси (v2rayN, Hiddify, Clash и других).",
                        "No proxy client was found (v2rayN, Hiddify, Clash and others)."))
    key = chosen_key()
    chosen = next((item for item in items if item.key == key), None)
    if chosen is None and key:
        raise Closed(tr("Выбранная программа прокси не найдена. Выбери другую в настройках.",
                        "The chosen proxy client is missing. Pick another one in settings."))
    if chosen is None:
        usable = [item for item in items if item.family in ("v2rayn", "clash")]
        chosen = next((item for item in usable if item.key == "v2rayn"), None) or \
            next((item for item in usable if item.running), None) or (usable or items)[0]
    return backend(chosen)
