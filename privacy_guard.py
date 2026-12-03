"""Privacy settings around the VPN: browser leak policies, tracker list and clean links.

Browser policies live in the user's own policy keys (no administrator rights needed):

* WebRTC may only use the proxy, so a page cannot learn the real IP over UDP;
* QUIC / HTTP/3 is off, so the browser keeps its traffic on TCP, which the proxy carries.

Only values written by Yaytsegate are ever removed; a browser's own policies stay as they are.
"""
import json
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import winreg as reg

import automatic
import gate

STATE = gate.ENV / "privacy.json"
POLICIES = r"Software\Policies"
CHROMIUM = {
    "Google Chrome": r"Google\Chrome",
    "Microsoft Edge": r"Microsoft\Edge",
    "Brave": r"BraveSoftware\Brave",
    "Chromium": "Chromium",
    "Vivaldi": "Vivaldi",
    "Yandex": "YandexBrowser",
}
DWORD, TEXT = reg.REG_DWORD, reg.REG_SZ
FIREFOX = r"Mozilla\Firefox"
# Two levels. "guard" closes the leaks of the real address and place; "strict" also cuts tracking channels.
CHROMIUM_LEVELS = {
    "guard": {"WebRtcIPHandlingPolicy": (TEXT, "disable_non_proxied_udp"),  # WebRTC only through the proxy
              "QuicAllowed": (DWORD, 0),                                    # HTTP/3 over UDP would skip it
              "DefaultGeolocationSetting": (DWORD, 2)},                     # Wi-Fi location gives the real place
    "strict": {"BlockThirdPartyCookies": (DWORD, 1),
               "NetworkPredictionOptions": (DWORD, 2),                      # no preloading of pages and DNS
               "PrivacySandboxAdTopicsEnabled": (DWORD, 0),
               "PrivacySandboxSiteEnabledAdsEnabled": (DWORD, 0),
               "PrivacySandboxAdMeasurementEnabled": (DWORD, 0),
               "PrivacySandboxPromptEnabled": (DWORD, 0),
               "SearchSuggestEnabled": (DWORD, 0),
               "UrlKeyedAnonymizedDataCollectionEnabled": (DWORD, 0)},
}
FIREFOX_LEVELS = {
    "guard": {"media.peerconnection.ice.proxy_only_if_behind_proxy": True,
              "media.peerconnection.ice.default_address_only": True,
              "media.peerconnection.ice.no_host": True,
              "network.http.http3.enable": False,
              "geo.enabled": False},
    "strict": {"network.prefetch-next": False,
               "network.dns.disablePrefetch": True,
               "network.predictor.enabled": False,
               "network.http.speculative-parallel-limit": 0,
               "browser.search.suggest.enabled": False},
}
# The private browser's own options: written only for the browser picked as private.
CHROMIUM_LEVELS |= {
    "private.always_private": {"IncognitoModeAvailability": (DWORD, 2)},       # incognito only
    "private.no_saving": {"PasswordManagerEnabled": (DWORD, 0), "AutofillAddressEnabled": (DWORD, 0),
                          "AutofillCreditCardEnabled": (DWORD, 0), "SavingBrowserHistoryDisabled": (DWORD, 1)},
    "private.no_account": {"BrowserSignin": (DWORD, 0), "SyncDisabled": (DWORD, 1)},
    "private.https_only": {"HttpsOnlyMode": (TEXT, "force_enabled")},
    "private.less_tracking": dict(CHROMIUM_LEVELS["strict"]),
    "private.fingerprint": {},
}
# Firefox values follow arkenfox user.js (MIT, github.com/arkenfox/user.js).
FIREFOX_LEVELS |= {
    "private.always_private": {"browser.privatebrowsing.autostart": True},
    "private.no_saving": {"signon.rememberSignons": False, "browser.formfill.enable": False,
                          "places.history.enabled": False, "extensions.formautofill.addresses.enabled": False,
                          "extensions.formautofill.creditCards.enabled": False},
    "private.no_account": {},
    "private.https_only": {"dom.security.https_only_mode": True},
    "private.less_tracking": dict(FIREFOX_LEVELS["strict"]) | {
        "network.http.referer.XOriginTrimmingPolicy": 2, "browser.send_pings": False,
        "browser.urlbar.speculativeConnect.enabled": False, "browser.places.speculativeConnect.enabled": False,
        "network.IDN_show_punycode": True},
    # Firefox refuses privacy.resistFingerprinting through policy; FPP (Fx141+) and strict blocking are allowed.
    "private.fingerprint": {"privacy.fingerprintingProtection": True},
}
# Brave's own policies (brave-core policy_definitions), added to the Chromium values for Brave only.
BRAVE_LEVELS = {
    "strict": {"BraveRewardsDisabled": (DWORD, 1), "BraveWalletDisabled": (DWORD, 1),
               "BraveVPNDisabled": (DWORD, 1), "BraveAIChatEnabled": (DWORD, 0), "BraveNewsDisabled": (DWORD, 1),
               "BraveP3AEnabled": (DWORD, 0), "BraveStatsPingEnabled": (DWORD, 0),
               "BraveWebDiscoveryEnabled": (DWORD, 0), "BraveDeAmpEnabled": (DWORD, 1),
               "BraveDebouncingEnabled": (DWORD, 1), "BraveTrackingQueryParametersFilteringEnabled": (DWORD, 1),
               "BraveGlobalPrivacyControlEnabled": (DWORD, 1)},
    "private.no_saving": {"DefaultBraveRemember1PStorageSetting": (DWORD, 2)},      # forget a site once closed
    "private.https_only": {"DefaultBraveHttpsUpgradeSetting": (DWORD, 2)},
    "private.fingerprint": {"DefaultBraveFingerprintingV2Setting": (DWORD, 3), "BraveReduceLanguageEnabled": (DWORD, 1)},
}
BRAVE_LEVELS["private.less_tracking"] = dict(BRAVE_LEVELS["strict"]) | {
    "DefaultBraveAdblockSetting": (DWORD, 2), "DefaultBraveReferrersSetting": (DWORD, 2)}


