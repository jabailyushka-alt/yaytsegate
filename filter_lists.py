"""Community lists that keep the tracker blocking and link cleaning current.

* Trackers: HaGeZi's Multi LIGHT list (github.com/hagezi/dns-blocklists, GPL-3.0), about 80 000 ad,
  tracking and telemetry domains picked so that nothing ordinary breaks.
* Links: ClearURLs rules (github.com/ClearURLs/Rules, LGPL-3.0), click and share tags of 200+ sites.

Neither list ships with Yaytsegate: both are downloaded from their authors' repositories, through the
VPN when it is up, at most once a week, and kept in the settings folder. The built-in short lists keep
working when nothing has been downloaded.

The tracker list stays a sorted block of bytes searched by halving, so the background process holds
about 2 MB instead of a set of 80 000 strings.
"""
from array import array
from bisect import bisect_left
from contextlib import closing
import json
import re
import threading
import time
from urllib.parse import unquote
from urllib.request import ProxyHandler, Request, build_opener

import automatic
import gate
import product

FOLDER = gate.ENV / "lists"
TRACKERS = FOLDER / "trackers.txt"
LINKS = FOLDER / "clearurls.json"
STATE = FOLDER / "lists.json"
SOURCES = {
    "trackers": "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/light-onlydomains.txt",
    "links": "https://raw.githubusercontent.com/ClearURLs/Rules/master/data.min.json",
}
LIMITS = {"trackers": 8 << 20, "links": 2 << 20}
WEEK = 7 * 24 * 3600
DOMAIN = re.compile(rb"^[a-z0-9_-]+(?:\.[a-z0-9_-]+)+$")
LOCK = threading.Lock()


# ------------------------------------------------------------------ download

def state():
    try:
        data = automatic.read_json(STATE) if STATE.exists() else {}
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def due(now=None):
    return (now or time.time()) - float(state().get("checked", 0) or 0) > WEEK


def fetch(url, limit):
    import updates
    request = Request(url, headers={"User-Agent": product.APP_ID})
    port = updates.vpn_port()
    handlers = [ProxyHandler({"http": f"http://127.0.0.1:{port}", "https": f"http://127.0.0.1:{port}"})] if port else []
    with closing(build_opener(*handlers).open(request, timeout=40)) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("The list is too large.")
    return data


def parse_trackers(raw):
    hosts = set()
    for line in raw.splitlines():
        line = line.strip().lower()
        if line and not line.startswith(b"#") and DOMAIN.match(line):
            hosts.add(line)
    if len(hosts) < 1000:
        raise ValueError("The tracker list looks broken.")
    return b"\n".join(sorted(hosts)) + b"\n"


def parse_links(raw):
    data = json.loads(raw.decode("utf-8"))
    providers = data.get("providers") if isinstance(data, dict) else None
    if not isinstance(providers, dict) or len(providers) < 20:
        raise ValueError("The ClearURLs rules look broken.")
    return json.dumps({"providers": providers}, ensure_ascii=False).encode("utf-8")


def refresh(force=False):
    """Download both lists when a week has passed. Returns {"trackers": count, "links": count}."""
    with LOCK:
        if not force and not due():
            return counts()
        FOLDER.mkdir(parents=True, exist_ok=True)
        errors = []
        import privacy_guard
        light = privacy_guard.settings()["light"]
        for kind, parse, target in (("trackers", parse_trackers, TRACKERS), ("links", parse_links, LINKS)):
            if light and kind == "trackers":
                drop()
                continue
            try:
                body = parse(fetch(SOURCES[kind], LIMITS[kind]))
                temporary = target.with_suffix(".tmp")
                temporary.write_bytes(body)
                temporary.replace(target)
            except (OSError, ValueError) as error:
                errors.append(f"{kind}: {error}")
        automatic.write_json(STATE, {"checked": time.time(), "errors": errors})
        _forget()
        if errors and len(errors) == 2:
            raise OSError("; ".join(errors))
        return counts()


def drop():
    """Economy mode: the big tracker list leaves the disk and memory (the built-in short list stays)."""
    try:
        TRACKERS.unlink()
    except OSError:
        pass
    _CACHE.pop("trackers", None)


def counts():
    found = {"trackers": 0, "links": 0}
    blob = _tracker_blob()
    if blob:
        found["trackers"] = len(blob[1])
    found["links"] = len(_providers())
    return found


# ------------------------------------------------------------------ trackers

_CACHE = {}


def _forget():
    _CACHE.clear()


def _tracker_blob():
    """(bytes, offsets) of the sorted list, loaded once and again after it changes on disk."""
    try:
        stamp = TRACKERS.stat().st_mtime_ns
    except OSError:
        _CACHE.pop("trackers", None)
        return None
    cached = _CACHE.get("trackers")
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        blob = TRACKERS.read_bytes()
    except OSError:
        return None
    offsets = array("I", [0])
    position = blob.find(b"\n")
    while position != -1:
        if position + 1 < len(blob):
            offsets.append(position + 1)
        position = blob.find(b"\n", position + 1)
    value = (blob, offsets)
    _CACHE["trackers"] = (stamp, value)
    return value


class _Lines:
    def __init__(self, blob, offsets):
        self.blob, self.offsets = blob, offsets

    def __len__(self):
        return len(self.offsets)

    def __getitem__(self, index):
        start = self.offsets[index]
        end = self.blob.find(b"\n", start)
        return self.blob[start:end if end != -1 else len(self.blob)]


def listed(host):
    """True when the host or one of its parent domains is on the downloaded list."""
    blob = _tracker_blob()
    if not blob:
        return False
    lines = _Lines(*blob)
    try:
        name = (host or "").casefold().strip(".").encode("idna")
    except UnicodeError:
        return False
    parts = name.split(b".")
    for start in range(len(parts) - 1):
        candidate = b".".join(parts[start:])
        index = bisect_left(lines, candidate)
        if index < len(lines) and lines[index] == candidate:
            return True
    return False


# ------------------------------------------------------------------ links

def _providers():
    try:
        stamp = LINKS.stat().st_mtime_ns
    except OSError:
        return []
    cached = _CACHE.get("links")
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        data = json.loads(LINKS.read_text(encoding="utf-8"))["providers"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    compiled = []
    for name, item in data.items():
        try:
            if item.get("completeProvider"):
                continue
            compiled.append((
                re.compile(item["urlPattern"], re.I),
                [re.compile(rule, re.I) for rule in item.get("exceptions", [])],
                [re.compile(rule, re.I) for rule in item.get("redirections", [])],
                [re.compile(f"^(?:{rule})$", re.I) for rule in item.get("rules", []) +
                 item.get("referralMarketing", [])],
                [re.compile(rule, re.I) for rule in item.get("rawRules", [])],
            ))
        except (re.error, TypeError, KeyError, AttributeError):
            continue
    _CACHE["links"] = (stamp, compiled)
    return compiled


def apply_links(url, keep_param):
    """(new url, keep(name) -> bool) for ClearURLs rules. keep_param is the caller's own test."""
    providers = _providers()
    if not providers:
        return url, keep_param
    removers = []
    for pattern, exceptions, redirections, rules, raw in providers:
        if not pattern.search(url) or any(rule.search(url) for rule in exceptions):
            continue
        for rule in redirections:
            match = rule.search(url)
            if match and match.groups() and match.group(1):
                target = unquote(match.group(1))
                if target.startswith(("http://", "https://")):
                    return apply_links(target, keep_param)
        for rule in raw:
            url = rule.sub("", url)
        removers.extend(rules)

    def keep(name):
        return keep_param(name) and not any(rule.match(name) for rule in removers)
    return url, keep
