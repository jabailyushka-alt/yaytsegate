"""Read the live v2rayN catalog without changing its configuration."""
from i18n import tr
from contextlib import closing
from dataclasses import dataclass, replace
import hashlib
import json
import sqlite3

DISPLAY = {"Remarks", "Subid", "IsSub", "DisplayLog"}


@dataclass(frozen=True)
class Profile:
    id: str
    name: str
    group: str
    address: str
    port: int
    transport: str
    approval: tuple


def db(root):
    path = root / "guiConfigs" / "guiNDB.db"
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.12)
    connection.row_factory = sqlite3.Row
    return closing(connection)


def profile(row):
    transport = row["Network"] or "raw"
    address, port = row["Address"] or "", row["Port"]
    settings = {key: row[key] for key in row.keys() if key not in DISPLAY and key not in ("GroupName", "GroupUrl")}
    digest = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    return Profile(row["IndexId"], row["Remarks"] or address, row["GroupName"] or "",
                   address, port, transport, (row["IndexId"], digest))


def selected(root):
    file = root / "guiConfigs" / "guiNConfig.json"
    value = json.loads(file.read_bytes())["IndexId"]
    if not isinstance(value, str) or not value:
        raise ValueError(tr("Не выбран профиль v2rayN.", "No v2rayN profile is selected."))
    return value


def profiles(root, active_id=None):
    with db(root) as connection:
        sql = """SELECT p.*, s.Remarks AS GroupName, s.Url AS GroupUrl FROM ProfileItem p
                 LEFT JOIN SubItem s ON s.Id=p.Subid"""
        if active_id is not None:
            return [profile(row) for row in connection.execute(sql + " WHERE p.IndexId=?", (active_id,))]
        sql += " LEFT JOIN ProfileExItem x ON x.IndexId=p.IndexId ORDER BY s.Sort, x.Sort, p.rowid"
        rows = list(connection.execute(sql))
    labels = group_labels(rows)
    return [replace(profile(row), group=labels.get(row["Subid"] or "", "")) for row in rows]


def group_labels(rows):
    """Readable subscription names; repeated or default names fall back to the subscription's site."""
    from urllib.parse import urlsplit

    subs = {}
    for row in rows:
        subs.setdefault(row["Subid"] or "", (row["GroupName"] or "", row["GroupUrl"] or ""))
    names = [name for name, _url in subs.values()]
    labels = {}
    for subid, (name, url) in subs.items():
        if not subid:
            labels[subid] = tr("Свои серверы", "Own servers")
            continue
        host = (urlsplit(url).hostname or "").removeprefix("www.").removeprefix("sub.")
        generic = not name or names.count(name) > 1 or name.casefold() in ("import_sub", "default", "sub")
        labels[subid] = host if generic and host else name or host
    return labels
