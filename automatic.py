"""Persistent preferences and status for the routing worker."""
from dataclasses import dataclass
import json

from gate import ENV
from i18n import tr

PREFS = ENV / "automatic.json"
STATUS = ENV / "background.json"
PURGING = ENV / "browser-cleanup.lock"
FAILURES = {
    "config": ("Параметры профиля не поддерживаются", "Unsupported profile settings"),
    "core": ("Xray не запустился", "Xray did not start"),
    "job": ("Windows не разрешила запустить изолированный Xray", "Windows blocked the isolated Xray process"),
    "listener": ("Xray не открыл локальный порт", "Xray did not open a local port"),
    "timeout": ("Сервер не ответил на проверку", "The server did not respond"),
    "tls": ("Сбой при проверке сертификата", "Certificate check failed"),
    "network": ("Нет HTTPS-соединения через сервер", "The server could not establish an HTTPS connection"),
    "pending": ("Проверка…", "Checking…"),
}


def failure(reason, default=""):
    return tr(*FAILURES[reason]) if reason in FAILURES else default


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data), encoding="utf-8")
    temp.replace(path)


def preferences():
    if not PREFS.exists():
        return set(), None
    data = read_json(PREFS)
    approved = {tuple(item) for item in data["approved"]}
    priority = tuple(data["priority"]) if data.get("priority") else None
    return approved, priority if priority in approved else None


@dataclass(frozen=True)
class Route:
    upstream: tuple
    pid: int
