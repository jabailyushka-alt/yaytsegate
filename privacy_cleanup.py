"""Local, opt-in browser cookie cleanup and cache discovery."""
from i18n import tr
import configparser
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import ipaddress
import json
import msvcrt
import os
from pathlib import Path
import re
import queue
import sqlite3
import subprocess
import threading
import time
from urllib.parse import unquote, urlsplit

import psutil

import automatic
import browser_setup
from gate import ENV

SITE_HELP = "https://support.google.com/chrome/answer/95647?hl=ru"
COOKIE_EXCEPTIONS = ENV / "cookie-exceptions.json"
NO_WINDOW = subprocess.CREATE_NO_WINDOW
CHROMIUM_DIRS = {
    "Chrome": "Google/Chrome/User Data",
    "Edge": "Microsoft/Edge/User Data",
    "Brave": "BraveSoftware/Brave-Browser/User Data",
    "Vivaldi": "Vivaldi/User Data",
    "Chromium": "Chromium/User Data",
    "Яндекс Браузер": "Yandex/YandexBrowser/User Data",
}


@dataclass(frozen=True)
class Profile:
    browser: str
    executable: Path
    folder: Path
    chromium_root: Path | None = None


@dataclass
class Result:
    name: str
    profiles: int = 0
    cookies: int = 0
    complete: bool = True
    note: str = ""


def related(host, domains):
    if not isinstance(host, str):
        return False
    host = host.casefold().strip(".")
    return any(host == root or host.endswith("." + root) for root in domains)


def host(url):
    try:
        return urlsplit(url).hostname
    except (TypeError, ValueError):
        return None


def normalize_exception(text):
    text = text.strip()
    if "://" not in text:
        text = "//" + text
    parsed = urlsplit(text)
    value = (parsed.hostname or "").casefold().strip(".")
    if parsed.scheme not in ("", "http", "https") or parsed.username or not value:
        raise ValueError(tr("Введи домен или адрес сайта.", "Enter a domain or website address."))
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    value = value.encode("idna").decode("ascii")
    if value == "localhost" or re.fullmatch(
        r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",
        value,
    ):
        return value
    raise ValueError(tr("Введи домен или адрес сайта.", "Enter a domain or website address."))


def cookie_exceptions():
    if not COOKIE_EXCEPTIONS.exists():
        return ()
    data = automatic.read_json(COOKIE_EXCEPTIONS)
    if not isinstance(data, list) or any(not isinstance(item, str) for item in data):
        raise ValueError(tr("Не удалось прочитать список исключений.", "Could not read the exceptions list."))
    return tuple(sorted({normalize_exception(item) for item in data}))


def save_exceptions(domains):
    automatic.write_json(COOKIE_EXCEPTIONS, sorted({normalize_exception(item) for item in domains}))


def partition_hosts(value):
    if not isinstance(value, str) or not value:
        return []
    clean = unquote(value)
    hosts = [host(clean)] if host(clean) else []
    return hosts + re.findall(r"\(https?,([^,()]+)(?:,[^()]*)?\)", clean)


def partition_scope(value, domains):
    return any(related(item, domains) for item in partition_hosts(value))


# ---------------------------------------------------------------- per-site cleanup rules

CLEANUP_RULES = ENV / "cleanup-rules.json"
ACTIONS = ("clear", "keep")


@dataclass(frozen=True)
class SiteRule:
    domain: str
    cookies: str = "keep"
    cache: str = "keep"


@dataclass(frozen=True)
class CleanupPolicy:
    """What to delete: the most specific matching site rule wins, otherwise the default."""
    cookies: str = "clear"
    cache: str = "clear"
    sites: tuple = ()

    def site(self, name):
        if not isinstance(name, str):
            return None
        name = name.casefold().strip(".")
        best = None
        for rule in self.sites:
            if (name == rule.domain or name.endswith("." + rule.domain)) and (
                    best is None or len(rule.domain) > len(best.domain)):
                best = rule
        return best

    def removes(self, kind, name, partition=None):
        rule = self.site(name)
        if rule is None:
            rule = next((found for found in map(self.site, partition_hosts(partition)) if found), None)
        return (getattr(rule, kind) if rule else getattr(self, kind)) == "clear"

    def domains(self, kind, action):
        return tuple(rule.domain for rule in self.sites if getattr(rule, kind) == action)


