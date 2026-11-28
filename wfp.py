"""A persistent, reversible Windows Filtering Platform policy for one package."""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
from uuid import uuid4

from desktop import ADDRESS, Guid, package_sid

SUBLAYER = "312148bb-60c1-4f38-86c6-ff55a9f582fa"
KEYS = [f"8bb706a7-bbc5-4c01-ab10-1ae7513a65{index:02x}" for index in range(4)]
CONNECT4 = "c38d57d1-05a7-4c33-904f-7fbceee60e82"
CONNECT6 = "4a72393b-319f-44bc-84c3-ba54dcb3b6b4"
PACKAGE = "71bc78fa-f17c-4997-a602-6abb261f351c"
APP = "d78e1e87-8644-4ea5-9437-d809ecefc971"
REMOTE = "b235ae9a-1d64-49b8-a44c-5ff3d9095045"
PORT = "c35a604d-d22b-4e1a-91b4-68f674ee674b"
PROTOCOL = "3971ef2b-623e-4f9a-8cb1-6e79b806b9a7"
NOT_FOUND = {0x80320003, 0x80320007}


class Display(c.Structure):
    _fields_ = [("name", w.LPWSTR), ("description", w.LPWSTR)]


class Blob(c.Structure):
    _fields_ = [("size", w.DWORD), ("data", c.c_void_p)]


class Sublayer(c.Structure):
    _fields_ = [("key", Guid), ("display", Display), ("flags", w.DWORD), ("provider", c.c_void_p),
                ("data", Blob), ("weight", w.WORD)]


class Value(c.Structure):
    # The union is pointer-sized. Numeric values occupy its low bytes on Windows.
    _fields_ = [("type", c.c_int), ("value", c.c_void_p)]


class Condition(c.Structure):
    _fields_ = [("field", Guid), ("match", c.c_int), ("value", Value)]


class Action(c.Structure):
    _fields_ = [("type", w.DWORD), ("key", Guid)]


class Context(c.Union):
    _fields_ = [("raw", c.c_uint64), ("key", Guid)]


class Filter(c.Structure):
    _fields_ = [("key", Guid), ("display", Display), ("flags", w.DWORD),
                ("provider", c.c_void_p), ("data", Blob), ("layer", Guid), ("sublayer", Guid),
                ("weight", Value), ("count", w.DWORD), ("conditions", c.POINTER(Condition)),
                ("action", Action), ("context", Context), ("reserved", c.c_void_p),
                ("id", c.c_uint64), ("effective", Value)]


api = c.WinDLL("fwpuclnt")
for name, types in {
    "FwpmEngineOpen0": [w.LPCWSTR, w.DWORD, c.c_void_p, c.c_void_p, c.POINTER(w.HANDLE)],
    "FwpmEngineClose0": [w.HANDLE],
    "FwpmTransactionBegin0": [w.HANDLE, w.DWORD],
    "FwpmTransactionCommit0": [w.HANDLE],
    "FwpmTransactionAbort0": [w.HANDLE],
    "FwpmSubLayerAdd0": [w.HANDLE, c.POINTER(Sublayer), c.c_void_p],
    "FwpmSubLayerDeleteByKey0": [w.HANDLE, c.POINTER(Guid)],
    "FwpmFilterAdd0": [w.HANDLE, c.POINTER(Filter), c.c_void_p, c.c_void_p],
    "FwpmFilterDeleteByKey0": [w.HANDLE, c.POINTER(Guid)],
    "FwpmFilterGetByKey0": [w.HANDLE, c.POINTER(Guid), c.POINTER(c.c_void_p)],
    "FwpmGetAppIdFromFileName0": [w.LPCWSTR, c.POINTER(c.c_void_p)],
    "FwpmFreeMemory0": [c.POINTER(c.c_void_p)],
}.items():
    function = getattr(api, name)
    function.argtypes = types
    function.restype = None if name == "FwpmFreeMemory0" else w.DWORD


def check(code, operation, ignored=()):
    if code and code not in ignored:
        raise OSError(f"{operation} (0x{code:08X})")


@contextmanager
def engine():
    handle = w.HANDLE()
    check(api.FwpmEngineOpen0(None, 10, None, None, c.byref(handle)), "Windows Filtering Platform")
    try:
        yield handle
    finally:
        api.FwpmEngineClose0(handle)


