"""Discover registered browsers and prepare reversible, site-specific policies."""
from i18n import tr
from base64 import b64encode
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import winreg as reg

import psutil

from browser_policy import PAC_TYPE


@dataclass(frozen=True)
class Browser:
    name: str
    exe: str
    policy: str = ""
    firefox: bool = False


KNOWN = [
    Browser("Firefox", "firefox.exe", r"Mozilla\Firefox", True),
    Browser("Chrome", "chrome.exe", r"Google\Chrome"),
    Browser("Edge", "msedge.exe", r"Microsoft\Edge"),
    Browser("Brave", "brave.exe", r"BraveSoftware\Brave"),
    Browser("Vivaldi", "vivaldi.exe"),
    Browser("Opera", "opera.exe"),
    Browser("Chromium", "chromium.exe"),
    Browser("Яндекс Браузер", "browser.exe"),
    Browser("LibreWolf", "librewolf.exe"),
    Browser("Waterfox", "waterfox.exe"),
    Browser("Tor Browser", "tor.exe"),
]
SOFTWARE = "Software\\Policies\\"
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
    }
    for browser in KNOWN:
        if browser.name in folders and browser.name not in browsers:
            for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
                if os.environ.get(env):
                    add(Path(os.environ[env]) / folders[browser.name], known=browser)
    return list(browsers.values())


def read(path, name):
    item = values(reg.HKEY_CURRENT_USER, path).get(name)
    return list(item) if item is not None else None


def write(path, name, setting):
    if setting is None:
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, path, 0, reg.KEY_SET_VALUE) as key:
                reg.DeleteValue(key, name)
        except FileNotFoundError:
            pass
    else:
        with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, path, 0, reg.KEY_SET_VALUE) as key:
            reg.SetValueEx(key, name, 0, setting[1], setting[0])


def change(path, name, value, kind=reg.REG_SZ):
    return {"path": path, "name": name, "before": read(path, name), "after": [value, kind]}


def apply(changes):
    for row in changes:
        before = read(row["path"], row["name"])
        if before not in (row["before"], row["after"]):
            raise RuntimeError(tr("Настройки браузера изменились во время установки.", "Browser settings changed during installation."))
        if before != row["after"]:
            write(row["path"], row["name"], row["after"])


def restore(changes):
    conflicts = []
    for row in reversed(changes):
        current = read(row["path"], row["name"])
        if current == row["after"] and current != row["before"]:
            write(row["path"], row["name"], row["before"])
        elif current != row["before"]:
            conflicts.append(row)
    return list(reversed(conflicts))


def allowed_change(row):
    path, name = row["path"], row["name"]
    for browser in KNOWN:
        if not browser.policy:
            continue
        key = SOFTWARE + browser.policy
        if browser.firefox:
            if path == key and name == "Preferences":
                return True
            if path == key + r"\Proxy" and name in {"Mode", "AutoConfigURL", "Locked", "Passthrough"}:
                return True
            cookie_key = key + r"\Cookies\Block"
        else:
            if path == key and name in {"ProxySettings", "WebRtcIPHandlingUrl"}:
                return True
            cookie_key = key + r"\CookiesBlockedForUrls"
        if path == cookie_key and name.isascii() and name.isdecimal():
            return True
    return False


def system_pac():
    settings = values(reg.HKEY_CURRENT_USER, INET)
    if settings.get("AutoConfigURL", ("",))[0]:
        raise ValueError(tr("В Windows уже задан отдельный автоматический прокси.", "Windows already has a separate automatic proxy."))
    raw = str(settings.get("ProxyServer", ("",))[0]) if settings.get("ProxyEnable", (0,))[0] else ""
    proxies = {}
    for item in raw.split(";") if raw else ():
        protocol, has_protocol, server = item.partition("=")
        protocol, server = (protocol.lower(), server) if has_protocol else ("all", protocol)
        if not re.fullmatch(r"([a-zA-Z0-9.\-]+|\[[0-9a-fA-F:]+\]):[0-9]{1,5}", server):
            raise ValueError(tr("Не удалось сохранить системный прокси для остальных сайтов.", "Could not preserve the system proxy for other sites."))
        proxies[protocol] = ("SOCKS " if protocol == "socks" else "PROXY ") + server + "; DIRECT"
    bypass = str(settings.get("ProxyOverride", ("",))[0]).split(";")
    code = (
        'function FindProxyForURL(url, host) {\n'
        '  host = host.toLowerCase().replace(/\\.+$/, "");\n'
        '  var protectedDomain = "claude.ai";\n'
        '  var suffix = "." + protectedDomain;\n'
        '  if (host === protectedDomain || host.slice(-suffix.length) === suffix) '
        'return "PROXY 127.0.0.1:10883";\n'
        f'  var bypass = {json.dumps(bypass)};\n'
        '  for (var i=0; i<bypass.length; i++) {\n'
        '    if (bypass[i] === "<local>" ? isPlainHostName(host) : bypass[i] && shExpMatch(host,bypass[i])) return "DIRECT";\n'
        '  }\n'
        '  if (host === "localhost" || host === "::1" || host === "[::1]" || shExpMatch(host,"127.*")) return "DIRECT";\n'
        f'  var proxies = {json.dumps(proxies)};\n'
        '  return proxies[url.split(":")[0]] || proxies.all || proxies.socks || "DIRECT";\n'
        '}'
    )
    return PAC_TYPE + b64encode(code.encode()).decode()


