"""Read and write Windows shortcuts through the Unicode Shell Link interface."""
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
from uuid import UUID


def guid(value):
    return c.create_string_buffer(UUID(value).bytes_le, 16)


def programs_folder():
    ole = c.OleDLL("ole32")
    ole.CoTaskMemFree.restype = None
    shell = c.OleDLL("shell32")
    folder_id = guid("A77F5D77-2E2B-44C3-A6A2-ABA601054A51")
    path = w.LPWSTR()
    try:
        shell.SHGetKnownFolderPath(c.byref(folder_id), 0, None, c.byref(path))
        return Path(path.value)
    finally:
        ole.CoTaskMemFree(path)


def method(interface, index, result, *types):
    table = c.cast(interface, c.POINTER(c.POINTER(c.c_void_p))).contents
    function = c.WINFUNCTYPE(result, c.c_void_p, *types)(table[index])
    return lambda *args: function(interface, *args)


def invoke(interface, index, types, *args):
    status = method(interface, index, w.LONG, *types)(*args)
    if status < 0:
        raise c.WinError(status)


@contextmanager
def shell_link():
    ole = c.OleDLL("ole32")
    ole.CoUninitialize.restype = None
    instance, persist = c.c_void_p(), c.c_void_p()
    shell_link_class = guid("00021401-0000-0000-C000-000000000046")
    shell_link_interface = guid("000214F9-0000-0000-C000-000000000046")
    persist_interface = guid("0000010B-0000-0000-C000-000000000046")
    ole.CoInitializeEx(None, 2)
    try:
        ole.CoCreateInstance(c.byref(shell_link_class), None, 1, c.byref(shell_link_interface), c.byref(instance))
        # IUnknown::QueryInterface gets IPersistFile for loading and saving the .lnk.
        invoke(instance, 0, (c.c_void_p, c.POINTER(c.c_void_p)), c.byref(persist_interface), c.byref(persist))
        yield instance, persist
    finally:
        for interface in (persist, instance):
            if interface:
                method(interface, 2, w.ULONG)()
        ole.CoUninitialize()


def write(path, target, arguments=""):
    with shell_link() as (link, persist):
        # IShellLinkW::SetWorkingDirectory, SetArguments, SetIconLocation, and SetPath.
        invoke(link, 9, (w.LPCWSTR,), str(target.parent))
        invoke(link, 11, (w.LPCWSTR,), arguments)
        invoke(link, 17, (w.LPCWSTR, c.c_int), str(target), 0)
        invoke(link, 20, (w.LPCWSTR,), str(target))
        # IPersistFile::Save.
        invoke(persist, 6, (w.LPCWSTR, w.BOOL), str(path), True)


def read(path):
    with shell_link() as (link, persist):
        # IPersistFile::Load followed by IShellLinkW::GetPath and GetArguments.
        invoke(persist, 5, (w.LPCWSTR, w.DWORD), str(path), 0)
        target, arguments = c.create_unicode_buffer(32768), c.create_unicode_buffer(32768)
        invoke(link, 3, (w.LPWSTR, c.c_int, c.c_void_p, w.DWORD), target, len(target), None, 4)
        invoke(link, 10, (w.LPWSTR, c.c_int), arguments, len(arguments))
        return Path(target.value), arguments.value
