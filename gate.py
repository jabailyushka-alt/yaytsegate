"""Discover v2rayN and identify its running local proxy."""
import ctypes as ct
from ctypes import wintypes as wt
import os
from pathlib import Path
import socket
import struct

import psutil

from i18n import tr
import product

V2RAY_NAME = "v2rayN.exe"
ENV = product.data_dir()
V2RAY_PATH = ENV / "v2ray-path.txt"
COMMON_FOLDERS = ("Program Files/v2rayN", "Program Files (x86)/v2rayN", "Programs/v2rayN", "v2rayN",
                  "Soft/v2rayN", "Tools/v2rayN")


def candidates():
    try:
        yield Path(V2RAY_PATH.read_text(encoding="utf-8").strip())
    except OSError:
        pass
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").casefold() == V2RAY_NAME.casefold():
            try:
                yield Path(process.exe()).parent
            except psutil.Error:
                pass
    for folder in ("ProgramFiles", "LOCALAPPDATA", "ProgramFiles(x86)", "APPDATA"):
        if os.environ.get(folder):
            yield Path(os.environ[folder]) / "v2rayN"
    if os.environ.get("LOCALAPPDATA"):
        yield Path(os.environ["LOCALAPPDATA"]) / "Programs" / "v2rayN"
    for letter in "CDEFG":
        drive = Path(f"{letter}:/")
        if drive.exists():
            for relative in COMMON_FOLDERS:
                yield drive / relative


def find_v2ray():
    for root in candidates():
        if valid_v2ray(root):
            remember(root)
            return root
    return Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "v2rayN"


def remember(root):
    try:
        if V2RAY_PATH.is_file() and V2RAY_PATH.read_text(encoding="utf-8").strip() == str(root):
            return
        V2RAY_PATH.parent.mkdir(parents=True, exist_ok=True)
        V2RAY_PATH.write_text(str(root), encoding="utf-8")
    except OSError:
        pass


def valid_v2ray(root):
    try:
        return root.is_absolute() and all((root / name).is_file() for name in
                                         (V2RAY_NAME, "guiConfigs/guiNDB.db"))
    except OSError:
        return False


_root = None


def root():
    """The v2rayN folder, looked up again whenever the remembered one disappears."""
    global _root, ROOT
    if _root is None or not valid_v2ray(_root):
        _root = find_v2ray()
        ROOT = _root
    return _root


ROOT = root()


class Closed(Exception):
    pass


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


def connection_owner(peer, server):
    """Process id of a local TCP client connected from `peer` to our `server` address."""
    for row in tcp_table():
        if row.state == 5 and local_side(row) == peer and remote_side(row) == server:
            return row.pid
    return None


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
