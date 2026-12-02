"""Discover installed Windows browsers."""
from dataclasses import dataclass
import os
from pathlib import Path
import re
import winreg as reg

import psutil

@dataclass(frozen=True)
class Browser:
    name: str
    exe: str


KNOWN = [
    Browser("Firefox", "firefox.exe"),
    Browser("Chrome", "chrome.exe"),
    Browser("Edge", "msedge.exe"),
    Browser("Brave", "brave.exe"),
    Browser("Vivaldi", "vivaldi.exe"),
    Browser("Opera", "opera.exe"),
    Browser("Chromium", "chromium.exe"),
    Browser("Яндекс Браузер", "browser.exe"),
    Browser("LibreWolf", "librewolf.exe"),
    Browser("Waterfox", "waterfox.exe"),
    Browser("Tor Browser", "tor.exe"),
    Browser("Mullvad Browser", "mullvadbrowser.exe"),
]
INET = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"


def subkeys(hive, path, flags=0):
    try:
        with reg.OpenKey(hive, path, 0, reg.KEY_READ | flags) as handle:
            return [reg.EnumKey(handle, i) for i in range(reg.QueryInfoKey(handle)[0])]
    except (FileNotFoundError, PermissionError):
        return []


def values(hive, path, flags=0):
    try:
        with reg.OpenKey(hive, path, 0, reg.KEY_READ | flags) as handle:
            return {name: (value, kind) for name, value, kind in
                    (reg.EnumValue(handle, i) for i in range(reg.QueryInfoKey(handle)[1]))}
    except (FileNotFoundError, PermissionError):
        return {}


def exe_from_command(command):
    match = re.match(r'^\s*(?:"([^"]+)"|(.+?\.exe))(?=\s|,|$)', str(command), re.I)
    return Path(os.path.expandvars(match[1] or match[2])) if match else Path()


def discover():
    browsers = {}
    clients = r"Software\Clients\StartMenuInternet"
    app_paths = r"Software\Microsoft\Windows\CurrentVersion\App Paths"

    def add(path, title=None, known=None):
        if not path.is_file():
            return
        known = known or next((item for item in KNOWN if item.exe == path.name.lower()), None)
        if known and known.exe == "firefox.exe" and "tor browser" in str(path).casefold():
            known = Browser("Tor Browser", "firefox.exe")
        browser = known or Browser(title or path.stem, path.name)
        browsers.setdefault(browser.name, (browser, path))

    for hive in (reg.HKEY_CURRENT_USER, reg.HKEY_LOCAL_MACHINE):
        for flags in (reg.KEY_WOW64_64KEY, reg.KEY_WOW64_32KEY):
            for name in subkeys(hive, clients, flags):
                info = values(hive, clients + "\\" + name, flags)
                cmd = values(hive, clients + "\\" + name + r"\shell\open\command", flags)
                add(exe_from_command(cmd.get("", ("",))[0]), info.get("", (name,))[0])
            for browser in KNOWN:
                value = values(hive, app_paths + "\\" + browser.exe, flags).get("", ("",))[0]
                add(exe_from_command(value), known=browser)
    for process in psutil.process_iter(["name"]):
        browser = next((b for b in KNOWN if b.exe == (process.info["name"] or "").lower()), None)
        if browser and browser.name not in browsers:
            try:
                add(Path(process.exe()), known=browser)
            except psutil.Error:
                pass
    folders = {
        "Firefox": "Mozilla Firefox/firefox.exe", "Chrome": "Google/Chrome/Application/chrome.exe",
        "Edge": "Microsoft/Edge/Application/msedge.exe", "Brave": "BraveSoftware/Brave-Browser/Application/brave.exe",
        "Vivaldi": "Vivaldi/Application/vivaldi.exe", "Opera": "Programs/Opera/opera.exe",
        "Яндекс Браузер": "Yandex/YandexBrowser/Application/browser.exe",
        "LibreWolf": "LibreWolf/librewolf.exe", "Mullvad Browser": "Mullvad/MullvadBrowser/Release/mullvadbrowser.exe",
        "Tor Browser": "Tor Browser/Browser/firefox.exe",
    }
    for browser in KNOWN:
        if browser.name in folders and browser.name not in browsers:
            for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "USERPROFILE"):
                if os.environ.get(env):
                    for place in (Path(os.environ[env]), Path(os.environ[env]) / "Desktop"):
                        add(place / folders[browser.name], known=browser)
    return list(browsers.values())