def chromium_values(level, name):
    return CHROMIUM_LEVELS[level] | (BRAVE_LEVELS.get(level, {}) if name == "Brave" else {})
FIREFOX_VALUES = {
    "private.always_private": {}, "private.no_saving": {"DisableFormHistory": (DWORD, 1)},
    "private.no_account": {"DisableFirefoxAccounts": (DWORD, 1)}, "private.https_only": {},
    "private.less_tracking": {"DisableTelemetry": (DWORD, 1), "DisableFirefoxStudies": (DWORD, 1)},
    "private.fingerprint": {},
    "guard": {},
    "strict": {"DisableTelemetry": (DWORD, 1), "DisableFirefoxStudies": (DWORD, 1)},
}
# Values earlier versions wrote that must go: Tor Browser and Mullvad Browser read the same Firefox policy key
# (their application name is "Firefox") and any difference there makes their users stand out.
OLD_FIREFOX_VALUES = {"EnableTrackingProtection": '{"Value": true, "Cryptomining": true, "Fingerprinting": true, '
                                                  '"EmailTracking": true}'}
# Windows' own per-user settings that identify the person behind the VPN.
WINDOWS = (
    (r"Software\Microsoft\Windows\CurrentVersion\AdvertisingInfo", "Enabled", DWORD, 0),
    (r"Control Panel\International\User Profile", "HttpAcceptLanguageOptOut", DWORD, 1),
    (r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\location", "Value",
     TEXT, "Deny"),
)

