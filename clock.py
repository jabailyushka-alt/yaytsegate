"""The computer's time zone, matched to the VPN country on request and put back afterwards.

Sites compare the browser's clock with the country of the address; a mismatch shows a VPN user.
Changing the zone needs no administrator rights on Windows ("Change the time zone" belongs to Users).
The zone the user had is kept, so one button returns it.
While the zone is shifted, Windows shows a second clock «Моё время» with the user's own zone (hover or
click the taskbar clock), so the real local time is never lost. Windows' main taskbar clock always
follows the system zone; it cannot be kept apart from what apps and sites see.
"""
import winreg as reg
import ctypes
import subprocess

import privacy_guard

NO_WINDOW = 0x08000000


def windows_zone(iana):
    """Windows' name for an IANA zone ("Europe/Berlin" -> "W. Europe Standard Time"), or None.
    Uses the ICU that ships with Windows 10 1903 and later."""
    if not iana:
        return None
    try:
        icu = ctypes.WinDLL("icu.dll")
        function = icu.ucal_getWindowsTimeZoneID
    except (OSError, AttributeError):
        return None
    function.restype = ctypes.c_int32
    function.argtypes = (ctypes.c_wchar_p, ctypes.c_int32, ctypes.c_wchar_p, ctypes.c_int32,
                         ctypes.POINTER(ctypes.c_int))
    buffer = ctypes.create_unicode_buffer(128)
    status = ctypes.c_int(0)
    length = function(iana, len(iana), buffer, len(buffer), ctypes.byref(status))
    if status.value > 0 or length <= 0:
        return None
    return buffer.value[:length]


def _tzutil(*args):
    result = subprocess.run(["tzutil", *args], capture_output=True, text=True, timeout=15,
                            creationflags=NO_WINDOW)
    if result.returncode:
        raise OSError((result.stdout or result.stderr or "tzutil").strip())
    return result.stdout.strip()


def current():
    return _tzutil("/g")


def match(iana):
    """Switch to the VPN country's zone; the first switch remembers the user's own zone."""
    target = windows_zone(iana)
    if not target:
        raise OSError("Unknown time zone: " + str(iana))
    before = current()
    if before == target:
        return target
    if not privacy_guard.settings().get("zone_backup"):
        privacy_guard.update(zone_backup=before)
    _tzutil("/s", target)
    try:
        show_own(privacy_guard.settings().get("zone_backup") or before)
    except OSError:
        pass
    return target


CLOCKS = r"Control Panel\TimeDate\AdditionalClocks"


def _clock_slot(root):
    """Our slot, or the first one the user does not use."""
    used = privacy_guard.settings().get("zone_clock")
    if used in ("1", "2"):
        return used
    for slot in ("1", "2"):
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, root + "\\" + slot) as key:
                if reg.QueryValueEx(key, "Enable")[0]:
                    continue
        except OSError:
            pass
        return slot
    return None


def show_own(zone, root=CLOCKS):
    """A second taskbar clock with the user's own zone, named «Моё время»."""
    slot = _clock_slot(root)
    if not slot or not zone:
        return None
    with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, root + "\\" + slot, 0, reg.KEY_SET_VALUE) as key:
        reg.SetValueEx(key, "Enable", 0, reg.REG_DWORD, 1)
        reg.SetValueEx(key, "DisplayName", 0, reg.REG_SZ, "Моё время")
        reg.SetValueEx(key, "TzRegKeyName", 0, reg.REG_SZ, zone)
    privacy_guard.update(zone_clock=slot)
    return slot


def hide_own(root=CLOCKS):
    slot = privacy_guard.settings().get("zone_clock")
    if slot not in ("1", "2"):
        return
    try:
        reg.DeleteKey(reg.HKEY_CURRENT_USER, root + "\\" + slot)
    except OSError:
        pass
    privacy_guard.update(zone_clock="")


def restore():
    """Put the user's own zone back. Returns it, or None when nothing was changed."""
    zone = privacy_guard.settings().get("zone_backup")
    if not zone:
        return None
    _tzutil("/s", zone)
    privacy_guard.update(zone_backup="")
    hide_own()
    return zone


def changed():
    return bool(privacy_guard.settings().get("zone_backup"))
