"""Use the existing verified browser policies as an input to the local gate."""
from base64 import b64decode, b64encode
import ctypes as ct
import json
import os
from pathlib import Path
import re
import winreg

from gate import ENV, LISTENER, UPSTREAM

PAC_TYPE = "data:application/x-ns-proxy-autoconfig;base64,"
CHROMIUM = [
    (r"Software\Policies\Microsoft\Edge", "ProxySettings"),
    (r"Software\Policies\BraveSoftware\Brave", "ProxySettings"),
]
FIREFOX = (r"Software\Policies\Mozilla\Firefox\Proxy", "AutoConfigURL")
TARGETS = [FIREFOX, *CHROMIUM]
SUPPORTED = {"firefox.exe", "msedge.exe", "brave.exe"}


def quote(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def read_value(target):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, target[0]) as key:
        value, kind = winreg.QueryValueEx(key, target[1])
        if kind != winreg.REG_SZ:
            raise ValueError("Тип политики браузера изменился.")
        return value


def gate_pac(url):
    if not url.startswith(PAC_TYPE):
        raise ValueError("Ожидается ранее настроенный встроенный PAC.")
    script = b64decode(url[len(PAC_TYPE):], validate=True).decode("utf-8")
    old = f'return "PROXY {UPSTREAM[0]}:{UPSTREAM[1]}";'
    new = f'return "PROXY {LISTENER[0]}:{LISTENER[1]}";'
    if script.count(old) != 1 or not re.search(r'protectedDomain\s*=\s*"claude\.ai"', script):
        raise ValueError("Не удалось однозначно найти существующее правило для claude.ai.")
    return PAC_TYPE + b64encode(script.replace(old, new).encode()).decode()


def changes():
    initial = [read_value(target) for target in TARGETS]
    updated = [gate_pac(initial[0])]
    for raw in initial[1:]:
        settings = json.loads(raw)
        if settings.get("ProxyMode") != "pac_script" or settings.get("ProxyPacMandatory") is not True:
            raise ValueError("В Edge или Brave не найден обязательный PAC.")
        settings["ProxyPacUrl"] = gate_pac(settings["ProxyPacUrl"])
        updated.append(json.dumps(settings, separators=(",", ":")))
    return initial, updated


def write_values(name, values):
    lines = ["Windows Registry Editor Version 5.00", ""]
    for target, value in zip(TARGETS, values):
        lines.extend(["[HKEY_CURRENT_USER\\"+target[0]+"]", quote(target[1])+"="+quote(value), ""])
    file = ENV / name
    file.write_text("\r\n".join(lines), encoding="utf-16")
    return file


def launch(file):
    api = ct.windll.shell32.ShellExecuteW
    api.restype = ct.c_void_p
    code = api(None, "runas", "reg.exe", 'import "'+str(file)+'"', None, 0)
    if not code or code <= 32:
        raise OSError("Windows не подтвердила импорт политик.")


def prepare(restore=False):
    ENV.mkdir(parents=True, exist_ok=True)
    backup = ENV / "browser-backup.json"
    if backup.exists():
        data = json.loads(backup.read_text(encoding="utf-8"))
        current = [read_value(target) for target in TARGETS]
        if any(value not in (old, new) for value, old, new in zip(current, data["before"], data["after"])):
            raise ValueError("Политики браузера изменились. Файлы отката оставлены без изменений.")
    elif restore:
        raise ValueError("Резервной копии пока нет.")
    else:
        before, after = changes()
        data = {"before": before, "after": after}
        backup.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    apply_file = write_values("Apply-gate.reg", data["after"])
    restore_file = write_values("Undo-gate.reg", data["before"])
    return restore_file if restore else apply_file


def policy_status():
    try:
        backup = ENV / "browser-backup.json"
        if not backup.exists():
            return False
        desired = json.loads(backup.read_text(encoding="utf-8"))["after"]
        return [read_value(target) for target in TARGETS] == desired
    except (OSError, ValueError, KeyError):
        return False


def browser_executable():
    query = ct.WinDLL("shlwapi").AssocQueryStringW
    size = ct.c_ulong(32768)
    buffer = ct.create_unicode_buffer(size.value)
    if query(0x1000, 2, "https", "open", buffer, ct.byref(size)) == 0:
        default = Path(buffer.value)
        if default.name.casefold() in SUPPORTED and default.is_file():
            return default
    app_paths = r"Software\Microsoft\Windows\CurrentVersion\App Paths"
    for name in ("firefox.exe", "msedge.exe", "brave.exe"):
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, app_paths + "\\" + name) as key:
                    path = Path(winreg.QueryValueEx(key, None)[0].strip('"'))
                if path.is_file() and path.name.casefold() == name:
                    return path
            except OSError:
                continue
    edge = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe"
    if edge.is_file():
        return edge
    raise OSError("Не удалось найти Firefox, Edge или Brave.")
