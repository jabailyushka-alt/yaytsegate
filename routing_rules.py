"""User-defined triggers for the shared v2rayN route."""
from dataclasses import asdict, dataclass
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import uuid4

import psutil

import automatic
import desktop
from gate import ENV, Closed

FILE = ENV / "routing-rules.json"


@dataclass(frozen=True)
class Rule:
    id: str
    kind: str
    name: str
    target: str
    profile: str | None = None


CLAUDE_SITE = Rule("claude-web", "site", "Claude", "https://claude.ai/")
CLAUDE_APP = Rule("claude-desktop", "package", "Claude Desktop", desktop.FAMILY)


def website(value):
    url = value.strip()
    if "://" not in url:
        url = "https://" + url
    if any(char.isspace() or ord(char) < 32 for char in url) or "\\" in url:
        raise ValueError("Укажи URL без пробелов.")
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or
            parsed.username is not None or parsed.password is not None):
        raise ValueError("Укажи ссылку http:// или https:// без логина и пароля.")
    port = parsed.port
    if port is not None and port < 1:
        raise ValueError("Порт сайта должен быть больше нуля.")
    return url


def executable(value, *, must_exist=True):
    path = Path(value.strip().strip('"'))
    if not path.is_absolute() or path.suffix.casefold() != ".exe":
        raise ValueError("Выбери локальный исполняемый файл .exe.")
    path = path.resolve()
    if not path.drive or path.drive.startswith("\\") or (must_exist and not path.is_file()):
        raise ValueError("Исполняемый файл не найден на локальном диске.")
    return str(path)


def make_rule(kind, name, target, profile=None, id=None, *, must_exist=True):
    if kind == "site":
        target = website(target)
    elif kind == "app":
        target = executable(target, must_exist=must_exist)
    elif kind != "package" or id != CLAUDE_APP.id or target != desktop.FAMILY:
        raise ValueError("Неизвестный тип правила.")
    rule_id = id or uuid4().hex
    if not re.fullmatch(r"[a-z0-9-]{1,64}", rule_id) or (profile is not None and not isinstance(profile, str)):
        raise ValueError("Некорректные параметры правила.")
    fallback = urlsplit(target).hostname if kind == "site" else Path(target).stem
    return Rule(rule_id, kind, name.strip() or fallback, target, profile or None)


def load():
    if not FILE.exists():
        return [CLAUDE_SITE, CLAUDE_APP]
    data = automatic.read_json(FILE)
    if not isinstance(data, list):
        raise ValueError("Не удалось прочитать список правил.")
    return [make_rule(item["kind"], item["name"], item["target"], item.get("profile"), item["id"],
                      must_exist=False) for item in data]


def save(rules):
    identifications = [(rule.kind, os.path.normcase(rule.target) if rule.kind == "app" else rule.target)
                       for rule in rules]
    if len(set(identifications)) != len(identifications):
        raise ValueError("Такое правило уже есть.")
    automatic.write_json(FILE, [asdict(rule) for rule in rules])


def find(id):
    for rule in load():
        if rule.id == id:
            return rule
    raise Closed("Правило больше не существует.")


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
    claude = next((rule for rule in rules if rule.kind == "package"), None)
    if claude:
        found.update((item.pid, claude) for item in desktop.processes() if desktop.main_process(item))
    return found
