"""Persistent preferences and status for the routing worker."""
from dataclasses import dataclass
import json
import os
import threading
import time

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


def backup_of(path):
    return path.with_name(path.name + ".bak")


def read_json(path):
    """Settings survive a write cut short by an update, a crash or a power loss: the last good copy is used."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        spare = backup_of(path)
        if not spare.is_file():
            raise
        return json.loads(spare.read_text(encoding="utf-8"))


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data)
    # A name of its own per writer: the window, the tray and the background task may save at the same moment.
    temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with temp.open("w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    for attempt in range(20):
        try:
            temp.replace(path)
            break
        except PermissionError:  # another process is reading the file right now
            if attempt == 19:
                temp.unlink(missing_ok=True)
                raise
            time.sleep(.025)
    if path != STATUS:
        try:
            spare = temp.with_name(temp.name + ".bak")
            spare.write_text(text, encoding="utf-8")
            spare.replace(backup_of(path))
        except OSError:
            pass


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
