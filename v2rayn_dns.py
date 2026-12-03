"""Set v2rayN's DNS for direct sites (only when the user presses the button).

The VPN is never stopped for this. v2rayN reads its settings when it starts and writes them back when it
exits, so a change made while it runs would be lost. While it runs the choice waits in dns-pending.json and
is written at the next moment v2rayN is not running: at Windows start, right before Yaytsegate starts it.
A copy of the old settings file is kept next to it.
"""
import json
from pathlib import Path
import shutil

import gate
from i18n import tr

CHOICES = (("1.1.1.1", "Cloudflare 1.1.1.1"), ("9.9.9.9", "Quad9 9.9.9.9"), ("8.8.8.8", "Google 8.8.8.8"))
PENDING = gate.ENV / "dns-pending.json"


def settings_file(root):
    return gate.configs(Path(root)) / "guiNConfig.json"


def running(exe):
    import psutil
    name = Path(exe).name.casefold()
    return any((process.info.get("name") or "").casefold() == name for process in psutil.process_iter(["name"]))


def write(exe, server):
    """Put `server` into v2rayN's settings file (v2rayN must not be running)."""
    import protection_status
    target = settings_file(Path(exe).parent)
    data = json.loads(target.read_bytes())
    dns = data.setdefault("SimpleDNSItem", {})
    if not isinstance(dns, dict):
        raise OSError(tr("Неизвестный формат настроек v2rayN.", "Unknown v2rayN settings format."))
    dns["DirectDNS"] = server
    if str(dns.get("BootstrapDNS") or "") in protection_status.CHINESE_DNS:
        dns["BootstrapDNS"] = server
    shutil.copy2(target, target.with_name(target.name + ".yg-backup"))
    temporary = target.with_suffix(".yg-tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(target)


def set_direct(exe, server, pending=None):
    """Returns "done" when written now, "waiting" when v2rayN runs and the change waits for its next start."""
    if server not in {value for value, _name in CHOICES}:
        raise ValueError(server)
    pending = Path(pending or PENDING)
    if running(exe):
        pending.parent.mkdir(parents=True, exist_ok=True)
        pending.write_text(json.dumps({"exe": str(exe), "server": server}), encoding="utf-8")
        return "waiting"
    write(exe, server)
    pending.unlink(missing_ok=True)
    return "done"


def waiting(pending=None):
    try:
        data = json.loads(Path(pending or PENDING).read_text(encoding="utf-8"))
        return data.get("server") if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def apply_pending(pending=None):
    """Called while v2rayN is not running (before Yaytsegate starts it)."""
    pending = Path(pending or PENDING)
    try:
        data = json.loads(pending.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    exe, server = data.get("exe"), data.get("server")
    if not exe or running(exe):
        return None
    write(exe, server)
    pending.unlink(missing_ok=True)
    return server