@contextmanager
def transaction(handle):
    check(api.FwpmTransactionBegin0(handle, 0), "Начало изменения сетевых правил")
    try:
        yield
        check(api.FwpmTransactionCommit0(handle), "Сохранение сетевых правил")
    except BaseException:
        api.FwpmTransactionAbort0(handle)
        raise


def remove(handle, sublayer, keys):
    for key in keys:
        check(api.FwpmFilterDeleteByKey0(handle, c.byref(Guid.parse(key))), "Удаление правила", NOT_FOUND)
    check(api.FwpmSubLayerDeleteByKey0(handle, c.byref(Guid.parse(sublayer))), "Удаление группы правил", NOT_FOUND)


@contextmanager
def security_descriptor():
    # Elevated administrators and the system manage the rule. Other users can read its status.
    convert = c.WinDLL("advapi32", use_last_error=True).ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [w.LPCWSTR, w.DWORD, c.POINTER(c.c_void_p), c.c_void_p]
    descriptor = c.c_void_p()
    if not convert("D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;0x00000080;;;AU)", 1, c.byref(descriptor), None):
        raise c.WinError(c.get_last_error())
    try:
        yield descriptor
    finally:
        release_local(descriptor)


def release_local(pointer):
    free = c.WinDLL("kernel32").LocalFree
    free.argtypes = [c.c_void_p]
    free.restype = c.c_void_p
    free(pointer)


def install(handle, sublayer, keys, identity, persistent, security=None):
    label = "Claude Gate" if persistent else "Claude Gate diagnostic"
    layer = Sublayer(Guid.parse(sublayer), Display(label, None), int(persistent), None, Blob(), 0xFFFE)
    check(api.FwpmSubLayerAdd0(handle, c.byref(layer), None), "Добавление группы правил")
    disallowed = [
        (CONNECT4, Condition(Guid.parse(REMOTE), 10, Value(3, 0x7F000001))),
        (CONNECT4, Condition(Guid.parse(PORT), 10, Value(2, ADDRESS[1]))),
        (CONNECT4, Condition(Guid.parse(PROTOCOL), 10, Value(1, 6))),
        (CONNECT6, None),
    ]
    for key, (network, condition) in zip(keys, disallowed):
        parts = [identity] if condition is None else [identity, condition]
        conditions = (Condition * len(parts))(*parts)
        rule = Filter(Guid.parse(key), Display(label, None), int(persistent), None, Blob(),
                      Guid.parse(network), layer.key, Value(), len(parts), conditions, Action(0x1001))
        check(api.FwpmFilterAdd0(handle, c.byref(rule), security, None), "Добавление правила")


def update(enabled):
    sid = c.c_void_p()
    if enabled:
        convert = c.WinDLL("advapi32", use_last_error=True).ConvertStringSidToSidW
        convert.argtypes = [w.LPCWSTR, c.POINTER(c.c_void_p)]
        if not convert(package_sid(), c.byref(sid)):
            raise c.WinError(c.get_last_error())
    try:
        with engine() as handle, transaction(handle):
            remove(handle, SUBLAYER, KEYS)
            if enabled:
                with security_descriptor() as security:
                    install(handle, SUBLAYER, KEYS, Condition(Guid.parse(PACKAGE), 0, Value(13, sid.value)), True, security)
    finally:
        if sid:
            release_local(sid)


def status():
    with engine() as handle:
        for key in KEYS:
            item = c.c_void_p()
            result = api.FwpmFilterGetByKey0(handle, c.byref(Guid.parse(key)), c.byref(item))
            if result in NOT_FOUND:
                return False
            check(result, "Чтение сетевого правила")
            api.FwpmFreeMemory0(c.byref(item))
    return True


@contextmanager
def diagnostic(executable):
    blob = c.c_void_p()
    check(api.FwpmGetAppIdFromFileName0(str(executable), c.byref(blob)), "Путь тестового приложения")
    sublayer, *keys = [str(uuid4()) for _ in range(5)]
    try:
        with engine() as handle:
            with transaction(handle):
                install(handle, sublayer, keys, Condition(Guid.parse(APP), 0, Value(12, blob.value)), False)
            try:
                yield
            finally:
                with transaction(handle):
                    remove(handle, sublayer, keys)
    finally:
        api.FwpmFreeMemory0(c.byref(blob))
