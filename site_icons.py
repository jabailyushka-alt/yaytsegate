"""Site logos and the desktop apps that belong to a site.

Logos are fetched the way a browser would (through the system proxy) and cached as small PNGs.
Linked apps are found in the Start menu and in the list of installed programs.
"""
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import threading
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, build_opener

from gate import ENV

ICONS = ENV / "site-icons"
AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
LIMIT = 768 * 1024
FAILED = set()
LOCK = threading.Lock()
# Sites whose desktop app has a different name; an empty value means "no desktop app to look for".
ALIASES = {
    "t.me": "telegram", "telegram.org": "telegram", "openai.com": "chatgpt", "chatgpt.com": "chatgpt",
    "anthropic.com": "claude", "claude.ai": "claude", "discord.gg": "discord", "discordapp.com": "discord",
    "x.com": "twitter", "steampowered.com": "steam", "steamcommunity.com": "steam", "epicgames.com": "epic games",
    "whatsapp.com": "whatsapp", "music.yandex.ru": "яндекс музыка", "battle.net": "battle.net",
    "blizzard.com": "battle.net", "ea.com": "ea app", "ubisoft.com": "ubisoft connect",
    "riotgames.com": "riot client", "leagueoflegends.com": "riot client", "github.com": "github desktop",
    "google.com": "", "googleusercontent.com": "", "microsoft.com": "", "live.com": "", "yandex.ru": "",
}
BROWSERS = {"chrome.exe", "chrome_proxy.exe", "msedge.exe", "msedge_proxy.exe", "firefox.exe", "opera.exe",
            "launcher.exe", "brave.exe", "browser.exe", "vivaldi.exe", "iexplore.exe", "arc.exe", "yandex.exe"}
SKIP = re.compile(r"unins|uninstall|setup|installer|crashpad|crash_?handler|helper|updater", re.IGNORECASE)


def host_of(url):
    value = url.strip()
    if "://" not in value:
        value = "https://" + value
    host = (urlsplit(value).hostname or "").casefold().strip(".")
    return host.removeprefix("www.")


def keyword(host):
    parts = host.split(".")
    for index in range(len(parts) - 1):
        suffix = ".".join(parts[index:])
        if suffix in ALIASES:
            return ALIASES[suffix]
    if len(parts) < 2:
        return ""
    label = parts[-3] if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net") and len(parts[-1]) == 2 else parts[-2]
    return label if len(label) >= 3 else ""




# ------------------------------------------------------------------ names across alphabets

LETTERS = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                   "a b v g d e e zh z i y k l m n o p r s t u f h ts ch sh sch _ y _ e yu ya".split()))


def skeleton(text):
    """Compare names written in Cyrillic or Latin: «Яйца Cloud», "Yaytsa Cloud", yaytsacloud give one key."""
    value = "".join(LETTERS.get(char, char) for char in text.casefold()).replace("_", "")
    value = value.replace("ts", "c").replace("tz", "c").replace("y", "i").replace("j", "i").replace("w", "v")
    return re.sub(r"[^a-z0-9]", "", value)


def related(key, name):
    if not key or not name:
        return False
    if key == name:
        return True
    if len(key) >= 5 and (name.startswith(key) or (len(name) >= 5 and key.startswith(name))):
        return True
    return len(key) >= 6 and key in name


# ------------------------------------------------------------------ logos and page details

def icon_path(host):
    return ICONS / (re.sub(r"[^a-z0-9.-]", "_", host) + ".png")


def cached(url):
    host = host_of(url)
    path = icon_path(host) if host else None
    return path if path and path.exists() else None


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.icons, self.title, self.site_name, self.in_title = [], "", "", False

    def handle_starttag(self, tag, attrs):
        values = {key.casefold(): value or "" for key, value in attrs}
        if tag == "title":
            self.in_title = True
        elif tag == "meta":
            kind = (values.get("property") or values.get("name") or "").casefold()
            if kind in ("og:site_name", "application-name") and not self.site_name:
                self.site_name = values.get("content", "").strip()
        elif tag == "link":
            rel = values.get("rel", "").casefold().split()
            if ("icon" in rel or "apple-touch-icon" in rel) and values.get("href"):
                sizes = [int(n) for n in re.findall(r"(\d+)x\d+", values.get("sizes", ""))]
                score = (2 if "apple-touch-icon" in rel else 1) * 1000 + max(sizes or [32])
                self.icons.append((score, values["href"]))

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title and len(self.title) < 200:
            self.title += data


