"""Per-site browser cleanup: cookies before a site opens and its cache on a schedule."""
from pathlib import Path
import threading
import time

import automatic
from gate import ENV, Closed
from i18n import tr
import routing_rules

SCHEDULE = ENV / "cache-schedule.json"
CHECK_EVERY = 300  # seconds between looks at the schedule
DAY = 86400
STATE = {"checked": 0.0, "thread": None}


def only(domain, *, cookies="keep", cache="keep"):
    """A cleanup policy that touches nothing but this one site."""
    import privacy_cleanup
    return privacy_cleanup.CleanupPolicy("keep", "keep", (privacy_cleanup.SiteRule(domain, cookies, cache),))


def browser_of(executable):
    import browser_setup
    wanted = Path(executable).resolve()
    for browser, path in browser_setup.discover():
        try:
            if Path(path).resolve() == wanted:
                return browser, Path(path)
        except OSError:
            continue
    return None


def opening_browser(rule):
    """The browser a site rule opens in: its own, the link router's, or Windows' default."""
    import global_mode
    import link_router
    chosen = rule.browser or (link_router.fallback() if link_router.active() else None)
    if chosen:
        found = browser_of(chosen)
        if found:
            return found
    return global_mode.choose_default_browser()


def clean_cookies_before_open(rule):
    if rule.isolated:
        import site_profiles
        site_profiles.reset(rule)  # its own profile: start it afresh
        return
    import privacy_cleanup
    browser, executable = opening_browser(rule)
    profiles = list(dict.fromkeys(privacy_cleanup.profiles_for(browser, executable)))
    if not profiles:
        raise Closed(tr("У браузера не найдены профили, в которых можно безопасно очистить cookies.",
                        "No supported profiles were found for this browser."))
    result = privacy_cleanup.clean_browser(browser, executable, profiles,
                                           only(routing_rules.site_domain(rule.target), cookies="clear"),
                                           lambda *_: None)
    if not result.complete:
        raise Closed(result.note or tr("Очистка cookies не завершилась.", "Cookie cleanup did not finish."))


def cache_browsers(rule):
    """Where a site's cache is cleared: its own browser, or every browser on the computer."""
    import browser_cache
    if rule.browser:
        found = browser_of(rule.browser)
        return [found] if found else []
    return browser_cache.browsers()


def record():
    try:
        data = automatic.read_json(SCHEDULE) if SCHEDULE.exists() else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def due(rules, last, now):
    """Rules whose cache is due; rules seen for the first time start their period now."""
    ready, fresh = [], {}
    for rule in rules:
        if rule.kind != "site" or not rule.cache_days:
            continue
        stamp = last.get(rule.id)
        if not isinstance(stamp, (int, float)):
            fresh[rule.id] = now
        elif now - stamp >= rule.cache_days * DAY:
            ready.append(rule)
    return ready, fresh


def clear_site_cache(rule):
    """True when every target browser was closed and got cleaned."""
    import browser_cache
    import privacy_cleanup
    if rule.isolated:
        import site_profiles
        return site_profiles.clear_cache(rule)
    policy = only(routing_rules.site_domain(rule.target), cache="clear")
    complete = True
    for browser, executable in cache_browsers(rule):
        if any(privacy_cleanup.browser_processes(executable)):
            complete = False  # never close a browser the user is working in: try again later
            continue
        try:
            browser_cache.clean(browser, executable, lambda *_: None, exceptions=policy)
        except ValueError:
            continue  # no profiles, or the browser started meanwhile
        except OSError:
            complete = False
    return complete


def run_due():
    try:
        rules = routing_rules.load()
    except (OSError, ValueError, KeyError, TypeError):
        return
    last = record()
    now = time.time()
    ready, fresh = due(rules, last, now)
    changed = dict(fresh)
    for rule in ready:
        if automatic.PURGING.exists():
            break
        if clear_site_cache(rule):
            changed[rule.id] = time.time()
    known = {rule.id for rule in rules if rule.kind == "site" and rule.cache_days}
    if changed or set(last) - known:
        merged = {key: value for key, value in {**last, **changed}.items() if key in known}
        try:
            automatic.write_json(SCHEDULE, merged)
        except OSError:
            pass


def tick():
    """Called from the background loop; does the slow work on its own thread."""
    now = time.monotonic()
    worker = STATE["thread"]
    if now - STATE["checked"] < CHECK_EVERY or (worker and worker.is_alive()):
        return
    STATE["checked"] = now
    STATE["thread"] = threading.Thread(target=run_due, name="cache-schedule", daemon=True)
    STATE["thread"].start()
