"""Opt-in, local-only removal of Claude site data and the Claude Desktop package data."""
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
import shutil
import sqlite3
import subprocess
import threading
import time
from urllib.parse import unquote, urlsplit

import psutil

import automatic
import browser_setup
import desktop
from gate import ENV
import integration

DOMAINS = ("claude.ai", "claude.com", "claudeusercontent.com", "anthropic.com")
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


def related(host, domains=DOMAINS):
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


def partition_scope(value, domains):
    if not isinstance(value, str):
        return False
    clean = unquote(value)
    if related(host(clean), domains):
        return True
    return any(related(match, domains) for match in re.findall(r"\(https?,([^,()]+)(?:,[^()]*)?\)", clean))


def browser_processes(executable):
    owner = psutil.Process().username().casefold()
    for process in psutil.process_iter(["name", "username"]):
        if (process.info["name"] or "").casefold() != executable.name.casefold():
            continue
        try:
            if (process.info["username"] or "").casefold() == owner and Path(process.exe()).resolve() == executable.resolve():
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


def finish_shutdown(processes):
    for process in processes:
        try:
            process.terminate()
        except psutil.Error:
            continue
    psutil.wait_procs(processes, timeout=3)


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


def cookie_rows(file, gecko=False, domains=DOMAINS, *, all_sites=False, exceptions=()):
    if not file.is_file():
        return 0
    table, hostname, partition = ("moz_cookies", "host", "originAttributes") if gecko else (
        "cookies", "host_key", "top_frame_site_key")
    with closing(sqlite3.connect(file.as_uri() + "?mode=rw", uri=True, timeout=3)) as db:
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if hostname not in columns:
            raise sqlite3.OperationalError("Unsupported cookie database")
        sql = f"DELETE FROM {table}"
        wanted = exceptions if all_sites else domains
        if wanted:
            db.create_function("selected_host", 1, lambda name: related(name, wanted))
            db.create_function("selected_partition", 1, lambda key: partition_scope(key, wanted))
            condition = f"selected_host({hostname})"
            if partition in columns:
                condition += f" OR selected_partition({partition})"
            sql += f" WHERE NOT ({condition})" if all_sites else f" WHERE {condition}"
        elif not all_sites:
            return 0
        db.execute("PRAGMA secure_delete=ON")
        with db:
            removed = db.execute(sql).rowcount
        if removed:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        return removed


def remove_tree(path, parent):
    if not path.is_dir() or path.is_symlink() or path.is_junction():
        return
    if path.resolve().parent != parent.resolve():
        raise OSError("Unexpected cleanup directory")
    shutil.rmtree(path)


def gecko_data(profile, domains=DOMAINS):
    for bucket in ("default", "permanent", "temporary"):
        folder = profile.folder / "storage" / bucket
        if not folder.is_dir() or folder.resolve().parent != (profile.folder / "storage").resolve():
            continue
        for entry in folder.iterdir():
            origin, _, attributes = entry.name.partition("^")
            match = re.fullmatch(r"https?\+\+\+([^+]+)(?:\+\d+)?", origin, re.I)
            if (match and related(match[1], domains)) or partition_scope(attributes, domains):
                remove_tree(entry, folder)


def chromium_indexeddb(profile, domains=DOMAINS):
    root = profile.folder / "IndexedDB"
    if root.is_dir():
        for folder in root.iterdir():
            match = re.fullmatch(r"https?_(.+)_\d+\.indexeddb\.(?:blob|leveldb)", folder.name, re.I)
            if match and related(match[1], domains):
                remove_tree(folder, root)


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


