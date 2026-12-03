"""Start the user's VPN client together with Windows, in the background.

Yaytsegate's background part starts with Windows anyway: it starts the client and hides its window, so only
the tray icon appears. The client's own Run entries are taken out (they would open its window).
Its settings are never touched.
"""
import json
import os
import subprocess
import time
from pathlib import Path
import winreg as reg

from browser_setup import exe_from_command

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
VALUE = "Yaytsegate VPN client"


def _state_file():
    import gate
    return gate.ENV / "client-start.json"


def quiet_exe(state=None):
    try:
        data = json.loads(Path(state or _state_file()).read_text(encoding="utf-8"))
        return data.get("exe") if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def same(a, b):
    try:
        return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))
    except OSError:
        return False


def entries(exe, root=RUN):
    """Names of Run values that start this program, ours or the client's own."""
    found = []
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, root) as key:
            index = 0
            while True:
                try:
                    name, command, _kind = reg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                if isinstance(command, str) and same(exe_from_command(command), exe):
                    found.append(name)
    except OSError:
        pass
    return found


def switched_off(name, root=APPROVED):
    """Task Manager's "Disable" keeps the Run value and marks it here with an odd first byte."""
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, root) as key:
            data = reg.QueryValueEx(key, name)[0]
        return isinstance(data, bytes) and bool(data) and data[0] % 2 == 1
    except OSError:
        return False


def enabled(exe, root=RUN, approved=APPROVED, state=None):
    if not exe:
        return False
    quiet = quiet_exe(state)
    if quiet and same(quiet, exe):
        return True
    return any(not switched_off(name, approved) for name in entries(exe, root))


def set_enabled(exe, on, root=RUN, approved=APPROVED, state=None):
    if not exe or not Path(exe).is_file():
        raise OSError("The VPN client was not found.")
    state = Path(state or _state_file())
    names = entries(exe, root)
    if names:   # a Run entry opens the client's window: the background part starts it hidden instead
        with reg.OpenKey(reg.HKEY_CURRENT_USER, root, 0, reg.KEY_SET_VALUE) as key:
            for name in names:
                reg.DeleteValue(key, name)
    if on:
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"exe": str(Path(exe))}), encoding="utf-8")
    else:
        state.unlink(missing_ok=True)


def migrate():
    """Earlier versions wrote a Run entry that opened the client's window: switch it to the quiet start."""
    if quiet_exe():
        return
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN) as key:
            command = reg.QueryValueEx(key, VALUE)[0]
    except OSError:
        return
    exe = exe_from_command(command)
    if exe and Path(exe).is_file():
        set_enabled(str(exe), True)


def uptime():
    import ctypes
    ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_uint64
    return ctypes.windll.kernel32.GetTickCount64() / 1000


def pids_of(exe):
    import psutil
    name = Path(exe).name.casefold()
    return {process.pid for process in psutil.process_iter(["name"]) if (process.info.get("name") or "").casefold() == name}


def hide_windows(pids):
    """Hide the visible top-level windows of these processes (the tray icon stays). Returns how many."""
    import ctypes
    from ctypes import wintypes
    if not pids:
        return 0
    user32 = ctypes.windll.user32
    hidden = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _param):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0                 and not user32.GetWindow(hwnd, 4):   # GW_OWNER: only main windows, not dialogs
            user32.ShowWindow(hwnd, 0)   # SW_HIDE
            hidden.append(hwnd)
        return True
    user32.EnumWindows(visit, 0)
    return len(hidden)


def start_quietly(log=None):
    """At Windows start: launch the client if needed and keep its window hidden for a minute and a half."""
    migrate()
    exe = quiet_exe()
    if not exe or not Path(exe).is_file() or uptime() > 600:
        return
    pids = pids_of(exe)   # one look at the process list; then only window checks, which cost almost nothing
    if not pids:
        try:   # a DNS chosen while the VPN ran is written now, before the VPN app starts
            import v2rayn_dns
            server = v2rayn_dns.apply_pending()
            if server and log:
                log(f"dns set to {server}")
        except Exception as error:
            if log:
                log(f"dns: {error}")
        pids = {subprocess.Popen([exe], cwd=str(Path(exe).parent), close_fds=True,
                                 creationflags=subprocess.DETACHED_PROCESS).pid}
    deadline = time.monotonic() + 60
    total, quiet_until = 0, None
    while time.monotonic() < deadline:
        hidden = hide_windows(pids)
        total += hidden
        if hidden:
            quiet_until = time.monotonic() + 8   # the window may come back once while the app finishes starting
        if quiet_until and time.monotonic() > quiet_until:
            break
        time.sleep(.4)
        if not total and time.monotonic() > deadline - 50:
            pids |= pids_of(exe)   # an app that restarts itself under a new process
    if log:
        log(f"client started hidden, windows hidden: {total}")