# Ad and tracking hosts. A site the user has a rule for is never blocked, even when it is listed here.
TRACKERS = (
    "doubleclick.net", "googlesyndication.com", "googleadservices.com", "google-analytics.com",
    "googletagmanager.com", "googletagservices.com", "adservice.google.com", "app-measurement.com",
    "mc.yandex.ru", "mc.yandex.com", "an.yandex.ru", "yandexadexchange.net", "adfox.ru", "ads.adfox.ru",
    "top-fwz1.mail.ru", "top.mail.ru", "ad.mail.ru", "rs.mail.ru", "ads.vk.com", "ad.vk.com",
    "connect.facebook.net", "pixel.facebook.com", "an.facebook.com",
    "analytics.tiktok.com", "ads.tiktok.com", "ads-api.tiktok.com",
    "bat.bing.com", "clarity.ms", "ads.linkedin.com", "px.ads.linkedin.com", "ads-twitter.com",
    "static.ads-twitter.com", "analytics.twitter.com",
    "criteo.com", "criteo.net", "taboola.com", "outbrain.com", "scorecardresearch.com", "quantserve.com",
    "quantcount.com", "hotjar.com", "hotjar.io", "mixpanel.com", "segment.io", "cdn.segment.com",
    "amplitude.com", "adnxs.com", "rubiconproject.com", "pubmatic.com", "openx.net", "casalemedia.com",
    "adsrvr.org", "moatads.com", "doubleverify.com", "adform.net", "smartadserver.com", "teads.tv",
    "yieldmo.com", "media.net", "zedo.com", "chartbeat.com", "chartbeat.net", "newrelic.com",
    "nr-data.net", "fullstory.com", "mouseflow.com", "crazyegg.com", "omtrdc.net", "demdex.net",
    "everesttech.net", "bluekai.com", "krxd.net", "exelator.com", "tapad.com", "rlcdn.com",
    "agkn.com", "mathtag.com", "bidswitch.net", "sharethrough.com", "33across.com", "onetag-sys.com",
)
TRACKING_PARAMS = {"fbclid", "gclid", "gclsrc", "dclid", "gbraid", "wbraid", "msclkid", "yclid", "ysclid",
                   "igshid", "igsh", "mc_cid", "mc_eid", "_openstat", "twclid", "ttclid", "li_fat_id",
                   "_hsenc", "_hsmi", "mkt_tok", "vero_id", "oly_enc_id", "oly_anon_id", "rb_clickid",
                   "s_cid", "wickedid", "spm"}
TRACKING_PREFIXES = ("utm_", "pk_", "mtm_", "hsa_")
SHARE_TAGS = {"youtube.com": {"si", "pp", "feature"}, "youtu.be": {"si", "feature"},
              "instagram.com": {"igsh", "igshid"}, "x.com": {"s", "t"}, "twitter.com": {"s", "t"},
              "open.spotify.com": {"si"}, "music.youtube.com": {"si", "feature"}}


# ------------------------------------------------------------------ settings

DEFAULTS = {"browser_guard": False, "browser_strict": False, "windows_privacy": False,
            "block_trackers": False, "clean_links": True, "private_browser": "", "daily_browser": "", "stealth_browser": "",
            "private_options": {}, "guide_done": False, "light": False, "local_ai": False,
            "warn_risks": True, "guide_step": 0}


def settings():
    try:
        data = automatic.read_json(STATE) if STATE.exists() else {}
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    return {key: data.get(key, value) if isinstance(data.get(key, value), type(value)) else value
            for key, value in DEFAULTS.items()} | {key: value for key, value in data.items() if key not in DEFAULTS}


def update(**changes):
    data = settings()
    data.update(changes)
    automatic.write_json(STATE, data)
    return data


# ------------------------------------------------------------------ trackers and links

def is_tracker(host):
    """The built-in short list first, then HaGeZi's list when it has been downloaded."""
    import filter_lists
    host = (host or "").casefold().strip(".")
    return any(host == item or host.endswith("." + item) for item in TRACKERS) or filter_lists.listed(host)