def download(url, timeout=4):
    opener = build_opener()  # system proxy, like the browser
    request = Request(url, headers={"User-Agent": AGENT, "Accept": "*/*"})
    with opener.open(request, timeout=timeout) as response:
        return response.read(LIMIT), response.geturl()


def page(url):
    """Title, site name and icon links of a page, or None."""
    address = url if "://" in url else "https://" + url
    try:
        body, final = download(address)
    except (OSError, ValueError):
        return None
    parser = Page()
    try:
        parser.feed(body.decode("utf-8", "ignore"))
    except (AssertionError, ValueError):
        pass
    head = re.split(r"\s[—–\-|·:]\s", " ".join(parser.title.split()))[0].strip()
    return {"title": head, "name": parser.site_name, "final": final,
            "icons": [urljoin(final, href) for _score, href in sorted(parser.icons, reverse=True)[:3]]}


def save_icon(host, data):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    image = QImage.fromData(data)
    if image.isNull() or image.width() < 16:
        return None
    image = image.scaled(64, 64, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    ICONS.mkdir(parents=True, exist_ok=True)
    path = icon_path(host)
    return path if image.save(str(path), "PNG") else None


def try_icons(host, addresses):
    for address in addresses:
        try:
            data, _ = download(address, timeout=3)
        except (OSError, ValueError):
            continue
        path = save_icon(host, data)
        if path:
            return path
    return None


def quick_icon(url):
    """The fastest way to a logo: the cache, then an icon service."""
    host = host_of(url)
    if not host or "." not in host:
        return None
    return cached(url) or try_icons(host, [f"https://www.google.com/s2/favicons?domain={host}&sz=64",
                                           f"https://icons.duckduckgo.com/ip3/{host}.ico"])


def fetch(url, details=None):
    """Return the cached logo for a site, downloading it first if needed; None when there is none."""
    host = host_of(url)
    if not host:
        return None
    path = quick_icon(url)
    if path:
        return path
    with LOCK:
        if host in FAILED:
            return None
    details = details if details is not None else page(url)
    path = try_icons(host, [*(details or {}).get("icons", []), f"https://{host}/favicon.ico"])
    if path is None:
        with LOCK:
            FAILED.add(host)
    return path


# ------------------------------------------------------------------ programs on this computer

PROGRAMS = {"time": 0.0, "items": []}
NOT_APPS = re.compile(r"readme|manual|help|documentation|license|website|reference|samples?$|what is new|"
                      r"redistributable|runtime|sdk|webview|cert kit|verifier|package manager|autostart|"
                      r"^about |java \d+ update|install additional", re.I)


def start_menu():
    for base in (os.environ.get("APPDATA"), os.environ.get("PROGRAMDATA")):
        if base:
            folder = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            if folder.is_dir():
                yield from folder.rglob("*.lnk")
    for desktop in (Path.home() / "Desktop", Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop",
                    Path.home() / "OneDrive" / "Desktop"):
        if desktop.is_dir():
            yield from desktop.glob("*.lnk")


WINDOWS = os.environ.get("SystemRoot", r"C:\Windows")
# Known folders Windows uses in Start menu app ids, e.g. {6D809377-...}\App\app.exe
KNOWN_FOLDERS = {
    "{6D809377-6AF0-444B-8957-A3773F02200E}": os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles"),
    "{905E63B6-C1BF-494E-B29C-65B732D3D21A}": os.environ.get("ProgramFiles"),
    "{7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E}": os.environ.get("ProgramFiles(x86)"),
    "{F7F1ED05-9F6D-47A2-AAAE-29D317C6F066}": os.environ.get("CommonProgramFiles"),
    "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}": str(Path(WINDOWS) / "System32"),
    "{D65231B0-B2F1-4857-A4CE-A8E7C6EA7D27}": str(Path(WINDOWS) / "SysWOW64"),
    "{F38BF404-1D43-42F2-9305-67DE0B28FC23}": WINDOWS,
    "{5CD7AEE2-2219-4A67-B85D-6C9CE15660CB}": str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs"),
}

START_APPS = (
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $p=@{}; "
    "try { Get-AppxPackage -ErrorAction Stop | ForEach-Object { $p[$_.PackageFamilyName]=$_.InstallLocation } } catch {}; "
    "Get-StartApps | ForEach-Object { $f=($_.AppID -split '!')[0]; "
    "[pscustomobject]@{n=$_.Name; i=$_.AppID; l=$p[$f]} } | ConvertTo-Json -Compress"
)


def start_apps():
    """Everything the Start menu search shows: [(name, app id, package folder or None)]."""
    import json
    import subprocess
    powershell = Path(WINDOWS) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    try:
        result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", START_APPS],
                                capture_output=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)
        data = json.loads(result.stdout.decode("utf-8-sig", "replace").strip() or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    if isinstance(data, dict):
        data = [data]
    return [(item.get("n") or "", item.get("i") or "", item.get("l")) for item in data if isinstance(item, dict)]


def package_executable(folder, app):
    """The .exe a Store (MSIX) app starts, read from its AppxManifest.xml."""
    from xml.etree import ElementTree
    try:
        root = ElementTree.parse(Path(folder) / "AppxManifest.xml").getroot()
    except (OSError, ElementTree.ParseError):
        return None
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] == "Application" and element.get("Id") == app:
            executable = element.get("Executable")
            return Path(folder) / executable if executable else None
    return None