def chromium_clear(profile, origins):
    # Chrome intentionally disables debugging on its standard profile. Respect that restriction.
    chrome_default = Path(os.environ["LOCALAPPDATA"]) / CHROMIUM_DIRS["Chrome"]
    if profile.chromium_root is None or (profile.browser == "Chrome" and
                                        profile.chromium_root == chrome_default.resolve()):
        return False
    pipe = ChromiumDataPipe(profile)
    try:
        targets = pipe.call("Target.getTargets").get("targetInfos", [])
        target = next((info["targetId"] for info in targets if info.get("url") == "about:blank"), None)
        if not target:
            target = pipe.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        session = pipe.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        for origin in sorted(origins):
            if not re.fullmatch(r"https?://[a-z0-9.-]+(?::[0-9]{1,5})?", origin):
                continue
            pipe.call("Storage.clearDataForOrigin", {"origin": origin, "storageTypes": "all"}, session=session)
        return True
    except (OSError, KeyError, queue.Empty):
        return False
    finally:
        pipe.close()


def clean_browser(browser, exe, profiles, all_sites, exceptions, step):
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
            if gecko:
                outcome.cookies += cookie_rows(profile.folder / "cookies.sqlite", True,
                                               all_sites=all_sites, exceptions=exceptions)
                if not all_sites:
                    gecko_data(profile)
                    outcome.complete = False
                    outcome.note = tr("Cookies и хранилище сайта удалены. Общий кэш и история очищаются в Firefox.", "Cookies and site storage were cleared. Clear the shared cache and history from Firefox.")
            else:
                sites = chromium_sites(profile, DOMAINS) if not all_sites else None
                for name in ("Network/Cookies", "Cookies"):
                    outcome.cookies += cookie_rows(profile.folder / name, all_sites=all_sites, exceptions=exceptions)
                if not all_sites:
                    chromium_indexeddb(profile)
                    if not chromium_clear(profile, sites):
                        outcome.complete = False
                        outcome.note = tr("Cookies и базы сайта удалены. Часть хранилищ очищается в браузере.", "Cookies and site databases were cleared. Some storage must be cleared from the browser.")
        except (OSError, sqlite3.Error, subprocess.SubprocessError):
            outcome.complete = False
            outcome.note = tr("Часть файлов была недоступна. Проверьте, что браузер полностью закрыт.", "Some files were unavailable. Make sure the browser is fully closed.")
        finally:
            step(browser.name, 1)
    return outcome


def empty_package_data(local):
    package_dir = local / "Packages"
    package = package_dir / desktop.FAMILY
    if not package.is_dir() or package.is_symlink() or package.is_junction():
        raise OSError(tr("Папка данных пакета Claude недоступна.", "The Claude package data folder is unavailable."))
    if package.resolve() != package_dir.resolve() / desktop.FAMILY:
        raise OSError(tr("Папка данных Claude находится вне каталога пакетов.", "The Claude data folder is outside the packages directory."))
    left = []
    for name in ("LocalCache", "LocalState", "RoamingState", "TempState", "AC", "Settings"):
        root = package / name
        if not root.exists():
            continue
        try:
            if not root.is_dir() or root.is_junction() or root.is_symlink() or root.resolve().parent != package.resolve():
                raise OSError("Unexpected profile directory")
            for entry in root.iterdir():
                if entry.is_symlink() or entry.is_junction() or entry.resolve().parent != root.resolve():
                    raise OSError("Unexpected profile entry")
                if entry.is_dir():
                    remove_tree(entry, root)
                else:
                    entry.unlink()
            if any(root.iterdir()):
                raise OSError("Data still exists")
        except OSError:
            left.append(name)
    return left