def clean_link(url):
    """The same link without click and share trackers (utm_*, fbclid, gclid, YouTube's si and others)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.scheme not in ("http", "https"):
        return url
    import filter_lists
    original = url
    url, extra = filter_lists.apply_links(url, lambda _name: True)
    if url != original:
        try:
            parts = urlsplit(url)
        except ValueError:
            return original
    if not parts.query:
        return url
    host = (parts.hostname or "").casefold().removeprefix("www.").removeprefix("m.")
    share = set()
    for domain, names in SHARE_TAGS.items():
        if host == domain or host.endswith("." + domain):
            share |= names
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    kept = [(key, value) for key, value in pairs
            if key.casefold() not in TRACKING_PARAMS and key.casefold() not in share
            and not key.casefold().startswith(TRACKING_PREFIXES) and extra(key)]
    if len(kept) == len(pairs):
        return url
    return urlunsplit(parts._replace(query=urlencode(kept, doseq=True)))


# ------------------------------------------------------------------ browser policies

def _key(path, write=False):
    if write:
        return reg.CreateKeyEx(reg.HKEY_CURRENT_USER, path, 0, reg.KEY_READ | reg.KEY_SET_VALUE)
    return reg.OpenKey(reg.HKEY_CURRENT_USER, path)


def _read(path, name):
    try:
        with _key(path) as key:
            return reg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def firefox_prefs(root=POLICIES):
    raw = _read(root + "\\" + FIREFOX, "Preferences")
    text = "\n".join(raw) if isinstance(raw, list) else raw if isinstance(raw, str) else ""
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _targets(only):
    return {name: path for name, path in CHROMIUM.items() if only is None or name in only}, \
        only is None or "Firefox" in only


def level_status(level, root=POLICIES, only=None):
    """{browser: True when all of this level's settings are in place}."""
    status = {}
    chromium, firefox = _targets(only)
    for name, path in chromium.items():
        values = chromium_values(level, name)
        status[name] = bool(values) and all(_read(root + "\\" + path, value) == data
                                            for value, (_kind, data) in values.items())
    prefs = firefox_prefs(root)
    status["Firefox"] = bool(FIREFOX_LEVELS[level] or FIREFOX_VALUES[level]) and all(isinstance(prefs.get(name), dict) and prefs[name].get("Value") == value
                            for name, value in FIREFOX_LEVELS[level].items()) and \
        all(_read(root + "\\" + FIREFOX, value) == data for value, (_kind, data) in FIREFOX_VALUES[level].items())
    if not firefox:
        status.pop("Firefox")
    return status


def apply_level(level, root=POLICIES, only=None):
    chromium, firefox = _targets(only)
    for name, path in chromium.items():
        if not chromium_values(level, name):
            continue
        with _key(root + "\\" + path, write=True) as key:
            for value, (kind, data) in chromium_values(level, name).items():
                reg.SetValueEx(key, value, 0, kind, data)
    if not firefox or not (FIREFOX_LEVELS[level] or FIREFOX_VALUES[level]):
        return
    prefs = firefox_prefs(root)
    for name, value in FIREFOX_LEVELS[level].items():
        prefs[name] = {"Value": value, "Status": "locked"}
    with _key(root + "\\" + FIREFOX, write=True) as key:
        if prefs:
            reg.SetValueEx(key, "Preferences", 0, reg.REG_MULTI_SZ, [json.dumps(prefs, indent=1)])
        for value, (kind, data) in FIREFOX_VALUES[level].items():
            reg.SetValueEx(key, value, 0, kind, data)


def _drop_if_empty(path):
    """Remove a policy key Yaytsegate created once nothing is left in it."""
    try:
        with _key(path) as key:
            subkeys, values, _time = reg.QueryInfoKey(key)
        if not subkeys and not values:
            reg.DeleteKey(reg.HKEY_CURRENT_USER, path)
    except OSError:
        pass


def remove_level(level, root=POLICIES):
    """Take back only the values this level wrote; anything else in the browsers' policies stays."""
    for name, path in CHROMIUM.items():
        try:
            with _key(root + "\\" + path, write=True) as key:
                for value, (_kind, data) in chromium_values(level, name).items():
                    if _read(root + "\\" + path, value) == data:
                        reg.DeleteValue(key, value)
        except OSError:
            pass
        _drop_if_empty(root + "\\" + path)
    prefs = firefox_prefs(root)
    mine = {name for name, value in FIREFOX_LEVELS[level].items()
            if isinstance(prefs.get(name), dict) and prefs[name].get("Value") == value}
    try:
        with _key(root + "\\" + FIREFOX, write=True) as key:
            if mine:
                rest = {name: value for name, value in prefs.items() if name not in mine}
                if rest:
                    reg.SetValueEx(key, "Preferences", 0, reg.REG_MULTI_SZ, [json.dumps(rest, indent=1)])
                else:
                    reg.DeleteValue(key, "Preferences")
            for value, (_kind, data) in FIREFOX_VALUES[level].items():
                if _read(root + "\\" + FIREFOX, value) == data:
                    reg.DeleteValue(key, value)
    except OSError:
        pass
    _drop_if_empty(root + "\\" + FIREFOX)


def guard_status(root=POLICIES):
    return level_status("guard", root)


def apply_guard(root=POLICIES):
    apply_level("guard", root)


def remove_guard(root=POLICIES):
    remove_level("guard", root)


def _routed(change, allow_prompt=True):
    """Policies are read-only without administrator rights: changes go through the helper (see policy_sync)."""
    import policy_sync
    return policy_sync.run(change, allow_prompt)


def set_guard(on, root=POLICIES):
    if root == POLICIES:
        return _routed(lambda mirror: set_guard(on, mirror))
    apply_level("guard", root) if on else remove_level("guard", root)
    update(browser_guard=bool(on))


def set_strict(on, root=POLICIES):
    if root == POLICIES:
        return _routed(lambda mirror: set_strict(on, mirror))
    apply_level("strict", root) if on else remove_level("strict", root)
    update(browser_strict=bool(on))
    sync_private(root)


# ------------------------------------------------------------------ private and everyday browser

def private_levels():
    return [level for level in CHROMIUM_LEVELS if level.startswith("private.")]


def sync_private(root=POLICIES):
    """Write the private browser's options for that browser only, and take them off every other one.
    Levels share some values, so the guard and the strict level are put back afterwards."""
    if root == POLICIES:
        return _routed(lambda mirror: sync_private(mirror))
    import browser_roles
    data = settings()
    had_any = any(any(level_status(level, root).values()) for level in private_levels()
                  if CHROMIUM_LEVELS[level] or FIREFOX_LEVELS[level])
    name = data["private_browser"]
    target = browser_roles.policy_name(name)
    if not had_any and not target:
        return
    for level in private_levels():
        remove_level(level, root)
    if data["browser_guard"]:
        apply_level("guard", root)
    if data["browser_strict"]:
        apply_level("strict", root)
    if not target:
        return
    chosen = browser_roles.DEFAULT_OPTIONS | (data["private_options"] or {})
    for option, on in chosen.items():
        if on and browser_roles.supports(name, option):
            apply_level("private." + option, root, only={target})


def private_applied(root=POLICIES):
    """{option: True when it is in place for the private browser}."""
    import browser_roles
    data = settings()
    name = data["private_browser"]
    target = browser_roles.policy_name(name)
    if not target:
        return {}
    return {option: all(level_status("private." + option, root, only={target}).values())
            for option in browser_roles.OPTION_KEYS if browser_roles.supports(name, option)}


def reconcile(root=POLICIES, allow_prompt=False):
    """Bring the browser policies in line with the saved choices (after the helper is installed or updated)."""
    if root == POLICIES:
        return _routed(lambda mirror: reconcile(mirror), allow_prompt)
    data = settings()
    apply_level("guard", root) if data["browser_guard"] else remove_level("guard", root)
    apply_level("strict", root) if data["browser_strict"] else remove_level("strict", root)
    sync_private(root)


def set_roles(root=POLICIES, **changes):
    """private_browser, daily_browser (browser names) and private_options {option: bool}."""
    if root == POLICIES:
        return _routed(lambda mirror: set_roles(mirror, **changes))
    update(**changes)
    sync_private(root)


# ------------------------------------------------------------------ the everyday browser's ad blocker

# Not for Firefox: Tor Browser and Mullvad Browser read Firefox's policies and must stay without add-ons.
UBLOCK = {
    # uBlock Origin Lite from the Chrome Web Store (other stores are refused on PCs outside a domain).
    "Google Chrome": ("ddkjiahejlhfcafbddmgiahcphecmpfh",
                      {"installation_mode": "normal_installed",
                       "update_url": "https://clients2.google.com/service/update2/crx"}),
}


def _extension_settings(path):
    raw = _read(path, "ExtensionSettings")
    text = "\n".join(raw) if isinstance(raw, list) else raw if isinstance(raw, str) else ""
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError:
        return None   # someone else's broken value: leave it alone
    return data if isinstance(data, dict) else None


def _policy_path(name, root):
    return root + "\\" + (FIREFOX if name == "Firefox" else CHROMIUM.get(name, ""))


def forget_old(root=POLICIES):
    """Remove values earlier versions wrote that are no longer used."""
    if root == POLICIES:
        return _routed(lambda mirror: forget_old(mirror), allow_prompt=False)
    path = root + "\\" + FIREFOX
    try:
        with _key(path, write=True) as key:
            for value, data in OLD_FIREFOX_VALUES.items():
                if _read(path, value) == data:
                    reg.DeleteValue(key, value)
    except OSError:
        return
    _drop_if_empty(path)


def set_blocker(name, on, root=POLICIES):
    """Install (or take back) the ad blocker in this browser through its own ExtensionSettings policy.
    Only the entry Yaytsegate added is ever removed. Returns True when it is in place."""
    if root == POLICIES:
        return _routed(lambda mirror: set_blocker(name, on, mirror))
    if name not in UBLOCK:
        return False
    ident, entry = UBLOCK[name]
    path = _policy_path(name, root)
    data = _extension_settings(path)
    if data is None:
        return False
    if on:
        if ident in data:
            return True
        data[ident] = entry
    else:
        if data.get(ident) != entry:
            return False
        data.pop(ident)
    with _key(path, write=True) as key:
        if not data:
            reg.DeleteValue(key, "ExtensionSettings")
        elif name == "Firefox":
            reg.SetValueEx(key, "ExtensionSettings", 0, reg.REG_MULTI_SZ, [json.dumps(data, indent=1)])
        else:
            reg.SetValueEx(key, "ExtensionSettings", 0, TEXT, json.dumps(data))
    if not data:
        _drop_if_empty(path)
    return on


def blocker_status(name, root=POLICIES):
    if name not in UBLOCK:
        return None
    data = _extension_settings(_policy_path(name, root)) or {}
    return UBLOCK[name][0] in data


# ------------------------------------------------------------------ traces

def erase_traces(rules):
    """Delete what Yaytsegate keeps about sites that are no longer in the rules, plus checks and reports.
    Returns how many files and folders went."""
    import shutil
    import site_icons
    import site_profiles
    removed = 0
    hosts = {site_icons.host_of(rule.target) for rule in rules if rule.kind == "site"}
    keep = {site_icons.icon_path(host).name for host in hosts if host}
    if site_icons.ICONS.exists():
        for item in site_icons.ICONS.iterdir():
            if item.name not in keep:
                try:
                    item.unlink()
                    removed += 1
                except OSError:
                    pass
    ids = {rule.id for rule in rules}
    if site_profiles.ROOT.exists():
        for item in site_profiles.ROOT.iterdir():
            if item.name not in ids:
                shutil.rmtree(item, ignore_errors=True)
                removed += 1
    for name in ("exit-info.json", "exit-info.json.bak", "setup-diagnostics.txt", "selftest-report.txt",
                 "firewall-result.txt", "update-error.txt"):
        for place in (gate.ENV / name, gate.ENV / "updates" / name):
            try:
                place.unlink()
                removed += 1
            except OSError:
                pass
    import global_mode
    global_mode.forget_rules(ids)
    return removed


# ------------------------------------------------------------------ Windows

def windows_status(items=WINDOWS):
    return all(_read(path, name) == value for path, name, _kind, value in items)


def set_windows(on, items=WINDOWS):
    """Advertising ID off, the language list hidden from sites, location closed to apps.
    Turning it off restores the values the user had before."""
    backup = dict(settings().get("windows_backup") or {})
    for path, name, kind, value in items:
        slot = f"{path}|{name}"
        current = _read(path, name)
        if on:
            if slot not in backup:
                backup[slot] = current
            with _key(path, write=True) as key:
                reg.SetValueEx(key, name, 0, kind, value)
        elif current == value and slot in backup:
            with _key(path, write=True) as key:
                if backup[slot] is None:
                    reg.DeleteValue(key, name)
                else:
                    reg.SetValueEx(key, name, 0, kind, backup[slot])
            backup.pop(slot)
    update(windows_privacy=bool(on), windows_backup=backup)