def steam_libraries():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam = Path(winreg.QueryValueEx(key, "SteamPath")[0])
    except OSError:
        return []
    folders = [steam]
    try:
        text = (steam / "steamapps" / "libraryfolders.vdf").read_text(encoding="utf-8", errors="replace")
        folders += [Path(value.replace("\\\\", "\\")) for value in re.findall(r'"path"\s+"([^"]+)"', text)]
    except OSError:
        pass
    return list(dict.fromkeys(folder for folder in folders if (folder / "steamapps").is_dir()))


GAME_JUNK = re.compile(r"redist|dxsetup|prereq|crash|report|easyanticheat|battleye|dotnet|vcredist", re.I)


def steam_game(game_id, name, libraries):
    """steam://rungameid/N -> the game's main .exe."""
    for library in libraries:
        try:
            text = (library / "steamapps" / f"appmanifest_{game_id}.acf").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        match = re.search(r'"installdir"\s+"([^"]+)"', text)
        if not match:
            continue
        return main_exe(library / "steamapps" / "common" / match.group(1), name)
    return None


def main_exe(folder, name, patterns=("*.exe", "*/*.exe", "*/*/*/*.exe")):
    """The program's own .exe in its folder: named like the program, else the biggest one."""
    candidates = []
    for pattern in patterns:
        try:
            candidates += [path for path in Path(folder).glob(pattern)
                           if not SKIP.search(path.name) and not GAME_JUNK.search(str(path.relative_to(folder)))]
        except OSError:
            pass
    if not candidates:
        return None
    wanted = skeleton(name)

    def rank(path):
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        return not related(wanted, skeleton(path.stem)), -size
    return min(candidates, key=rank)


def start_app_path(app_id, folder, name, libraries):
    if "!" in app_id and folder:
        path = package_executable(folder, app_id.split("!", 1)[1])
        if path is not None and SKIP.search(path.name):
            path = main_exe(folder, name, ("*.exe", "*/*.exe")) or path
        return path
    match = re.match(r"(\{[0-9A-Fa-f-]{36}\})\\(.+)", app_id)
    if match:
        base = KNOWN_FOLDERS.get(match.group(1).upper())
        return Path(base) / match.group(2) if base else None
    match = re.fullmatch(r"steam://rungameid/(\d+)", app_id)
    if match:
        return steam_game(match.group(1), name, libraries)
    if re.match(r"[A-Za-z]:\\", app_id):
        return Path(app_id)
    return None


