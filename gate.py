"""Local CONNECT relay bound to one manually armed v2rayN/Xray generation."""
from i18n import tr
from dataclasses import dataclass
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import select
import socket
import socketserver
import struct
import threading
import time
import winreg
import psutil

V2RAY_NAME = "v2rayN.exe"
DNS_NAME = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}")
UPSTREAM = ("127.0.0.1", 10808)
LISTENER = ("127.0.0.1", 10883)
TARGET = "claude.ai"
ENV = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ClaudeNodeGate"
V2RAY_PATH = ENV / "v2ray-path.txt"
OLD_ROOT = Path(r"D:\Program Files\v2rayN")


def find_v2ray():
    candidates = []
    try:
        candidates.append(Path(V2RAY_PATH.read_text(encoding="utf-8")))
    except OSError:
        pass
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").casefold() == V2RAY_NAME.casefold():
            try:
                candidates.append(Path(process.exe()).parent)
            except psutil.Error:
                pass
    candidates.extend([OLD_ROOT, *(Path(os.environ.get(folder, "")) / "v2rayN"
                                  for folder in ("ProgramFiles", "LOCALAPPDATA", "ProgramFiles(x86)"))])
    for root in candidates:
        if valid_v2ray(root):
            return root
    return OLD_ROOT


def valid_v2ray(root):
    return root.is_absolute() and all((root / name).is_file() for name in
                                     (V2RAY_NAME, "guiConfigs/guiNDB.db", "bin/xray/xray.exe"))


ROOT = find_v2ray()
DEFAULT = [("192.0.2.25", 443, "raw"), ("192.0.2.25", 8443, "xhttp"),
           ("192.0.2.25", 2096, "grpc")]


class Closed(Exception):
    pass


def entry(ip, port, transport):
    value = ip.strip().rstrip(".").lower()
    try:
        address = str(ipaddress.ip_address(value))
    except ValueError:
        if not DNS_NAME.fullmatch(value):
            raise ValueError(tr("Не удалось распознать адрес сервера.", "Could not recognize the server address.")) from None
        address = value
    number = int(port)
    transport = {"tcp": "raw", "splithttp": "xhttp"}.get(transport.strip().lower(), transport.strip().lower())
    if not 1 <= number <= 65535 or transport not in {"raw", "xhttp", "grpc"}:
        raise ValueError(tr("Нужны адрес, порт 1–65535 и транспорт raw, xhttp или grpc.", "Enter an address, port 1–65535, and raw, xhttp, or grpc transport."))
    return address, number, transport


def route_identity(user, key, server_name, short_id):
    if not user or not key:
        return None
    encoded = json.dumps([user.lower(), key, server_name or "", (short_id or "").lower()])
    return hashlib.sha256(encoded.encode()).hexdigest()


def inspect_config(raw, *, identity=False):
    config = json.loads(raw)
    if any(config.get(key) for key in ("api", "observatory", "burstObservatory")):
        raise Closed("Динамическая конфигурация Xray не поддерживается.")
    routing = config.get("routing", {})
    if routing.get("script") or routing.get("balancers") or routing.get("domainStrategy", "AsIs") != "AsIs":
        raise Closed("Сложная маршрутизация Xray не поддерживается.")
    incoming = config.get("inbounds", [])
    if len(incoming) != 1 or not all(incoming[0].get(key) == value for key, value in
                                    {"port": UPSTREAM[1], "listen": UPSTREAM[0], "protocol": "mixed"}.items()):
        raise Closed("Не удалось подтвердить локальный вход Xray.")
    outbounds = config.get("outbounds", [])
    if not outbounds or outbounds[0].get("protocol") != "vless":
        raise Closed("Исходящий маршрут Xray различается с ожидаемым.")
    real = outbounds[0]
    valid_tags = {real.get("tag")}
    for outbound in outbounds[1:]:
        if outbound.get("protocol") == "blackhole":
            valid_tags.add(outbound.get("tag"))
        elif outbound.get("protocol") != "freedom":
            raise Closed("В конфигурации есть дополнительный исходящий маршрут.")
    for rule in routing.get("rules", []):
        if rule.get("outboundTag") in valid_tags:
            continue
        if rule.get("outboundTag") != "direct":
            raise Closed("Неизвестное правило маршрутизации Xray.")
        if any(rule.get(key) in (["geoip:private"], ["geosite:private"]) for key in ("ip", "domain")):
            continue
        tags = rule.get("inboundTag", [])
        if tags and all(isinstance(tag, str) and tag.startswith("direct-dns-") for tag in tags):
            continue
        raise Closed("Xray имеет прямой маршрут, который нельзя безопасно исключить.")
    stream = real.get("streamSettings", {})
    if (real.get("proxySettings") or stream.get("sockopt", {}).get("dialerProxy") or
            stream.get("security") != "reality"):
        raise Closed("Поддерживается один исходящий VLESS с REALITY без цепочки серверов.")
    settings = real.get("settings", {})
    if "vnext" in settings:
        if "address" in settings or "port" in settings:
            raise Closed("Формат исходящего сервера неоднозначен.")
        nodes = settings["vnext"]
    else:
        nodes = [settings] if "address" in settings and "port" in settings else []
    if len(nodes) != 1:
        raise Closed("В конфигурации выбрано несколько узлов.")
    try:
        node = nodes[0]
        route = entry(node["address"], node["port"], stream.get("network", "raw"))
        if not identity:
            return route
        users = node.get("users", [])
        if users and len(users) != 1:
            raise Closed("У профиля несколько вариантов входа.")
        user = users[0].get("id") if users else node.get("id")
        reality = stream.get("realitySettings", {})
        return route, route_identity(user, reality.get("publicKey") or reality.get("password"),
                                     reality.get("serverName"), reality.get("shortId"))
    except (ValueError, AttributeError, KeyError, TypeError) as exc:
        raise Closed("Текущий сервер использует неподдерживаемый формат. Доступ закрыт.") from exc


