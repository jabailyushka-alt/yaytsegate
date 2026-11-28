"""Windows background relay with independent Xray routes for selected profiles."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import ctypes as c
from ctypes import wintypes as w
import http.client
import json
from pathlib import Path
import socket
import ssl
import subprocess
import threading
import time

import catalog
import desktop
from gate import Closed, ENV, LISTENER, ROOT, Server, local_side, peer_owner, tcp_table
import wfp
import sqlite3
from i18n import tr

PREFS = ENV / "automatic.json"
STATUS = ENV / "background.json"
PURGING = ENV / "claude-cleanup.lock"
PROBE_HOSTS = ("example.com", "www.cloudflare.com")
INTERVAL = 12
FAILURES = {
    "config": ("Параметры профиля не поддерживаются", "Unsupported profile settings"),
    "core": ("Xray не запустился", "Xray did not start"),
    "job": ("Windows не разрешила запустить изолированный Xray", "Windows blocked the isolated Xray process"),
    "listener": ("Xray не открыл локальный порт", "Xray did not open a local port"),
    "timeout": ("Сервер не ответил на проверку", "The server did not respond"),
    "tls": ("Сбой при проверке сертификата", "Certificate check failed"),
    "network": ("Нет HTTPS-соединения через сервер", "The server could not establish an HTTPS connection"),
    "pending": ("Проверка…", "Checking…"),
}


def failure(reason, default=""):
    return tr(*FAILURES[reason]) if reason in FAILURES else default


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data), encoding="utf-8")
    temp.replace(path)


def preferences(rows):
    if not PREFS.exists():
        return catalog.restore_initial(rows, []), None
    data = read_json(PREFS)
    approved = {tuple(item) for item in data["approved"]}
    priority = tuple(data["priority"]) if data.get("priority") else None
    return approved, priority if priority in approved else None


def profile_routes(root):
    with catalog.db(root) as db:
        query = """SELECT p.*, s.Remarks AS GroupName FROM ProfileItem p
                   LEFT JOIN SubItem s ON s.Id=p.Subid LEFT JOIN ProfileExItem x ON x.IndexId=p.IndexId
                   ORDER BY s.Sort,x.Sort,p.rowid"""
        return [(catalog.profile(row), dict(row)) for row in db.execute(query)]


def options(raw):
    if not raw:
        return {}
    result = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(result, dict):
        raise ValueError("Unsupported v2rayN profile options")
    return {key.casefold(): value for key, value in result.items()}


def configuration(profile, data, port):
    if profile.node is None:
        raise ValueError("Unsupported profile")
    address, remote_port, network = profile.node
    proto = options(data.get("ProtoExtra"))
    transport = options(data.get("TransportExtra"))
    if data.get("Finalmask") or data.get("PreSocksPort"):
        raise ValueError("Chained and masked profiles are not supported")
    stream = {"network": "tcp" if network == "raw" else network, "security": "reality", "realitySettings": {
        "serverName": data.get("Sni") or address,
        "publicKey": data["PublicKey"],
        "shortId": data.get("ShortId") or "",
        "fingerprint": data.get("Fingerprint") or "chrome",
        "spiderX": data.get("SpiderX") or "",
    }}
    if data.get("Mldsa65Verify"):
        stream["realitySettings"]["mldsa65Verify"] = data["Mldsa65Verify"]
    host = transport.get("host") or data.get("RequestHost") or ""
    path = transport.get("path") or data.get("Path") or ""
    header = data.get("HeaderType") or ""
    if network == "grpc":
        stream["grpcSettings"] = {
            "serviceName": transport.get("grpcservicename") or path,
            "authority": transport.get("grpcauthority") or host,
            "multiMode": (transport.get("grpcmode") or header) in {"multi", "multiMode"},
        }
    elif network == "xhttp":
        extra_raw = transport.get("xhttpextra") or data.get("Extra")
        extra = json.loads(extra_raw) if isinstance(extra_raw, str) else extra_raw
        if extra and (not isinstance(extra, dict) or any(k.casefold() == "downloadsettings" for k in extra)):
            raise ValueError("Alternate XHTTP endpoints are not supported")
        stream["xhttpSettings"] = {"path": path or "/", "host": host,
                                   "mode": transport.get("xhttpmode") or header or "auto"}
        if extra:
            stream["xhttpSettings"]["extra"] = extra
    elif (transport.get("rawheadertype") or header) not in {"", "none"}:
        raise ValueError("Unsupported raw proxy header")
    user = {"id": data.get("Password") or data.get("Id"),
            "encryption": proto.get("vlessencryption") or data.get("Security") or "none",
            "flow": proto.get("flow") or data.get("Flow") or ""}
    outbound = {
        "protocol": "vless", "tag": "protected",
        "settings": {"vnext": [{"address": address, "port": remote_port, "users": [user]}]},
        "streamSettings": stream,
    }
    # Keep the config single-route. Xray has no direct outbound to fall back to.
    return {"log": {"loglevel": "none"}, "inbounds": [{"port": port, "listen": "127.0.0.1", "protocol": "http"}],
            "outbounds": [outbound]}


class BasicLimits(c.Structure):
    _fields_ = [("per_process", c.c_int64), ("per_job", c.c_int64), ("flags", w.DWORD),
                ("minimum", c.c_size_t), ("maximum", c.c_size_t), ("process_limit", w.DWORD),
                ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]


class JobLimits(c.Structure):
    _fields_ = [("basic", BasicLimits), ("io", c.c_uint64 * 6), ("memory", c.c_size_t * 4)]


class Job:
    def __init__(self):
        self.kernel = c.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
        self.kernel.CreateJobObjectW.restype = w.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
        self.kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        self.kernel.CloseHandle.argtypes = [w.HANDLE]
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise c.WinError(c.get_last_error())
        limits = JobLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(self.handle, 9, c.byref(limits), c.sizeof(limits)):
            error = c.WinError(c.get_last_error())
            self.close()
            raise error

    def assign(self, process):
        if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise c.WinError(c.get_last_error())

    def close(self):
        self.kernel.CloseHandle(self.handle)


@dataclass(frozen=True)
class Route:
    profile: tuple
    upstream: tuple
    pid: int


class CoreStartError(OSError):
    pass


@dataclass(frozen=True)
class Probe:
    delay: int | None = None
    issue: str = ""


class Core:
    def __init__(self, job, root, profile, data):
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            address = reservation.getsockname()
        config = configuration(profile, data, address[1])
        executable = root / "bin" / "xray" / "xray.exe"
        self.process = subprocess.Popen([str(executable), "run", "-config", "stdin:"],
                                        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, cwd=executable.parent,
                                        creationflags=subprocess.CREATE_NO_WINDOW)
        self.route = Route(profile.approval, address, self.process.pid)
        try:
            try:
                job.assign(self.process)
            except OSError as exc:
                raise CoreStartError("job") from exc
            with self.process.stdin:
                self.process.stdin.write(json.dumps(config).encode())
        except BaseException:
            self.close()
            raise

    def listening(self):
        return self.process.poll() is None and any(
            row.state == 2 and row.pid == self.route.pid and local_side(row) == self.route.upstream
            for row in tcp_table())

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=3)


TLS = ssl.create_default_context()


class HealthConnection(http.client.HTTPSConnection):
    def __init__(self, route, destination):
        super().__init__(*route.upstream, timeout=4, context=TLS)
        self.owner = route.pid
        self._create_connection = self.connect_verified
        self.set_tunnel(destination, 443)

    def connect_verified(self, address, timeout, source_address):
        connection = socket.create_connection(address, timeout, source_address)
        if peer_owner(connection) != self.owner:
            connection.close()
            raise Closed("Unexpected probe process")
        return connection


def measure(core):
    try:
        for _ in range(9):
            if core.process.poll() is not None:
                return Probe(issue="core")
            if core.listening():
                break
            time.sleep(.12)
        else:
            return Probe(issue="listener")
    except (OSError, Closed, http.client.HTTPException):
        return Probe(issue="listener")
    issue = "network"
    for host in PROBE_HOSTS:
        start = time.monotonic()
        connection = HealthConnection(core.route, host)
        try:
            # Verify the relay and TLS path without depending on the test site's HTTP response.
            connection.connect()
            return Probe(round((time.monotonic() - start) * 1000))
        except ssl.SSLCertVerificationError:
            issue = "tls"
        except TimeoutError:
            if issue != "tls":
                issue = "timeout"
        except (OSError, Closed, http.client.HTTPException):
            pass
        finally:
            connection.close()
    return Probe(issue=issue)


def preferred(healthy, priority):
    if priority in healthy:
        return priority
    return min(healthy, key=lambda key: (healthy[key], key), default=None)


class AutomaticGate:
    def __init__(self):
        self.lock = threading.Lock()
        self.route = None
        self.cores = {}
        self.measured = {}

    def checked(self):
        with self.lock:
            if PURGING.exists():
                raise Closed("Claude data is being cleared")
            route = self.route
            if not route or self.cores[route.profile].process.poll() is not None:
                raise Closed("No verified VPN route")
            try:
                if route.profile not in {tuple(item) for item in read_json(PREFS)["approved"]}:
                    raise Closed("VPN profile is no longer approved")
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise Closed("Cannot verify VPN preferences") from error
            return route

    def monitor(self, job, pool):
        due = {}
        with self.lock:
            entries = profile_routes(ROOT)
            approved, priority = preferences([profile for profile, _ in entries]) if PREFS.exists() else (set(), None)
            wanted = {profile.approval: (profile, data) for profile, data in entries
                      if profile.approval in approved and profile.node is not None}
            for key in list(self.cores):
                core = self.cores[key]
                if key not in wanted or core.process.poll() is not None:
                    if self.route == core.route:
                        self.route = None
                    self.cores.pop(key).close()
                    if key not in wanted:
                        self.measured.pop(key, None)
                    elif key in self.measured:
                        _, sampled = self.measured[key]
                        self.measured[key] = (Probe(issue="core"), sampled)
            now = time.monotonic()
            self.measured = {key: result for key, result in self.measured.items() if key in wanted}
            for key, (profile, data) in wanted.items():
                last = self.measured.get(key, (Probe(), 0))[1]
                if now - last < INTERVAL:
                    continue
                self.measured.setdefault(key, (Probe(issue="pending"), now))
                try:
                    if key not in self.cores:
                        self.cores[key] = Core(job, ROOT, profile, data)
                    due[pool.submit(measure, self.cores[key])] = key
                except CoreStartError:
                    self.measured[key] = (Probe(issue="job"), now)
                except OSError:
                    self.measured[key] = (Probe(issue="core"), now)
                except (ValueError, KeyError, TypeError):
                    self.measured[key] = (Probe(issue="config"), now)
            self.publish(priority, approved)
        for result in as_completed(due):
            try:
                observation = result.result()
            except (OSError, Closed, ValueError):
                observation = Probe(issue="network")
            with self.lock:
                self.measured[due[result]] = (observation, time.monotonic())
                self.publish(priority, approved)

    def publish(self, priority, approved):
        fresh = {key: probe for key, (probe, sampled) in self.measured.items()
                 if time.monotonic() - sampled < INTERVAL + 8}
        healthy = {key: probe.delay for key, probe in fresh.items()
                   if key in self.cores and self.cores[key].process.poll() is None and probe.delay is not None}
        chosen = preferred(healthy, priority)
        self.route = self.cores[chosen].route if chosen else None
        write_json(STATUS, {"time": time.time(), "active": chosen[0] if chosen else None,
                            "delay": {key[0]: delay for key, delay in healthy.items()},
                            "issues": {key[0]: probe.issue for key, probe in fresh.items() if probe.issue},
                            "selected": len(approved), "loaded": len(self.measured)})


def run():
    gate = AutomaticGate()
    job = Job()
    servers = []
    try:
        for address, predicate in (
            (LISTENER, None),
            (desktop.ADDRESS, lambda source, data: wfp.status() and desktop.accept(source, data)),
        ):
            server = Server(gate, address, predicate)
            servers.append(server)
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .2}, daemon=True).start()
        threading.Thread(target=desktop.watch_launches, args=(PURGING,), daemon=True).start()
        with ThreadPoolExecutor(max_workers=8) as pool:
            while True:
                try:
                    gate.monitor(job, pool)
                except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                    with gate.lock:
                        gate.route = None
                    write_json(STATUS, {"time": time.time(), "active": None, "delay": {}, "config_error": True})
                time.sleep(.75)
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        job.close()