def squirrel(target, arguments):
    """Discord-style launchers start Update.exe --processStart App.exe; find the real app."""
    match = re.search(r"--processStart\s+\"?([^\s\"]+\.exe)", arguments, re.IGNORECASE)
    if target.name.casefold() != "update.exe" or not match:
        return target
    versions = sorted(target.parent.glob("app-*"), key=lambda folder: folder.stat().st_mtime, reverse=True)
    for folder in versions:
        if (folder / match.group(1)).exists():
            return folder / match.group(1)
    return target


def usable(path):
    return (path.suffix.casefold() == ".exe" and path.name.casefold() not in BROWSERS and
            not SKIP.search(path.name) and path.exists())


def installed_programs(max_age=600):
    """Programs from the Start menu and the installed list: [(name, exe path)], sorted by name."""
    import time
    with LOCK:
        if PROGRAMS["items"] and time.monotonic() - PROGRAMS["time"] < max_age:
            return list(PROGRAMS["items"])
    found, seen = [], set()

    def add(name, path):
        try:
            path = Path(path).resolve()
        except OSError:
            return
        key = os.path.normcase(str(path))
        if name and key not in seen and name.casefold() not in seen and usable(path):
            seen.update((key, name.casefold()))
            found.append((name, str(path)))

    import windows_shortcuts
    for link in start_menu():
        if SKIP.search(link.stem) or NOT_APPS.search(link.stem):
            continue
        try:
            target, arguments = windows_shortcuts.read(link)
        except OSError:
            continue
        add(link.stem, squirrel(target, arguments))
    libraries = None
    for name, app_id, folder in start_apps():
        if not name or SKIP.search(name) or NOT_APPS.search(name):
            continue
        if libraries is None and app_id.startswith("steam://"):
            libraries = steam_libraries()
        path = start_app_path(app_id, folder, name, libraries or [])
        if path is not None:
            add(name, path)
    import clients
    for entry in clients.uninstall_entries():
        name = entry.get("DisplayName", "").strip()
        icon = entry.get("DisplayIcon", "").split(",")[0].strip().strip('"')
        if name and icon and not NOT_APPS.search(name):
            add(name, icon)
    found.sort(key=lambda item: item[0].casefold())
    with LOCK:
        PROGRAMS.update(time=time.monotonic(), items=found)
    return list(found)


def linked_apps(url, details=None, limit=6):
    """Desktop programs that belong to a site: [(name, exe path)].

    Compares the site's address, page title and site name with program names, across Cyrillic and
    Latin spelling, so yaytsacloud.art finds «Яйца Cloud».
    """
    word = keyword(host_of(url))
    keys = {skeleton(word)} if word else set()
    for text in ((details or {}).get("title", ""), (details or {}).get("name", "")):
        if text and len(text) <= 40:
            keys.add(skeleton(text))
    keys.discard("")
    if not keys:
        return []
    found = []
    for name, exe in installed_programs():
        names = (skeleton(name), skeleton(Path(exe).stem))
        if any(related(key, candidate) for key in keys for candidate in names):
            found.append((name, exe))
            if len(found) >= limit:
                break
    return found


def package_logo(exe):
    """A Store app's own logo picture; the shell adds a lock badge to icons of files in WindowsApps."""
    from xml.etree import ElementTree
    path = Path(exe)
    if "windowsapps" not in str(path).casefold():
        return None
    folder = next((parent for parent in path.parents if (parent / "AppxManifest.xml").is_file()), None)
    if folder is None:
        return None
    try:
        root = ElementTree.parse(folder / "AppxManifest.xml").getroot()
    except (OSError, ElementTree.ParseError):
        return None
    names = []
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "VisualElements":
            names += [element.get("Square150x150Logo"), element.get("Square44x44Logo")]
        elif tag == "Logo" and element.text:
            names.insert(0, element.text)
    best = None
    for name in filter(None, names):
        relative = Path(name.replace("\\", "/"))
        candidates = [folder / relative] + list((folder / relative.parent).glob(relative.stem + ".*" + relative.suffix))
        for candidate in candidates:
            if not candidate.is_file() or "contrast-" in candidate.name or "unplated" in candidate.name:
                continue
            size = candidate.stat().st_size
            if best is None or size > best[0]:
                best = (size, candidate)
        if best:
            break
    return best[1] if best else None