def reset_desktop():
    command = """
    $app=Get-AppxPackage -Name 'Claude' | Where-Object PackageFamilyName -eq 'Claude_pzs8sxrjxfjjc' |
        Select-Object -First 1
    if(!$app){'MISSING'; exit 0}
    try {
        Reset-AppxPackage -Package $app.PackageFullName -Confirm:$false | Out-Null
        'RESET'
    } catch {
        'ERROR ' + ('{0:X8}' -f $_.Exception.HResult)
    }
    """
    try:
        local = Path(os.environ["LOCALAPPDATA"])
        as_package = (local / "Packages" / desktop.FAMILY).resolve()
        cli = Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude")).expanduser().resolve()
        if cli.is_relative_to(as_package):
            return Result("Claude Desktop", complete=False,
                          note=tr("Сброс пропущен, чтобы сохранить папку сессий Claude Code внутри пакета.", "Reset skipped to preserve the Claude Code session folder inside the package."))
        close_windows(list(desktop.package_processes()))
        finish_shutdown(list(desktop.package_processes()))
        if list(desktop.package_processes()):
            return Result("Claude Desktop", complete=False, note=tr("Claude Desktop всё ещё запущен. Закройте его и повторите.", "Claude Desktop is still running. Close it and try again."))
        try:
            response = integration.ps(command).splitlines()[-1]
        except (OSError, IndexError, subprocess.SubprocessError):
            response = ""
        if response == "MISSING":
            return Result("Claude Desktop", complete=False, note=tr("Windows-версия Claude Desktop (MSIX) не найдена.", "Claude Desktop for Windows (MSIX) was not found."))
        root = local / "Claude"
        log_issue = False
        try:
            if not root.is_symlink() and not root.is_junction():
                remove_tree(root / "logs", root)
        except OSError:
            log_issue = True
        if response == "RESET":
            return Result("Claude Desktop", profiles=1, complete=not log_issue,
                          note=tr("Данные приложения сброшены. Журнал остался заблокирован.", "App data was reset. The log file stayed locked.") if log_issue
                          else tr("Windows сбросила данные приложения.", "Windows reset the app data."))
        # Some package revisions reject Reset-AppxPackage. Clean the same user's package data in place.
        if list(desktop.package_processes()):
            return Result("Claude Desktop", complete=False, note=tr("Claude Desktop вновь запустился во время очистки.", "Claude Desktop restarted during cleanup."))
        left = empty_package_data(local)
        if log_issue:
            left.append(tr("журнал Claude", "Claude log"))
        if left:
            return Result("Claude Desktop", profiles=1, complete=False,
                          note=tr("Часть папок осталась заблокирована Windows. ", "Windows still has some folders locked. ") + ", ".join(left))
        return Result("Claude Desktop", profiles=1, note=tr("Локальный профиль приложения очищен.", "The local app profile was cleared."))
    except (OSError, subprocess.SubprocessError, psutil.Error) as error:
        return Result("Claude Desktop", complete=False, note=tr("Не удалось очистить папку Claude Desktop. ", "Could not clear the Claude Desktop folder. ") + str(error))


def clear_local(progress, *, all_sites=False, exceptions=()):
    progress(0, 0, tr("Ищу профили браузеров…", "Finding browser profiles…"))
    inventory = []
    outcomes = {}
    for browser, exe in browser_setup.discover():
        profiles = list(dict.fromkeys(profiles_for(browser, exe)))
        if profiles:
            inventory.append((browser, exe, profiles))
        elif browser.name not in CHROMIUM_DIRS and browser.name not in {"Firefox", "Opera", "LibreWolf", "Waterfox"}:
            outcomes[browser.name] = Result(browser.name, complete=False, note=tr("Профили этого браузера не обслуживаются.", "This browser's profiles are unsupported."))
    total = sum(len(rows) for _, _, rows in inventory) + (0 if all_sites else 1)
    done = 0
    guard = threading.Lock()

    def step(name, count):
        nonlocal done
        with guard:
            done += count
            progress(done, total, tr(f"Обработано · {name}", f"Done · {name}"))

    def reset():
        try:
            return reset_desktop()
        finally:
            step("Claude Desktop", 1)

    progress(0, total, tr("Закрываю приложения и очищаю профили…", "Closing apps and clearing profiles…"))
    with ThreadPoolExecutor(max_workers=5) as pool:
        tasks = {pool.submit(clean_browser, browser, exe, rows, all_sites, exceptions, step): browser.name
                 for browser, exe, rows in inventory}
        if not all_sites:
            tasks[pool.submit(reset)] = "Claude Desktop"
        for task in as_completed(tasks):
            name = tasks[task]
            try:
                outcomes[name] = task.result()
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, psutil.Error):
                outcomes[name] = Result(name, complete=False, note=tr("Очистка этого профиля прервалась.", "Cleanup stopped for this profile."))
    progress(total or 1, total or 1, tr("Готово", "Done"))
    return list(outcomes.values())