def proxy_changes(browser, pac):
    key = SOFTWARE + browser.policy
    if browser.firefox:
        proxy = key + r"\Proxy"
        current = values(reg.HKEY_CURRENT_USER, proxy)
        already_ours = bool(current) and current.get("AutoConfigURL", ("",))[0] == pac
        if values(reg.HKEY_LOCAL_MACHINE, proxy) or (current and not already_ours):
            return None
        item = read(key, "Preferences")
        try:
            raw = item[0] if item else "{}"
            if isinstance(raw, list) and len(raw) == 1:
                raw = raw[0]
            prefs = json.loads(raw)
            if not isinstance(prefs, dict):
                return None
        except (TypeError, ValueError):
            return None
        if "Preferences" in values(reg.HKEY_LOCAL_MACHINE, key):
            return None
        for name in ("network.proxy.failover_direct", "network.proxy.allow_bypass"):
            enforced = {"Value": False, "Status": "locked"}
            if name in prefs and prefs[name] != enforced:
                return None
            prefs[name] = enforced
        return [change(proxy, "Mode", "autoConfig"), change(proxy, "AutoConfigURL", pac),
                change(proxy, "Locked", 1, reg.REG_DWORD), change(proxy, "Passthrough", ""),
                change(key, "Preferences", [json.dumps(prefs, separators=(",", ":"))], reg.REG_MULTI_SZ)]
    proxy_items = {"ProxySettings", "ProxyMode", "ProxyServer", "ProxyPacUrl", "ProxyBypassList", "ProxyOverrideRules"}
    if proxy_items & values(reg.HKEY_LOCAL_MACHINE, key).keys():
        return None
    current = values(reg.HKEY_CURRENT_USER, key)
    settings = {"ProxyMode": "pac_script", "ProxyPacUrl": pac, "ProxyPacMandatory": True}
    encoded = json.dumps(settings, separators=(",", ":"))
    if proxy_items & current.keys():
        try:
            if proxy_items & current.keys() != {"ProxySettings"} or json.loads(current["ProxySettings"][0]) != settings:
                return None
            encoded = current["ProxySettings"][0]
        except (KeyError, ValueError, TypeError):
            return None
    rules = [change(key, "ProxySettings", encoded)]
    rtc = current.get("WebRtcIPHandlingUrl")
    if rtc is None and "WebRtcIPHandlingUrl" not in values(reg.HKEY_LOCAL_MACHINE, key):
        entries = [{"url": pattern, "handling": "disable_non_proxied_udp"}
                   for pattern in ("https://claude.ai", "https://[*.]claude.ai")]
        rules.append(change(key, "WebRtcIPHandlingUrl", json.dumps(entries, separators=(",", ":"))))
    return rules


def cookie_changes(browser):
    key = SOFTWARE + browser.policy
    if browser.firefox:
        target = key + r"\Cookies\Block"
        alternatives = [key + r"\Cookies\Allow", key + r"\Cookies\AllowSession"]
        patterns = ("https://claude.ai", "http://claude.ai")
    else:
        target = key + r"\CookiesBlockedForUrls"
        alternatives = [key + r"\CookiesAllowedForUrls", key + r"\CookiesSessionOnlyForUrls"]
        patterns = ("[*.]claude.ai",)
    for alternate in alternatives:
        combined = [value for hive in (reg.HKEY_LOCAL_MACHINE, reg.HKEY_CURRENT_USER)
                    for value, _ in values(hive, alternate).values()]
        if any("claude.ai" in str(value).casefold() or str(value).strip() in ("*", "<all_urls>")
               for value in combined):
            return None
    if values(reg.HKEY_LOCAL_MACHINE, target):
        return None
    existing = values(reg.HKEY_CURRENT_USER, target)
    rows = []
    number = 1
    for pattern in patterns:
        if pattern in (value for value, _ in existing.values()):
            continue
        while str(number) in existing:
            number += 1
        rows.append(change(target, str(number), pattern))
        number += 1
    return rows
