"""Read the live v2rayN catalog without changing its configuration."""
from i18n import tr
from contextlib import closing
from dataclasses import dataclass, replace
import hashlib
import json
import sqlite3

from gate import Closed, ENV, entry, route_identity, snapshot

FILE = ENV / "approved-profiles.json"
DISPLAY = {"Remarks", "Subid", "IsSub", "DisplayLog"}


@dataclass(frozen=True)
class Profile:
    id: str
    name: str
    group: str
    address: str
    port: int
    transport: str
    node: tuple | None
    approval: tuple
    identity: str | None


def db(root):
    path = root / "guiConfigs" / "guiNDB.db"
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.12)
    connection.row_factory = sqlite3.Row
    return closing(connection)


def profile(row):
    transport = row["Network"] or "raw"
    address, port = row["Address"] or "", row["Port"]
    node = None
    if row["ConfigType"] == 5 and row["StreamSecurity"] == "reality":
        try:
            node = entry(address, port, transport)
        except (ValueError, TypeError):
            pass
    settings = {key: row[key] for key in row.keys() if key not in DISPLAY and key != "GroupName"}
    digest = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    identity = route_identity(row["Password"] or row["Id"], row["PublicKey"], row["Sni"], row["ShortId"])
    return Profile(row["IndexId"], row["Remarks"] or address, row["GroupName"] or "",
                   address, port, transport, node if identity else None, (row["IndexId"], digest), identity)


def selected(root):
    file = root / "guiConfigs" / "guiNConfig.json"
    value = json.loads(file.read_bytes())["IndexId"]
    if not isinstance(value, str) or not value:
        raise ValueError(tr("Не выбран профиль v2rayN.", "No v2rayN profile is selected."))
    return value


def profiles(root, active_id=None):
    with db(root) as connection:
        sql = """SELECT p.*, s.Remarks AS GroupName FROM ProfileItem p
                 LEFT JOIN SubItem s ON s.Id=p.Subid"""
        if active_id is not None:
            return [profile(row) for row in connection.execute(sql + " WHERE p.IndexId=?", (active_id,))]
        sql += " LEFT JOIN ProfileExItem x ON x.IndexId=p.IndexId ORDER BY s.Sort, x.Sort, p.rowid"
        return [profile(row) for row in connection.execute(sql)]


def current(root):
    try:
        active_id = selected(root)
        result = snapshot(root)
        rows = profiles(root, active_id)
        if (len(rows) != 1 or rows[0].node != result.node or not result.identity or
                rows[0].identity != result.identity or selected(root) != active_id):
            raise Closed(tr("Профиль изменился или его маршрут не удалось подтвердить.", "The profile changed or its route could not be verified."))
        return replace(result, profile=rows[0].approval)
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, IndexError) as error:
        raise Closed(tr("Не удалось прочитать текущий профиль v2rayN.", "Could not read the active v2rayN profile.")) from error


def restore_initial(rows, legacy):
    if FILE.exists():
        return {tuple(item) for item in json.loads(FILE.read_text(encoding="utf-8"))}
    return {row.approval for node in legacy
            if len(matches := [row for row in rows if row.node == node]) == 1
            for row in matches}


def save(approvals):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(sorted(approvals), indent=2), encoding="utf-8")
    temporary.replace(FILE)