def as_policy(value):
    if isinstance(value, CleanupPolicy):
        return value
    return CleanupPolicy(sites=tuple(SiteRule(domain) for domain in value or ()))


def load_policy():
    if not CLEANUP_RULES.exists():
        return as_policy(cookie_exceptions())
    data = automatic.read_json(CLEANUP_RULES)
    if not isinstance(data, dict) or not isinstance(data.get("sites", []), list):
        raise ValueError(tr("Не удалось прочитать правила очистки.", "Could not read the cleanup rules."))
    sites = {}
    for item in data.get("sites", []):
        domain = normalize_exception(item["domain"])
        sites[domain] = SiteRule(domain, *(item.get(kind) if item.get(kind) in ACTIONS else "keep"
                                           for kind in ("cookies", "cache")))
    defaults = [data.get(kind) if data.get(kind) in ACTIONS else "clear" for kind in ("cookies", "cache")]
    return CleanupPolicy(*defaults, tuple(sorted(sites.values(), key=lambda rule: rule.domain)))


def save_policy(policy):
    automatic.write_json(CLEANUP_RULES, {
        "cookies": policy.cookies, "cache": policy.cache,
        "sites": [{"domain": normalize_exception(rule.domain), "cookies": rule.cookies, "cache": rule.cache}
                  for rule in policy.sites]})


def browser_processes(executable):
    owner = psutil.Process().username().casefold()
    for process in psutil.process_iter(["name", "username"]):
        if (process.info.get("name") or "").casefold() != executable.name.casefold():
            continue
        try:
            if (process.info.get("username") or "").casefold() == owner and Path(process.exe()).resolve() == executable.resolve():
                yield process
        except (OSError, psutil.Error):
            continue


def close_windows(processes, timeout=1.5):
    pids = {p.pid for p in processes}
    if not pids:
        return
    user = ctypes.WinDLL("user32")
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback
    def close(handle, _):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        if pid.value in pids:
            user.PostMessageW(handle, 0x0010, 0, 0)
        return True

    user.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    user.EnumWindows(close, 0)
    psutil.wait_procs(processes, timeout=timeout)


def gecko_profile_paths(root):
    profiles = configparser.ConfigParser(interpolation=None)
    profiles.read(root / "profiles.ini", encoding="utf-8-sig")
    for section in profiles:
        if not re.fullmatch(r"Profile\d+", section):
            continue
        info = profiles[section]
        value = info.get("Path")
        if not value:
            continue
        path = root / value if info.get("IsRelative") == "1" else Path(value)
        if path.is_absolute() and path.is_dir() and ((path / "prefs.js").exists() or (path / "times.json").exists()):
            yield path


def gecko_profiles(root):
    for path in gecko_profile_paths(root):
        yield path.resolve()


def chromium_profiles(root):
    if not root.is_dir():
        return
    try:
        state = json.loads((root / "Local State").read_text(encoding="utf-8"))
        names = set(state.get("profile", {}).get("info_cache", {}))
    except (OSError, ValueError, TypeError):
        names = set()
    names |= {item.name for item in root.iterdir() if item.name == "Default" or item.name.startswith("Profile ")}
    for name in sorted(names):
        if not name or Path(name).name != name or name in (".", "..", "System Profile", "Guest Profile"):
            continue
        profile = root / name
        if profile.is_dir() and (profile / "Preferences").is_file() and profile.resolve().parent == root.resolve():
            yield profile.resolve()


