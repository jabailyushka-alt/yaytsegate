"""Claude Desktop activation through its verified local-only endpoint."""
from i18n import tr
import ctypes as c
from ctypes import wintypes as w
import os
import time
from uuid import UUID
import winreg

import psutil

from gate import Closed, allowed_request, peer_owner

FAMILY = "Claude_pzs8sxrjxfjjc"
AUMID = FAMILY + "!Claude"
ADDRESS = ("127.0.0.1", 10884)
SERVICE_DOMAINS = ("claude.ai", "claude.com", "anthropic.com", "claudeusercontent.com")
PROXY_ARG = f"--proxy-server=http://{ADDRESS[0]}:{ADDRESS[1]}"


class Guid(c.Structure):
    _fields_ = [("bytes", c.c_ubyte * 16)]

    @classmethod
    def parse(cls, value):
        return cls.from_buffer_copy(UUID(value).bytes_le)


kernel = c.WinDLL("kernel32", use_last_error=True)
kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
kernel.OpenProcess.restype = w.HANDLE
kernel.CloseHandle.argtypes = [w.HANDLE]
kernel.GetPackageFamilyName.argtypes = [w.HANDLE, c.POINTER(w.DWORD), w.LPWSTR]


def is_claude(pid):
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        family = c.create_unicode_buffer(128)
        length = w.DWORD(len(family))
        return kernel.GetPackageFamilyName(handle, c.byref(length), family) == 0 and family.value == FAMILY
    finally:
        kernel.CloseHandle(handle)


def accept(source, data):
    return allowed_request(data, SERVICE_DOMAINS) and is_claude(peer_owner(source))


def processes():
    owner = psutil.Process().username().casefold()
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").lower() == "claude.exe" and is_claude(process.pid):
            try:
                if process.username().casefold() == owner:
                    yield process
            except psutil.Error:
                continue


def package_processes():
    """Include helper executables that have the exact Claude package identity."""
    owner = psutil.Process().username().casefold()
    for process in psutil.process_iter(["username"]):
        if (process.info["username"] or "").casefold() == owner and is_claude(process.pid):
            yield process


def mixed_instances():
    for process in processes():
        try:
            args = process.cmdline()
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            return True
        if not any(arg.startswith("--type=") for arg in args) and PROXY_ARG not in args:
            return True
    return False


def ordinary_launch():
    ordinary = []
    for process in processes():
        try:
            args = process.cmdline()
            if any(argument.startswith("--type=") for argument in args):
                continue
            if PROXY_ARG in args:
                return None
            ordinary.append((process.create_time(), process.pid))
        except psutil.Error:
            continue
    return min(ordinary, default=None)


def watch_launches(paused):
    import wfp

    previous = None
    attempted = None
    next_attempt = 0.0
    while True:
        time.sleep(.4)
        try:
            if paused.exists():
                previous = None
                continue
            candidate = ordinary_launch()
            if (candidate and candidate == previous and candidate != attempted and
                    time.monotonic() >= next_attempt and wfp.status() and not paused.exists()):
                attempted = candidate
                next_attempt = time.monotonic() + 5
                if ordinary_launch() == candidate:
                    restart()
            previous = candidate
        except (OSError, Closed, psutil.Error):
            previous = None


def package_sid():
    key_path = (r"Software\Classes\Local Settings\Software\Microsoft\Windows"
                r"\CurrentVersion\AppContainer\Mappings")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            for index in range(winreg.QueryInfoKey(key)[0]):
                name = winreg.EnumKey(key, index)
                try:
                    with winreg.OpenKey(key, name) as mapping:
                        moniker = winreg.QueryValueEx(mapping, "Moniker")[0]
                except FileNotFoundError:
                    continue
                if moniker.casefold() == FAMILY.casefold():
                    return name
    except FileNotFoundError:
        pass
    return installed_package_sid()


