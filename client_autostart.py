"""Start the user's VPN client together with Windows, through the per-user Run key."""
import os
from pathlib import Path
import winreg as reg

from browser_setup import exe_from_command

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
VALUE = "Yaytsegate VPN client"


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


def enabled(exe, root=RUN, approved=APPROVED):
    return bool(exe) and any(not switched_off(name, approved) for name in entries(exe, root))


def set_enabled(exe, on, root=RUN, approved=APPROVED):
    if not exe or not Path(exe).is_file():
        raise OSError("The VPN client was not found.")
    names = entries(exe, root)
    if on:
        with reg.CreateKey(reg.HKEY_CURRENT_USER, root) as key:
            if not names:
                reg.SetValueEx(key, VALUE, 0, reg.REG_SZ, f'"{Path(exe)}"')
                names = [VALUE]
        for name in names:  # lift a "Disable" from Task Manager
            try:
                with reg.OpenKey(reg.HKEY_CURRENT_USER, approved, 0, reg.KEY_SET_VALUE) as key:
                    reg.DeleteValue(key, name)
            except OSError:
                pass
        return
    with reg.OpenKey(reg.HKEY_CURRENT_USER, root, 0, reg.KEY_SET_VALUE) as key:
        for name in names:
            reg.DeleteValue(key, name)
