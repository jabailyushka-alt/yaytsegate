"""Set v2rayN's DNS for direct sites (only when the user presses the button).

v2rayN writes its settings file when it exits, so it is stopped first, the file is changed, and v2rayN is
started again with its window hidden. A copy of the old file is kept next to it.
"""
import json
from pathlib import Path
import shutil
import subprocess
import time

import gate
from i18n import tr

CHOICES = (("1.1.1.1", "Cloudflare 1.1.1.1"), ("9.9.9.9", "Quad9 9.9.9.9"), ("8.8.8.8", "Google 8.8.8.8"))


def settings_file(root):
    return gate.configs(Path(root)) / "guiNConfig.json"


def set_direct(exe, server):
    """Stop v2rayN, put `server` as its DNS for direct sites, start it again hidden."""
    import psutil
    import client_autostart
    if server not in {value for value, _name in CHOICES}:
        raise ValueError(server)
    exe = Path(exe)
    target = settings_file(exe.parent)
    data = json.loads(target.read_bytes())
    running = []
    for process in psutil.process_iter(["name", "exe"]):
        if (process.info["name"] or "").casefold() == exe.name.casefold():
            running.append(process)
    for process in running:
        try:
            children = process.children(recursive=True)
            process.terminate()   # no chance to save: otherwise it writes its old settings over ours
            psutil.wait_procs([process], timeout=5)
            for child in children:
                if child.is_running():
                    child.terminate()
        except psutil.Error:
            pass
    data = json.loads(target.read_bytes())   # read again: the latest saved state
    dns = data.setdefault("SimpleDNSItem", {})
    if not isinstance(dns, dict):
        raise OSError(tr("Неизвестный формат настроек v2rayN.", "Unknown v2rayN settings format."))
    dns["DirectDNS"] = server
    import protection_status
    if str(dns.get("BootstrapDNS") or "") in protection_status.CHINESE_DNS:
        dns["BootstrapDNS"] = server
    shutil.copy2(target, target.with_name(target.name + ".yg-backup"))
    temporary = target.with_suffix(".yg-tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(target)
    if running:
        process = subprocess.Popen([str(exe)], cwd=str(exe.parent), close_fds=True,
                                   creationflags=subprocess.DETACHED_PROCESS)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if client_autostart.hide_windows({process.pid}):
                break
            time.sleep(.4)
    return server