class TcpRow(ct.Structure):
    _fields_ = [(name, wt.DWORD) for name in ("state", "local", "local_port", "remote", "remote_port", "pid")]


def tcp_table():
    load = ct.WinDLL("iphlpapi").GetExtendedTcpTable
    load.argtypes = (ct.c_void_p, ct.POINTER(wt.DWORD), wt.BOOL, wt.ULONG, ct.c_int, wt.ULONG)
    size = wt.DWORD(0)
    load(None, ct.byref(size), False, socket.AF_INET, 5, 0)
    for _ in range(4):
        buffer = ct.create_string_buffer(size.value)
        result = load(buffer, ct.byref(size), False, socket.AF_INET, 5, 0)
        if result == 0:
            count = wt.DWORD.from_buffer_copy(buffer).value
            return (TcpRow*count).from_buffer_copy(buffer, 4)
        if result != 122:
            break
    raise Closed(tr("Windows не вернула владельцев TCP-соединений.", "Windows did not report the TCP connection owners."))


def local_side(row):
    return socket.inet_ntoa(struct.pack("<I", row.local)), socket.ntohs(row.local_port & 65535)


def remote_side(row):
    return socket.inet_ntoa(struct.pack("<I", row.remote)), socket.ntohs(row.remote_port & 65535)


def listener_owner():
    owners = {r.pid for r in tcp_table() if r.state == 2 and local_side(r) == UPSTREAM}
    if len(owners) != 1:
        raise Closed("Локальный прокси v2rayN сейчас недоступен.")
    return owners.pop()


def peer_owner(connection):
    peer, here = connection.getpeername(), connection.getsockname()
    for _ in range(8):
        owners = {r.pid for r in tcp_table() if r.state == 5 and local_side(r) == peer and remote_side(r) == here}
        if len(owners) == 1:
            return owners.pop()
        time.sleep(.025)
    raise Closed("Windows не подтвердила владельца соединения с Xray.")


def process_details(pid):
    api = ct.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    api.OpenProcess.restype = wt.HANDLE
    api.CloseHandle.argtypes = [wt.HANDLE]
    api.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD)]
    api.GetProcessTimes.argtypes = [wt.HANDLE] + [ct.POINTER(wt.FILETIME)]*4
    handle = api.OpenProcess(0x1000, False, pid)
    if not handle:
        raise Closed(tr("Xray остановился или заменился.", "Xray stopped or was replaced."))
    try:
        path = ct.create_unicode_buffer(32768)
        length = wt.DWORD(len(path))
        times = [wt.FILETIME() for _ in range(4)]
        if not (api.QueryFullProcessImageNameW(handle, 0, path, ct.byref(length)) and
                api.GetProcessTimes(handle, *(ct.byref(value) for value in times))):
            raise Closed(tr("Не удалось прочитать путь и время запуска Xray.", "Could not read the Xray path or launch time."))
        creation = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        return Path(path.value).resolve(), (creation-116444736000000000)*100
    finally:
        api.CloseHandle(handle)


def v2ray_running(root):
    expected = (root / V2RAY_NAME).resolve()
    for process in psutil.process_iter(["name"]):
        name = process.info["name"]
        if name and name.casefold() == V2RAY_NAME.casefold():
            try:
                if Path(process.exe()).resolve() == expected:
                    return True
            except (OSError, psutil.Error):
                continue
    return False


@dataclass(frozen=True)
class Snapshot:
    pid: int
    created: int
    fingerprint: str
    node: tuple
    profile: tuple | None = None
    identity: str | None = None

    @property
    def approval(self):
        return self.profile if self.profile is not None else self.node


