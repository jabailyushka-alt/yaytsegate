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
    risk: str = ""
    bare_tls: bool = False   # TLS or Reality without a browser fingerprint (uTLS): easier to spot


def weak_cipher(method):
    method = (method or "").casefold()
    return bool(method) and not ("gcm" in method or "poly1305" in method or method.startswith("2022-"))


def risk(kind, stream, method="", insecure=False):
    """Why a server is weak, or "" when it is fine. kind uses v2rayN's ConfigType numbers."""
    stream = (stream or "").casefold()
    secured = stream in ("tls", "reality")
    if kind in (4, 10) and not secured:
        return tr("Без шифрования: провайдер видит, какие сайты открываются", "No encryption: your provider sees the sites you open")
    if kind == 5 and not secured:
        return tr("VLESS без TLS: трафик не зашифрован", "VLESS without TLS: traffic is not encrypted")
    if kind == 1 and not secured:
        return tr("VMess без TLS: такой трафик легко распознать", "VMess without TLS: this traffic is easy to spot")
    if kind == 3 and weak_cipher(method):
        return tr("Устаревшее шифрование Shadowsocks", "Outdated Shadowsocks encryption")
    if secured and insecure:
        return tr("Не проверяет сертификат сервера: возможна подмена", "Does not check the server certificate")
    return ""


def db(root):
    import gate
    path = gate.configs(root) / "guiNDB.db"
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.12)
    connection.row_factory = sqlite3.Row
    return closing(connection)


def profile(row):
    transport = row["Network"] or "raw"
    address, port = row["Address"] or "", row["Port"]
    settings = {key: row[key] for key in row.keys() if key not in DISPLAY and key not in ("GroupName", "GroupUrl")}
    digest = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    keys = row.keys()
    field = lambda name: row[name] if name in keys else None
    weak = risk(field("ConfigType"), field("StreamSecurity"), field("Security"),
                str(field("AllowInsecure") or "").casefold() in ("true", "1"))
    secured = str(field("StreamSecurity") or "").casefold() in ("tls", "reality")
    return Profile(row["IndexId"], row["Remarks"] or address, row["GroupName"] or "",
                   address, port, transport, (row["IndexId"], digest), weak,
                   secured and not field("Fingerprint"))


def selected(root):
    import gate
    file = gate.configs(root) / "guiNConfig.json"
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
