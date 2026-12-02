"""A small private log and a report the user can send to the developer when something doesn't work.

Nothing here leaves the computer by itself: the report is copied or saved only when the user asks.
Before anything is written, the user's name and home folder, IP addresses, e-mails, server addresses
and keys are masked, so the report says what happened without saying who or where.
"""
import ctypes
import json
import os
from pathlib import Path
import platform
import re
import sys
import threading
import time
import traceback

import gate
import product

FOLDER = gate.ENV / "logs"
LOG = FOLDER / "yaytsegate.log"
LIMIT = 512 * 1024
LOCK = threading.Lock()

_USER = os.environ.get("USERNAME", "")
_HOME = os.environ.get("USERPROFILE", "")
MASKS = [
    (re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"),
     lambda m: m.group(0) if m.group(0).startswith(("127.", "0.0.0.0")) else "<ip>"),
    (re.compile(r"\b(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{1,4}\b", re.I), lambda m: "<ipv6>"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), lambda m: "<email>"),
    (re.compile(r"\b(?:vless|vmess|trojan|ss|ssr|hysteria2?|hy2|tuic|wireguard)://\S+", re.I), lambda m: "<link>"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), lambda m: "<uuid>"),
    (re.compile(r"(?i)(secret|password|token|key)([\"'=: ]+)[^\s\"',;]{4,}"), lambda m: m.group(1) + m.group(2) + "<hidden>"),
]


def mask(text):
    text = str(text)
    if _HOME:
        text = re.sub(re.escape(_HOME), "%USERPROFILE%", text, flags=re.I)
    if _USER and len(_USER) > 2:
        text = re.sub(r"(?<![\w])" + re.escape(_USER) + r"(?![\w])", "<user>", text, flags=re.I)
    for pattern, replace in MASKS:
        text = pattern.sub(replace, text)
    return text


def log(area, message):
    """One masked line in the log; never raises."""
    try:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {area}: {mask(message)}\n"
        with LOCK:
            FOLDER.mkdir(parents=True, exist_ok=True)
            if LOG.exists() and LOG.stat().st_size > LIMIT:
                LOG.replace(LOG.with_suffix(".old.log"))
            with open(LOG, "a", encoding="utf-8") as handle:
                handle.write(line)
    except Exception:
        pass


def log_error(area, error):
    log(area, "".join(traceback.format_exception(type(error), error, error.__traceback__))[-3000:])


def install_hooks():
    """Unhandled errors go to the log as well as wherever they went before."""
    previous = sys.excepthook

    def hook(kind, value, trace):
        log("crash", "".join(traceback.format_exception(kind, value, trace))[-4000:])
        previous(kind, value, trace)
    sys.excepthook = hook

    def thread_hook(args):
        if args.exc_type is not SystemExit:
            log("thread", "".join(traceback.format_exception(args.exc_type, args.exc_value,
                                                             args.exc_traceback))[-4000:])
    threading.excepthook = thread_hook


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def tail(lines=250):
    text = ""
    for path in (LOG.with_suffix(".old.log"), LOG):
        try:
            text += path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    return "\n".join(text.splitlines()[-lines:])


def _safe(call, default="?"):
    try:
        return call()
    except Exception as error:
        return f"{default} ({type(error).__name__}: {mask(error)})"


def v2rayn_facts():
    import sqlite3
    root = gate.root()
    facts = {"found": gate.valid_v2ray(root), "folder": mask(root)}
    folder = gate.configs(root)
    facts["settings"] = "next to exe" if folder.parent == Path(root) else mask(folder)
    database = folder / "guiNDB.db"
    if database.is_file():
        try:
            connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.5)
            try:
                tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
                facts["tables"] = tables
                if "ProfileItem" in tables:
                    facts["profile_columns"] = [row[1] for row in connection.execute("PRAGMA table_info(ProfileItem)")]
                    facts["profiles"] = connection.execute("SELECT COUNT(*) FROM ProfileItem").fetchone()[0]
                    facts["types"] = dict(connection.execute(
                        "SELECT ConfigType, COUNT(*) FROM ProfileItem GROUP BY ConfigType").fetchall())
            finally:
                connection.close()
        except sqlite3.Error as error:
            facts["database_error"] = mask(error)
    config = folder / "guiNConfig.json"
    if config.is_file():
        try:
            data = json.loads(config.read_bytes())
            facts["config_keys"] = sorted(data)[:80] if isinstance(data, dict) else type(data).__name__
            facts["selected"] = bool(data.get("IndexId")) if isinstance(data, dict) else None
            inbound = data.get("Inbound") if isinstance(data, dict) else None
            facts["inbound_port"] = inbound[0].get("LocalPort") if isinstance(inbound, list) and inbound else None
        except (OSError, ValueError) as error:
            facts["config_error"] = mask(error)
    import catalog
    facts["catalog"] = _safe(lambda: f"{len(catalog.profiles(root))} servers read")
    facts["running"] = _safe(lambda: gate.v2ray_running(root))
    return facts


def report():
    """Everything useful for finding a problem, with personal details masked."""
    import clients
    import integration
    import routing_rules
    import strict_gate
    lines = [f"{product.NAME} {product.VERSION} ({'installed' if getattr(sys, 'frozen', False) else 'source'})",
             f"Windows {platform.version()} {platform.machine()}, admin: {is_admin()}",
             f"Language: {_safe(lambda: __import__('i18n').language())}", ""]
    lines.append("Background: " + _safe(lambda: "set up" if integration.state() else "not set up"))
    items = _safe(lambda: clients.discover(0), [])
    if isinstance(items, list):
        for item in items:
            lines.append(f"Client: {item.name} [{item.family}] running={item.running} "
                         f"exe={'yes' if item.exe else 'no'} controller={'yes' if item.controller else 'no'}"
                         f"{' locked' if item.locked else ''}")
        if not items:
            lines.append("Client: none found")
        lines.append("Chosen: " + _safe(lambda: clients.active().name))
    else:
        lines.append(f"Clients: {items}")
    lines.append("v2rayN: " + json.dumps(_safe(v2rayn_facts, {}), ensure_ascii=False, default=str))
    rules = _safe(routing_rules.load, [])
    if isinstance(rules, list):
        lines.append(f"Rules: {sum(r.kind == 'site' for r in rules)} sites, {sum(r.kind == 'app' for r in rules)} apps")
    else:
        lines.append(f"Rules: {rules}")
    lines.append("Strict: " + mask(json.dumps(_safe(strict_gate.settings, {}), default=str)))
    try:
        import firewall
        programs = firewall.wanted()
        lines.append(f"Firewall: helper={firewall.helper_state()} wanted={len(programs)} "
                     f"current={len(firewall.current())} in_sync={firewall.in_sync(programs)}")
    except Exception as error:
        lines.append(f"Firewall: {type(error).__name__}: {mask(error)}")
    try:
        import privacy_guard
        settings = privacy_guard.settings()
        lines.append("Privacy: " + ", ".join(f"{key}={value}" for key, value in settings.items()
                                             if isinstance(value, (bool, str)) and key != "windows_backup"))
    except Exception as error:
        lines.append(f"Privacy: {type(error).__name__}")
    lines += ["", "Log:", tail()]
    return mask("\n".join(lines))


def save_report(folder=None):
    folder = Path(folder or Path.home() / "Desktop")
    if not folder.is_dir():
        folder = Path.home()
    target = folder / f"Yaytsegate report {time.strftime('%Y-%m-%d %H-%M')}.txt"
    target.write_text(report(), encoding="utf-8")
    return target
