"""Gate sites open with the VPN country's time zone, the rest of the computer keeps the user's own.

Windows browsers ignore the TZ variable, so Yaytsegate starts the site's Chromium browser itself and
keeps a DevTools pipe to it (no network port): every tab, frame and worker of that browser gets the
VPN country's zone before its page runs. The browser uses a profile of its own (a site's own profile
when the rule has one), because a browser that is already open cannot be taken over.
Firefox-like browsers are left as they are (their private profiles already report UTC, like Tor).
"""
import json
import msvcrt
import os
from pathlib import Path
import subprocess
import sys
import time

import gate
import site_profiles

ZONE_FILE = gate.ENV / "vpn-zone.txt"
RUNNING = gate.ENV / "zone-browsers.json"
FRESH = 20 * 60


def remember_zone(iana):
    """The background check writes the VPN zone while it differs from the computer's."""
    try:
        if iana:
            ZONE_FILE.write_text(iana, encoding="utf-8")
        else:
            ZONE_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def wanted():
    try:
        if time.time() - ZONE_FILE.stat().st_mtime > FRESH:
            return None
        return ZONE_FILE.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def supported(browser):
    return bool(browser) and not site_profiles.firefox_like(browser) and Path(browser).name.casefold() != "firefox.exe"


def profile(browser, rule):
    if getattr(rule, "isolated", False):
        return site_profiles.folder(rule)
    return site_profiles.ROOT / ("zone-" + Path(browser).stem.casefold())


def flags(rule):
    command = site_profiles.command("browser", "url", rule) if getattr(rule, "isolated", False) else []
    extra = [item for item in command[1:-1] if not item.startswith("--user-data-dir=")]
    return extra or ["--no-first-run", "--no-default-browser-check"]


def launch(browser, url, rule, iana):
    """Open `url` in the zoned browser: a new controlled browser, or a new tab of the running one."""
    place = profile(browser, rule)
    place.mkdir(parents=True, exist_ok=True)
    if _running(place):
        subprocess.Popen([browser, f"--user-data-dir={place}", url], close_fds=True)
        return
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command.append(str(Path(__file__).with_name("settings_app.py").resolve()))
    job = json.dumps({"browser": str(browser), "profile": str(place), "flags": flags(rule), "url": url, "zone": iana})
    subprocess.Popen([*command, "--zone-browser", job], close_fds=True, creationflags=0x08000000)


def _registry():
    try:
        data = json.loads(RUNNING.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data):
    try:
        RUNNING.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def _alive(pid):
    import psutil
    try:
        return psutil.pid_exists(int(pid))
    except (TypeError, ValueError):
        return False


def _running(place):
    data = _registry()
    return any(entry == str(place) and _alive(pid) for pid, entry in data.items())


def controlled(pid):
    """True when `pid` is a zoned browser or one of its helper processes (the gate asks this)."""
    import psutil
    data = {int(key) for key, _place in _registry().items() if _alive(key)}
    if not data:
        return False
    try:
        process = psutil.Process(pid)
        for _ in range(4):
            if process is None:
                return False
            if process.pid in data:
                return True
            process = process.parent()
    except psutil.Error:
        return False
    return False


def control(job):
    """Run the browser and keep every target on the VPN zone until the browser closes."""
    data = json.loads(job)
    zone, url = data["zone"], data["url"]
    browser_in, our_out = os.pipe()     # we write, the browser reads
    our_in, browser_out = os.pipe()     # the browser writes, we read
    handles = [msvcrt.get_osfhandle(browser_in), msvcrt.get_osfhandle(browser_out)]
    for handle in handles:
        os.set_handle_inheritable(handle, True)
    info = subprocess.STARTUPINFO()
    info.lpAttributeList = {"handle_list": handles}
    process = subprocess.Popen([data["browser"], f"--user-data-dir={data['profile']}", *data["flags"],
                                "--remote-debugging-pipe", f"--remote-debugging-io-pipes={handles[0]},{handles[1]}"],
                               startupinfo=info, close_fds=True)
    os.close(browser_in)
    os.close(browser_out)
    registry = _registry()
    registry = {pid: place for pid, place in registry.items() if _alive(pid)}
    registry[str(process.pid)] = data["profile"]
    _save(registry)
    writer, reader = os.fdopen(our_out, "wb", 0), os.fdopen(our_in, "rb", 0)
    counter = [0]

    def send(method, params=None, session=None):
        counter[0] += 1
        message = {"id": counter[0], "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        writer.write(json.dumps(message).encode() + b"\0")

    attach = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}
    send("Target.setAutoAttach", attach)
    opened, buffer = False, b""
    try:
        while True:
            while b"\0" not in buffer:
                chunk = reader.read(65536)
                if not chunk:
                    return
                buffer += chunk
            raw, buffer = buffer.split(b"\0", 1)
            message = json.loads(raw)
            if message.get("method") != "Target.attachedToTarget":
                continue
            params = message["params"]
            session, kind = params["sessionId"], params["targetInfo"].get("type")
            send("Emulation.setTimezoneOverride", {"timezoneId": zone}, session)
            send("Target.setAutoAttach", attach, session)
            send("Runtime.runIfWaitingForDebugger", None, session)
            if kind == "page" and not opened:
                opened = True
                send("Page.navigate", {"url": url}, session)
    except (OSError, ValueError, KeyError):
        return
    finally:
        registry = _registry()
        registry.pop(str(process.pid), None)
        _save(registry)
