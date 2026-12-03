"""Other network tools on this computer and how Yaytsegate should treat them.

"coexist" (the default) means Yaytsegate stays out of the tool's way: the apps it serves bypass
the strict gate and never get firewall rules, and the gate does not take the Windows system
proxy back while that tool holds it. "override" means Yaytsegate's own rules win.
"""
from dataclasses import dataclass
from pathlib import Path

import psutil

import automatic
import gate
from i18n import tr

PREFS = gate.ENV / "neighbors.json"
MODES = ("coexist", "override")


@dataclass(frozen=True)
class Tool:
    key: str
    name: str
    kind: str
    processes: tuple
    apps: tuple = ()
    uninstall: tuple = ()


TOOLS = (
    Tool("zapret", "Discord Fix / zapret", "dpi", ("winws.exe", "winws2.exe"),
         ("Discord.exe", "DiscordPTB.exe", "DiscordCanary.exe"), ("zapret", "discord fix")),
    Tool("goodbyedpi", "GoodbyeDPI", "dpi", ("goodbyedpi.exe",), (), ("goodbyedpi",)),
    Tool("byedpi", "ByeDPI", "proxy", ("ciadpi.exe", "byedpi.exe", "ByeDPIAndroid.exe")),
    Tool("warp", "Cloudflare WARP", "vpn", ("warp-svc.exe", "Cloudflare WARP.exe"), (), ("cloudflare warp",)),
    Tool("proxifier", "Proxifier", "redirector", ("Proxifier.exe",), (), ("proxifier",)),
    Tool("psiphon", "Psiphon", "proxy", ("psiphon3.exe", "psiphon.exe")),
    Tool("outline", "Outline", "vpn", ("Outline.exe", "OutlineService.exe"), (), ("outline",)),
    Tool("amnezia", "AmneziaVPN", "vpn", ("AmneziaVPN.exe", "AmneziaVPN-service.exe"), (), ("amneziavpn",)),
    Tool("wireguard", "WireGuard", "vpn", ("wireguard.exe",), (), ("wireguard",)),
    Tool("openvpn", "OpenVPN", "vpn", ("openvpn.exe", "openvpn-gui.exe", "openvpnserv.exe"), (), ("openvpn",)),
    Tool("radmin", "Radmin VPN", "lan", ("RvControlSvc.exe", "RadminVPN.exe"), (), ("radmin vpn",)),
    Tool("adguard", "AdGuard", "filter", ("Adguard.exe", "AdguardSvc.exe"), (), ("adguard",)),
    Tool("tor", "Tor", "proxy", ("tor.exe",)),
    Tool("fiddler", "Fiddler", "proxy", ("Fiddler.exe", "Fiddler Everywhere.exe"), (), ("fiddler",)),
    Tool("lantern", "Lantern", "proxy", ("lantern.exe",), (), ("lantern",)),
)
KINDS = {
    "dpi": ("обход блокировок на уровне пакетов", "packet-level unblocking"),
    "proxy": ("локальный прокси", "local proxy"),
    "vpn": ("VPN-адаптер", "VPN adapter"),
    "redirector": ("перенаправляет трафик программ", "redirects app traffic"),
    "lan": ("виртуальная локальная сеть", "virtual LAN"),
    "filter": ("фильтр трафика", "traffic filter"),
}


@dataclass
class Found:
    key: str
    name: str
    kind: str
    running: bool
    apps: tuple
    pids: frozenset = frozenset()

    def describe(self):
        state = tr("работает", "running") if self.running else tr("установлен", "installed")
        return f"{tr(*KINDS.get(self.kind, ('сеть', 'network')))} · {state}"


def preferences():
    try:
        data = automatic.read_json(PREFS)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(**changes):
    data = preferences()
    data.update(changes)
    automatic.write_json(PREFS, data)


def scanning():
    return preferences().get("scan", True) is not False


def mode(key):
    value = preferences().get("modes", {}).get(key)
    return value if value in MODES else "coexist"


def set_mode(key, value):
    if value not in MODES:
        raise ValueError(value)
    modes = dict(preferences().get("modes", {}))
    modes[key] = value
    save(modes=modes)


def custom_bypass():
    apps = preferences().get("bypass", [])
    return [item for item in apps if isinstance(item, str)] if isinstance(apps, list) else []


def scan():
    if not scanning():
        return []
    by_process = {name.casefold(): tool for tool in TOOLS for name in tool.processes}
    running = {}
    for process in psutil.process_iter(["name"]):
        tool = by_process.get((process.info.get("name") or "").casefold())
        if tool:
            running.setdefault(tool.key, set()).add(process.pid)
    from clients import uninstall_entries
    names = [entry["DisplayName"].casefold() for entry in uninstall_entries()]
    found = []
    for tool in TOOLS:
        installed = any(word in name for word in tool.uninstall for name in names)
        if tool.key in running or installed:
            found.append(Found(tool.key, tool.name, tool.kind, tool.key in running, tool.apps,
                               frozenset(running.get(tool.key, ()))))
    return found


def bypass_apps(found=None):
    """Executable names whose traffic goes straight out, untouched by the gate or the firewall."""
    names = {Path(item).name.casefold() for item in custom_bypass()}
    for item in scan() if found is None else found:
        if mode(item.key) == "coexist":
            names |= {app.casefold() for app in item.apps}
    return names


def unseen(found):
    seen = set(preferences().get("seen", []))
    return [item for item in found if item.key not in seen]


def mark_seen(found):
    seen = set(preferences().get("seen", [])) | {item.key for item in found}
    save(seen=sorted(seen))


def owner_tool(pid, found):
    """The detected tool that owns a process (used to decide who holds the system proxy)."""
    for item in found:
        if pid in item.pids:
            return item
    try:
        name = psutil.Process(pid).name().casefold()
    except psutil.Error:
        return None
    return next((item for item in found if any(name == p.casefold() for tool in TOOLS
                                               if tool.key == item.key for p in tool.processes)), None)

