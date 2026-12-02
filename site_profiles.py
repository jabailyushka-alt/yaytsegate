"""A browser profile of its own for a site: its cookies, storage and cache never meet other sites.

Chromium browsers get a separate --user-data-dir; Firefox gets -profile with settings that also
hide the time zone and the usual fingerprint details and keep WebRTC on the proxy.
"""
from pathlib import Path
import shutil

from gate import ENV, Closed
from i18n import tr

ROOT = ENV / "profiles"
FIREFOX_LIKE = {"firefox.exe", "librewolf.exe", "waterfox.exe", "floorp.exe", "zen.exe", "mullvadbrowser.exe"}
FIREFOX_SETTINGS = {
    "privacy.resistFingerprinting": True,          # also reports UTC as the time zone
    "privacy.resistFingerprinting.letterboxing": True,
    "media.peerconnection.ice.proxy_only_if_behind_proxy": True,
    "media.peerconnection.ice.default_address_only": True,
    "media.peerconnection.ice.no_host": True,
    "network.http.http3.enable": False,
    "geo.enabled": False,
    "privacy.spoof_english": 2,                    # English page language, like most visitors
    "network.prefetch-next": False,
    "network.dns.disablePrefetch": True,
    "network.predictor.enabled": False,
    "browser.search.suggest.enabled": False,
    "privacy.trackingprotection.enabled": True,
    "privacy.trackingprotection.fingerprinting.enabled": True,
    "browser.shell.checkDefaultBrowser": False,
    "browser.aboutwelcome.enabled": False,
    "datareporting.policy.dataSubmissionEnabled": False,
    "toolkit.telemetry.enabled": False,
    "app.normandy.enabled": False,
}
CHROMIUM_CACHE = ("Default/Cache", "Default/Code Cache", "Default/GPUCache", "GrShaderCache", "ShaderCache",
                  "Default/Service Worker/CacheStorage")
FIREFOX_CACHE = ("cache2", "startupCache", "thumbnails")
LOCKS = ("lockfile", "SingletonLock", "parent.lock")


def folder(rule):
    return ROOT / rule.id


def firefox_like(browser):
    return Path(browser).name.casefold() in FIREFOX_LIKE


def user_js(settings=FIREFOX_SETTINGS):
    lines = []
    for name, value in settings.items():
        text = "true" if value is True else "false" if value is False else repr(value)
        lines.append(f'user_pref("{name}", {text});')
    return "\n".join(lines) + "\n"


def command(browser, url, rule):
    """How to start the browser with the site's own profile."""
    place = folder(rule)
    place.mkdir(parents=True, exist_ok=True)
    if firefox_like(browser):
        (place / "user.js").write_text(user_js(), encoding="utf-8")
        return [browser, "-profile", str(place), "-no-remote", url]
    return [browser, f"--user-data-dir={place}", "--no-first-run", "--no-default-browser-check",
            "--webrtc-ip-handling-policy=disable_non_proxied_udp", "--force-webrtc-ip-handling-policy",
            "--disable-quic", "--lang=en-US", "--accept-lang=en-US,en", "--disable-background-networking",
            url]


def in_use(rule):
    return any(_locked(folder(rule) / name) for name in LOCKS)


def _locked(path):
    """A running browser keeps its lock file open; a leftover one from a closed browser can be removed."""
    if not path.exists():
        return False
    try:
        path.unlink()
        return False
    except OSError:
        return True


def reset(rule):
    """A fresh profile before the site opens: new cookies, nothing stored from before."""
    place = folder(rule)
    if not place.exists():
        return
    if in_use(rule):
        raise Closed(tr("Сайт уже открыт в своём профиле. Закрой это окно браузера и открой сайт снова.",
                        "The site is already open in its own profile. Close that browser window and try again."))
    shutil.rmtree(place, ignore_errors=True)


def clear_cache(rule):
    """True when the cache was cleared (or there was none); False while the profile is open."""
    place = folder(rule)
    if not place.exists():
        return True
    if in_use(rule):
        return False
    for name in CHROMIUM_CACHE + FIREFOX_CACHE:
        shutil.rmtree(place / name, ignore_errors=True)
    return True


def remove(rule_id):
    shutil.rmtree(ROOT / rule_id, ignore_errors=True)
