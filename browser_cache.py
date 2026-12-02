"""Clear the selected browser's HTTP cache while keeping configured exceptions."""
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import struct
import subprocess
import time

import browser_setup
from i18n import tr
import privacy_cleanup as privacy

GECKO = {"Firefox": "Mozilla/Firefox", "LibreWolf": "librewolf", "Waterfox": "Waterfox"}
EXTENSION = Path(__file__).with_name("assets") / "cache_extension"
EXTENSION_URL = "chrome-extension://fejaeincelbmjinfkalfbogekhmmdkeh/clear.html"
URL_ORIGIN = re.compile(rb"https?://[a-z0-9.-]{1,253}(?::[0-9]{1,5})?", re.I)
PARTITIONED_KEY = re.compile(rb"[01]/[0-9]+/_dk_(?:s_|cn_)*(https?://[^\x00\s]{1,270}) "
                             rb"(?:[^\x00\s]{1,270} ){1,2}(https?://[a-z0-9.:-]{1,270})", re.I)
GECKO_HEADER = struct.Struct(">8I")
GECKO_CHUNK = 256 * 1024
GECKO_KEY = re.compile(r"([A-Za-z~][^\x00]*?,)?:(https?://[^\x00-\x20]+)")


def browsers():
    import product
    return sorted((item for item in browser_setup.discover() if item[0].name != product.NAME),
                  key=lambda item: item[0].name.casefold())


def gecko_entries(profile):
    yield profile.folder / "cache2" / "entries"
    relative = GECKO[profile.browser]
    roaming = Path(os.environ["APPDATA"]) / relative
    local = Path(os.environ["LOCALAPPDATA"]) / relative
    for folder in privacy.gecko_profile_paths(roaming):
        if folder.is_relative_to(roaming) and folder.resolve() == profile.folder:
            yield local / folder.relative_to(roaming) / "cache2" / "entries"


def gecko_key(file):
    with file.open("rb") as source:
        end = source.seek(0, os.SEEK_END)
        if end < GECKO_HEADER.size + 9:
            return None
        source.seek(-4, os.SEEK_END)
        offset, = struct.unpack(">I", source.read(4))
        header_at = offset + 4 + 2 * ((offset + GECKO_CHUNK - 1) // GECKO_CHUNK)
        if header_at + GECKO_HEADER.size >= end - 4:
            return None
        source.seek(header_at)
        version, *_, length, flags = GECKO_HEADER.unpack(source.read(GECKO_HEADER.size))
        if version not in (2, 3, 4) or flags & 1 or not 0 < length < min(65536, end - 4 - source.tell()):
            return None
        raw = source.read(length)
        if source.read(1) != b"\x00" or hashlib.sha1(raw).hexdigest() != file.name.casefold():
            return None
    return GECKO_KEY.fullmatch(raw.decode("utf-8", errors="replace"))


def clean_gecko(profile, exceptions=()):
    policy = privacy.as_policy(exceptions)
    removed = skipped = 0
    roots = {path.resolve() for path in gecko_entries(profile) if path.is_dir()}
    for root in roots:
        for file in root.iterdir():
            if not re.fullmatch(r"[a-fA-F0-9]{40}", file.name) or file.is_symlink() or not file.is_file():
                continue
            try:
                key = gecko_key(file)
                if key is None or not privacy.host(key[2]):
                    skipped += 1
                elif policy.removes("cache", privacy.host(key[2]), key[1]):
                    file.unlink()
                    removed += 1
            except (OSError, struct.error):
                skipped += 1
    return removed, skipped


def protected_origins(profile, exceptions):
    if not exceptions:
        return set()
    origins = privacy.chromium_sites(profile, exceptions)
    cache = profile.folder / "Cache" / "Cache_Data"
    if not cache.is_dir():
        return origins
    for file in cache.iterdir():
        if file.is_symlink() or not file.is_file():
            continue
        # HTTP cache keys also contain embedded-resource origins absent from history.
        with file.open("rb") as data:
            tail = b""
            while block := data.read(256 * 1024):
                chunk = tail + block
                for match in URL_ORIGIN.finditer(chunk):
                    address = match[0].decode("ascii").lower()
                    if privacy.related(privacy.host(address), exceptions):
                        origins.add(address)
                for match in PARTITIONED_KEY.finditer(chunk):
                    if privacy.related(privacy.host(match[1].decode("ascii", errors="replace")), exceptions):
                        origins.add(match[2].decode("ascii").lower())
                tail = chunk[-1200:]
    return origins


def chromium_scope(profile, policy):
    """removeCache filter: {"excludeOrigins": ...} when clearing by default, {"origins": ...} otherwise."""
    def explicit(origin, action):
        rule = policy.site(privacy.host(origin))
        return rule is not None and rule.cache == action

    if policy.cache == "clear":
        keep = protected_origins(profile, policy.domains("cache", "keep"))
        return {"excludeOrigins": sorted(origin for origin in keep if not explicit(origin, "clear"))}
    clear = protected_origins(profile, policy.domains("cache", "clear"))
    return {"origins": sorted(origin for origin in clear if not explicit(origin, "keep"))}


def clean_chromium(profile, exceptions=()):
    if profile.browser == "Chrome" or profile.chromium_root is None:
        return False
    scope = chromium_scope(profile, privacy.as_policy(exceptions))
    if "origins" in scope and not scope["origins"]:
        return True
    if any(privacy.browser_processes(profile.executable)):
        return False
    pipe = privacy.ChromiumDataPipe(profile, EXTENSION)
    try:
        target = pipe.call("Target.createTarget", {"url": EXTENSION_URL}, timeout=15)["targetId"]
        session = pipe.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        ready = {"expression": f"location.href === {json.dumps(EXTENSION_URL)} && !!globalThis.chrome?.browsingData",
                 "returnByValue": True}
        for _ in range(20):
            state = pipe.call("Runtime.evaluate", ready, session=session)
            if state.get("result", {}).get("value") is True:
                break
            time.sleep(.1)
        else:
            return False
        expression = ('async () => { if (location.href !== ' + json.dumps(EXTENSION_URL) +
                      ' || !globalThis.chrome?.browsingData) return false; '
                      'await chrome.browsingData.removeCache(' + json.dumps(scope) +
                      '); return true; }')
        result = pipe.call("Runtime.evaluate", {"expression": f"({expression})()", "awaitPromise": True,
                                               "returnByValue": True}, session=session, timeout=60)
        return result.get("result", {}).get("value") is True
    except (OSError, KeyError, queue.Empty):
        return False
    finally:
        pipe.close()


def clean(browser, executable, progress, *, exceptions=()):
    profiles = list(dict.fromkeys(privacy.profiles_for(browser, executable)))
    message = tr("Закройте окна выбранного браузера и дождитесь завершения загрузок. Затем повторите очистку.",
                 "Close the selected browser after its downloads finish, then retry.")
    if any(privacy.browser_processes(executable)):
        raise ValueError(message)
    if not profiles:
        raise ValueError(tr("Профили выбранного браузера не найдены.", "The selected browser's profiles could not be found."))
    completed = removed = skipped = 0
    for index, profile in enumerate(profiles):
        progress(index, len(profiles), browser.name)
        if any(privacy.browser_processes(executable)):
            raise ValueError(message)
        try:
            if browser.name in GECKO:
                count, unknown = clean_gecko(profile, exceptions)
                completed += 1
                removed += count
                skipped += unknown
            else:
                completed += clean_chromium(profile, exceptions)
        except (OSError, subprocess.SubprocessError):
            continue
    progress(len(profiles), len(profiles), browser.name)
    return completed, len(profiles), removed, skipped