def profiles_for(browser, executable):
    roaming = Path(os.environ["APPDATA"])
    local = Path(os.environ["LOCALAPPDATA"])
    if browser.name in {"Firefox", "LibreWolf", "Waterfox"}:
        relative = {"Firefox": "Mozilla/Firefox", "LibreWolf": "librewolf", "Waterfox": "Waterfox"}[browser.name]
        for folder in gecko_profiles(roaming / relative):
            yield Profile(browser.name, executable, folder)
        return
    roots = set()
    if browser.name in CHROMIUM_DIRS:
        roots.add((local / CHROMIUM_DIRS[browser.name]).resolve())
    for process in browser_processes(executable):
        try:
            args = process.cmdline()
            for index, arg in enumerate(args):
                if arg.startswith("--user-data-dir="):
                    path = Path(arg.split("=", 1)[1])
                elif arg == "--user-data-dir" and index + 1 < len(args):
                    path = Path(args[index + 1])
                else:
                    continue
                if path.is_absolute():
                    roots.add(path.resolve())
        except psutil.Error:
            continue
    for root in sorted(roots):
        for folder in chromium_profiles(root):
            yield Profile(browser.name, executable, folder, root)
    if browser.name == "Opera":
        for name in ("Opera Stable", "Opera GX Stable"):
            folder = roaming / "Opera Software" / name
            if (folder / "Preferences").is_file():
                yield Profile(browser.name, executable, folder.resolve())


def cookie_rows(file, gecko=False, *, exceptions=()):
    policy = as_policy(exceptions)
    if not file.is_file():
        return 0
    table, hostname, partition = ("moz_cookies", "host", "originAttributes") if gecko else (
        "cookies", "host_key", "top_frame_site_key")
    with closing(sqlite3.connect(file.as_uri() + "?mode=rw", uri=True, timeout=3)) as db:
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if hostname not in columns:
            raise sqlite3.OperationalError("Unsupported cookie database")
        db.create_function("removable", 2, lambda name, key: int(policy.removes("cookies", name, key)))
        scope = partition if partition in columns else "NULL"
        sql = f"DELETE FROM {table} WHERE removable({hostname}, {scope})"
        db.execute("PRAGMA secure_delete=ON")
        with db:
            removed = db.execute(sql).rowcount
        if removed:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        return removed


def chromium_sites(profile, domains):
    result = {f"{scheme}://{name}" for name in domains for scheme in ("http", "https")}
    for relative, table, column, is_url in (
        ("Network/Cookies", "cookies", "host_key", False),
        ("Cookies", "cookies", "host_key", False),
        ("History", "urls", "url", True),
    ):
        path = profile.folder / relative
        if not path.is_file():
            continue
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                def match(raw):
                    name = host(raw) if is_url else raw
                    if not related(name, domains):
                        return None
                    name = name.strip(".").lower()
                    if is_url:
                        try:
                            parsed = urlsplit(raw)
                            if parsed.scheme in ("http", "https") and parsed.port:
                                return f"{parsed.scheme}://{name}:{parsed.port}"
                        except ValueError:
                            pass
                    return f"https://{name}"
                db.create_function("related_host", 1, match)
                result.update(row[0] for row in db.execute(
                    f"SELECT DISTINCT related_host({column}) FROM {table}") if row[0])
        except sqlite3.Error:
            continue
    return result