def installed_package_sid():
    enumerate_packages = kernel.GetPackagesByPackageFamily
    enumerate_packages.argtypes = [w.LPCWSTR, c.POINTER(w.DWORD), c.c_void_p, c.POINTER(w.DWORD), c.c_void_p]
    count, length = w.DWORD(), w.DWORD()
    if enumerate_packages(FAMILY, c.byref(count), None, c.byref(length), None) != 122 or not count.value:
        raise Closed(tr("Windows не нашла установленный пакет Claude Desktop.", "Windows could not find an installed Claude Desktop package."))
    derive = c.WinDLL("userenv").DeriveAppContainerSidFromAppContainerName
    derive.argtypes = [w.LPCWSTR, c.POINTER(c.c_void_p)]
    sid = c.c_void_p()
    if derive(FAMILY, c.byref(sid)) != 0:
        raise Closed(tr("Windows не определила идентификатор Claude Desktop.", "Windows could not identify the Claude Desktop package."))
    security = c.WinDLL("advapi32")
    convert = security.ConvertSidToStringSidW
    convert.argtypes = [c.c_void_p, c.POINTER(w.LPWSTR)]
    text = w.LPWSTR()
    try:
        if not convert(sid, c.byref(text)):
            raise Closed(tr("Не удалось прочитать идентификатор Claude Desktop.", "Could not read the Claude Desktop package ID."))
        return text.value
    finally:
        security.FreeSid.argtypes = [c.c_void_p]
        security.FreeSid.restype = c.c_void_p
        security.FreeSid(sid)
        if text:
            kernel.LocalFree.argtypes = [c.c_void_p]
            kernel.LocalFree.restype = c.c_void_p
            kernel.LocalFree(c.cast(text, c.c_void_p))


def main_process(process):
    try:
        return not any(arg.startswith("--type=") for arg in process.cmdline())
    except psutil.Error:
        return False


def has_legacy_proxy(process):
    try:
        return PROXY_ARG in process.cmdline()
    except psutil.Error:
        return False


def restart(args=None):
    # Only the package identity is eligible for termination.
    running = list(processes())
    for process in running:
        try:
            process.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(running, timeout=3)
    if alive:
        raise Closed(tr("Windows не завершила все процессы Claude Desktop.", "Windows could not close every Claude Desktop process."))
    return activate(args)


def activate(args=None):
    if args is None:
        args = f"--proxy-server=http://{ADDRESS[0]}:{ADDRESS[1]} --proxy-bypass-list=<-loopback>"
    ole = c.OleDLL("ole32")
    instance = c.c_void_p()
    clsid = Guid.parse("45ba127d-10a8-46ea-8ab7-56ea9078943c")
    iid = Guid.parse("2e941141-7f97-4756-ba1d-9decde894a3d")
    ole.CoInitializeEx(None, 2)
    try:
        ole.CoCreateInstance(c.byref(clsid), None, 4, c.byref(iid), c.byref(instance))
        table = c.cast(instance, c.POINTER(c.POINTER(c.c_void_p))).contents
        invoke = c.WINFUNCTYPE(w.LONG, c.c_void_p, w.LPCWSTR, w.LPCWSTR, w.DWORD, c.POINTER(w.DWORD))(table[3])
        release = c.WINFUNCTYPE(w.ULONG, c.c_void_p)(table[2])
        try:
            pid = w.DWORD()
            result = invoke(instance, AUMID, args, 0, c.byref(pid))
            if result < 0:
                code = f"0x{result & 0xffffffff:08X}"
                raise OSError(tr(f"Ошибка запуска Claude Desktop {code}.", f"Could not start Claude Desktop ({code})."))
            return pid.value
        finally:
            release(instance)
    finally:
        ole.CoUninitialize()


def elevate(script, action):
    import sys
    api = c.WinDLL("shell32").ShellExecuteW
    api.argtypes = [w.HWND, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, c.c_int]
    api.restype = c.c_void_p
    command = action if getattr(sys, "frozen", False) else f'"{script}" {action}'
    code = api(None, "runas", sys.executable, command, os.path.dirname(script), 1)
    if not code or code <= 32:
        raise OSError(tr("Windows не подтвердила изменение правил Claude Desktop.", "Windows did not confirm the rule changes for Claude Desktop."))
