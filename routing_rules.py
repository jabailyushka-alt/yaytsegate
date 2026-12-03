"""User-defined triggers for the shared v2rayN route."""
from i18n import tr
from dataclasses import asdict, dataclass
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import uuid4

import psutil

import automatic
from gate import ENV, Closed

FILE = ENV / "routing-rules.json"


@dataclass(frozen=True)
class Rule:
    id: str
    kind: str
    name: str
    target: str
    profile: str | None = None
    browser: str | None = None
    clean_before: bool = False  # delete the site's cookies before opening it from Yaytsegate
    cache_days: int = 0         # clear the site's browser cache every N days (0: never)
    isolated: bool = False      # open the site in its own browser profile
    keep_server: bool = False   # with "any ticked server": stay on the first one picked (sites with accounts)
    private_only: bool = False  # the site may open only in the private browser
    parent: str | None = None   # an app: the site rule it belongs to (shown under that site)


CACHE_PERIODS = (0, 1, 3, 7, 30)


def site_domain(target):
    """youtube.com for https://www.youtube.com/watch: the domain whose cookies and cache belong to a site."""
    name = (urlsplit(target if "://" in target else "https://" + target).hostname or "").casefold().strip(".")
    return name[4:] if name.startswith("www.") else name


def website(value):
    url = value.strip()
    if "://" not in url:
        url = "https://" + url
    if any(char.isspace() or ord(char) < 32 for char in url) or "\\" in url:
        raise ValueError(tr("Укажи URL без пробелов.", "Enter a URL without spaces."))
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or
            parsed.username is not None or parsed.password is not None):
        raise ValueError(tr("Укажи ссылку http:// или https:// без логина и пароля.", "Enter an http:// or https:// URL without credentials."))
    port = parsed.port
    if port is not None and port < 1:
        raise ValueError(tr("Порт сайта должен быть больше нуля.", "The port number must be greater than zero."))
    return url


def executable(value, *, must_exist=True):
    path = Path(value.strip().strip('"'))
    if not path.is_absolute() or path.suffix.casefold() != ".exe":
        raise ValueError(tr("Выбери локальный исполняемый файл .exe.", "Choose a local .exe file."))
    path = path.resolve()
    if not path.drive or path.drive.startswith("\\") or (must_exist and not path.is_file()):
        raise ValueError(tr("Исполняемый файл не найден на локальном диске.", "The executable was not found on a local drive."))
    return str(path)


def make_rule(kind, name, target, profile=None, id=None, *, must_exist=True, browser=None, clean_before=False,
              cache_days=0, isolated=False, keep_server=False, private_only=False, parent=None):
    if kind == "site":
        target = website(target)
    elif kind == "app":
        target = executable(target, must_exist=must_exist)
    else:
        raise ValueError(tr("Неизвестный тип правила.", "Unknown rule type."))
    rule_id = id or uuid4().hex
    if kind != "site" or not isinstance(browser, str) or not browser.casefold().endswith(".exe"):
        browser = None
    if not re.fullmatch(r"[a-z0-9-]{1,64}", rule_id) or (profile is not None and not isinstance(profile, str)):
        raise ValueError(tr("Некорректные параметры правила.", "Invalid rule settings."))
    fallback = urlsplit(target).hostname if kind == "site" else Path(target).stem
    if kind != "site":
        clean_before, cache_days, isolated, private_only = False, 0, False, False
    cache_days = cache_days if isinstance(cache_days, int) and cache_days in CACHE_PERIODS else 0
    return Rule(rule_id, kind, name.strip() or fallback, target, profile or None, browser, bool(clean_before),
                cache_days, isolated is True, keep_server is True, private_only is True,
                parent if kind == "app" and isinstance(parent, str) and re.fullmatch(r"[a-z0-9-]{1,64}", parent) else None)


def load():
    if not FILE.exists():
        return []
    data = automatic.read_json(FILE)
    if not isinstance(data, list):
        raise ValueError(tr("Не удалось прочитать список правил.", "Could not read the rules."))
    return [make_rule(item["kind"], item["name"], item["target"], item.get("profile"), item["id"],
                      must_exist=False, browser=item.get("browser"), clean_before=item.get("clean_before") is True,
                      cache_days=item.get("cache_days", 0), isolated=item.get("isolated") is True,
                      keep_server=item.get("keep_server") is True, parent=item.get("parent"),
                      private_only=item.get("private_only") is True) for item in data]


def save(rules):
    identifications = [(rule.kind, os.path.normcase(rule.target) if rule.kind == "app" else rule.target)
                       for rule in rules]
    if len(set(identifications)) != len(identifications):
        raise ValueError(tr("Такое правило уже есть.", "A rule for this target already exists."))
    automatic.write_json(FILE, [asdict(rule) for rule in rules])


def find(id):
    for rule in load():
        if rule.id == id:
            return rule
    raise Closed(tr("Правило больше не существует.", "This rule no longer exists."))


def processes(rules):
    app_rules = {os.path.normcase(rule.target): rule for rule in rules if rule.kind == "app"}
    names = {Path(path).name.casefold() for path in app_rules}
    found = {}
    if names:
        user = psutil.Process().username().casefold()
        for process in psutil.process_iter(["name"]):
            if (process.info.get("name") or "").casefold() not in names:
                continue
            try:
                if process.username().casefold() != user:
                    continue
                key = os.path.normcase(str(Path(process.exe()).resolve()))
                if key in app_rules:
                    found[process.pid] = app_rules[key]
            except (psutil.Error, OSError):
                continue
    return found


def site_of(app, sites):
    """The site rule an app belongs to: the one it was added with, else a site named like the program
    (Discord.exe and discord.com, Telegram and telegram.org)."""
    by_id = {site.id: site for site in sites}
    if app.parent in by_id:
        return by_id[app.parent]
    words = {Path(app.target).stem.casefold(), app.name.casefold()}
    for site in sites:
        label = site_domain(site.target).split(".")[0]
        if len(label) >= 4 and any(label in word for word in words):
            return site
    return None