class ChromiumDataPipe:
    """Use the Chromium debugging protocol over inherited anonymous handles only."""

    def __init__(self, profile, extension=None):
        self.replies = queue.Queue()
        incoming, child_output = os.pipe()
        child_input, outgoing = os.pipe()
        handles = [msvcrt.get_osfhandle(fd) for fd in (child_input, child_output)]
        try:
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            launch = subprocess.STARTUPINFO(lpAttributeList={"handle_list": handles})
            extensions = ["--disable-extensions"]
            if extension:
                extensions = [f"--load-extension={extension}", f"--disable-extensions-except={extension}",
                              "--no-proxy-server"]
            self.process = subprocess.Popen(
                [str(profile.executable), f"--user-data-dir={profile.chromium_root}",
                 f"--profile-directory={profile.folder.name}", "--headless", "--no-first-run",
                 "--disable-background-networking", "--disable-sync", *extensions,
                 "--disable-component-update", "--disable-session-crashed-bubble", "--disable-background-mode",
                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
                 "--remote-debugging-pipe", f"--remote-debugging-io-pipes={handles[0]},{handles[1]}", "about:blank"],
                startupinfo=launch, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW,
            )
        except BaseException:
            os.close(incoming)
            os.close(outgoing)
            raise
        finally:
            os.close(child_input)
            os.close(child_output)
        self.outgoing = os.fdopen(outgoing, "wb", buffering=0)
        self.reader = threading.Thread(target=self.read, args=(incoming,), daemon=True)
        self.reader.start()
        self.sequence = 0

    def read(self, fd):
        pending = b""
        try:
            with os.fdopen(fd, "rb", buffering=0) as data:
                for block in iter(lambda: data.read(4096), b""):
                    parts = (pending + block).split(b"\0")
                    pending = parts.pop()
                    if len(pending) > 1_500_000:
                        return
                    for part in parts:
                        self.replies.put(json.loads(part))
        except (OSError, ValueError):
            pass
        finally:
            self.replies.put(None)

    def call(self, method, params=None, session=None, timeout=4):
        self.sequence += 1
        id = self.sequence
        request = {"id": id, "method": method, "params": params or {}}
        if session:
            request["sessionId"] = session
        self.outgoing.write(json.dumps(request).encode() + b"\0")
        expires = time.monotonic() + timeout
        while time.monotonic() < expires:
            response = self.replies.get(timeout=max(.01, expires - time.monotonic()))
            if response is None:
                break
            if response.get("id") == id:
                if "error" in response:
                    break
                return response.get("result", {})
        raise OSError("Browser data command was not confirmed")

    def close(self):
        try:
            self.call("Browser.close", timeout=1)
        except (OSError, queue.Empty):
            pass
        self.outgoing.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=4)


def clean_browser(browser, exe, profiles, exceptions, step):
    outcome = Result(browser.name, profiles=len(profiles))
    close_windows(list(browser_processes(exe)), timeout=4)
    if list(browser_processes(exe)):
        outcome.complete = False
        outcome.note = tr("Браузер остался запущен. Закройте его полностью и повторите.", "The browser is still running. Close it completely and try again.")
        step(browser.name, len(profiles))
        return outcome
    for profile in profiles:
        gecko = browser.name in {"Firefox", "LibreWolf", "Waterfox"}
        try:
            paths = ("cookies.sqlite",) if gecko else ("Network/Cookies", "Cookies")
            for name in paths:
                outcome.cookies += cookie_rows(profile.folder / name, gecko, exceptions=exceptions)
        except (OSError, sqlite3.Error, subprocess.SubprocessError):
            outcome.complete = False
            outcome.note = tr("Часть файлов была недоступна. Проверьте, что браузер полностью закрыт.", "Some files were unavailable. Make sure the browser is fully closed.")
        finally:
            step(browser.name, 1)
    return outcome


def clear_local(progress, *, exceptions=(), only=None):
    progress(0, 0, tr("Ищу профили браузеров…", "Finding browser profiles…"))
    inventory = []
    outcomes = {}
    for browser, exe in browser_setup.discover():
        if only is not None and browser.name not in only:
            continue
        profiles = list(dict.fromkeys(profiles_for(browser, exe)))
        if profiles:
            inventory.append((browser, exe, profiles))
        elif browser.name not in CHROMIUM_DIRS and browser.name not in {"Firefox", "Opera", "LibreWolf", "Waterfox"}:
            outcomes[browser.name] = Result(browser.name, complete=False, note=tr("Профили этого браузера не обслуживаются.", "This browser's profiles are unsupported."))
    total = sum(len(rows) for _, _, rows in inventory)
    done = 0
    guard = threading.Lock()

    def step(name, count):
        nonlocal done
        with guard:
            done += count
            progress(done, total, tr(f"Обработано · {name}", f"Done · {name}"))

    progress(0, total, tr("Закрываю приложения и очищаю профили…", "Closing apps and clearing profiles…"))
    with ThreadPoolExecutor(max_workers=5) as pool:
        tasks = {pool.submit(clean_browser, browser, exe, rows, exceptions, step): browser.name
                 for browser, exe, rows in inventory}
        for task in as_completed(tasks):
            name = tasks[task]
            try:
                outcomes[name] = task.result()
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, psutil.Error):
                outcomes[name] = Result(name, complete=False, note=tr("Очистка этого профиля прервалась.", "Cleanup stopped for this profile."))
    progress(total or 1, total or 1, tr("Готово", "Done"))
    return list(outcomes.values())