def snapshot(root):
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
        enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
        if enabled != 1:
            raise Closed("Системный прокси v2rayN выключен.")
        endpoint = winreg.QueryValueEx(key, "ProxyServer")[0]
    if endpoint != f"{UPSTREAM[0]}:{UPSTREAM[1]}":
        raise Closed("Системный прокси Windows указывает на другой порт.")
    if not v2ray_running(root):
        raise Closed("v2rayN закрыт.")
    pid = listener_owner()
    path, born = process_details(pid)
    expected = (root/"bin"/"xray"/"xray.exe").resolve()
    if path != expected:
        raise Closed("Порт прокси принадлежит другому процессу.")
    file = root/"binConfigs"/"config.json"
    try:
        process = psutil.Process(pid)
        args = process.cmdline()[1:]
        if args not in (["run", "-c", "config.json"], ["run", "-config", "config.json"]):
            raise Closed("Команда запуска Xray не распознана.")
        if Path(process.cwd()).resolve() != file.parent.resolve():
            raise Closed("Xray запущен с другим каталогом конфигурации.")
    except psutil.Error as exc:
        raise Closed("Не удалось подтвердить, какой файл загрузил Xray.") from exc
    before = file.stat()
    if before.st_mtime_ns > born or before.st_size > 2_000_000:
        raise Closed("Файл маршрутов изменён после запуска Xray.")
    raw = file.read_bytes()
    after = file.stat()
    if before.st_mtime_ns != after.st_mtime_ns or before.st_size != after.st_size or listener_owner() != pid:
        raise Closed("Профиль меняется.")
    node, identity = inspect_config(raw, identity=True)
    return Snapshot(pid, born, hashlib.sha256(raw).hexdigest(), node, identity=identity)


class Gate:
    def __init__(self, root, nodes, sampler=snapshot):
        self.root = root
        self.nodes = set(nodes)
        self.sampler = sampler
        self.active = None
        self.lock = threading.RLock()
        self.message = "Отключено вручную."

    def current(self):
        try:
            return self.sampler(self.root)
        except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
            raise Closed("Не удалось подтвердить конфигурацию Xray.") from exc

    def arm(self):
        with self.lock:
            self.active = None
            current = self.current()
            if current.approval not in self.nodes:
                raise Closed("Текущий профиль отсутствует в списке разрешённых.")
            self.active = current
            self.message = "Разрешён текущий профиль Xray."
            return current

    def disarm(self, reason="Отключено вручную."):
        with self.lock:
            self.active = None
            self.message = reason

    def set_nodes(self, nodes):
        with self.lock:
            self.nodes = set(nodes)
            self.disarm("Список изменён. Включите доступ вручную.")

    def checked(self):
        with self.lock:
            if self.active is None:
                raise Closed(self.message)
            try:
                now = self.current()
                if now != self.active or now.approval not in self.nodes:
                    raise Closed("Профиль сменился. Включите доступ вручную.")
            except Closed as exc:
                self.disarm(str(exc))
                raise
            return now


def allowed_request(data, domains=(TARGET,)):
    first = data.split(b"\r\n", 1)[0].split()
    if len(first) != 3 or first[0] != b"CONNECT":
        return False
    try:
        host, port = first[1].decode("ascii").lower().rsplit(":", 1)
    except (UnicodeError, ValueError):
        return False
    host = host.rstrip(".")
    return (port == "443" and bool(DNS_NAME.fullmatch(host)) and
            any(host == domain or host.endswith("."+domain) for domain in domains))


class Relay(socketserver.StreamRequestHandler):
    def handle(self):
        source = self.connection
        gate = self.server.gate
        upstream = None
        try:
            source.settimeout(4)
            data = bytearray()
            while b"\r\n\r\n" not in data and len(data) < 16384:
                part = source.recv(4096)
                if not part:
                    return
                data.extend(part)
            if b"\r\n\r\n" not in data or not self.server.accept(source, data):
                raise Closed("CONNECT доступен только для claude.ai:443.")
            current = gate.checked()
            upstream = socket.create_connection(getattr(current, "upstream", UPSTREAM), timeout=2)
            if peer_owner(upstream) != current.pid or gate.checked() != current:
                raise Closed("Профиль изменился до начала соединения.")
        except (OSError, Closed):
            if upstream:
                upstream.close()
            try:
                source.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            return
        with upstream:
            try:
                upstream.sendall(data)
                source.settimeout(.5)
                upstream.settimeout(.5)
                sockets = [source, upstream]
                expiry = time.monotonic()
                while True:
                    if time.monotonic() >= expiry:
                        if gate.checked() != current:
                            break
                        expiry = time.monotonic()+.25
                    ready, _, _ = select.select(sockets, [], [], .1)
                    for active in ready:
                        data = active.recv(65536)
                        if not data:
                            return
                        other = upstream if active is source else source
                        other.sendall(data)
            except (OSError, Closed):
                pass


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, gate, address=None, accept=None):
        self.gate = gate
        self.accept = accept or (lambda _source, data: allowed_request(data))
        super().__init__(LISTENER if address is None else address, Relay)

    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()
