"""Risks noticed before a rule site loads, so the user decides first.

Today one risk: the computer's clock is in another time zone than the VPN's exit country, which tells a
site that the visitor uses a VPN. The background part checks the exit through the VPN every few minutes;
the strict gate holds a rule site back while a risk is unanswered and the window asks the user.
"""
import threading
import time

from i18n import tr

LOCK = threading.Lock()
STATE = {"zone": None, "checked": 0.0, "port": None}
ACKED = {}            # rule id -> the risk text the user accepted
WARNINGS = []
_LAST = {}
INTERVAL = 300


def refresh(port):
    """Ask the VPN's exit country and compare time zones (runs in a background thread)."""
    import leak_check
    if not port:
        return
    try:
        info = leak_check.exit_info(port, timeout=10)
    except (OSError, ValueError):
        return
    hours = leak_check.zone_mismatch(info.get("offset"))
    zone = {"hours": hours, "iana": info.get("zone", ""), "country": info.get("country", "")} if hours else None
    with LOCK:
        STATE.update(zone=zone, checked=time.monotonic(), port=port)
    import zone_browser
    zone_browser.remember_zone(zone["iana"] if zone else "")


def due():
    return time.monotonic() - STATE["checked"] > INTERVAL


def current():
    """Text describing the open risk, or None."""
    with LOCK:
        zone = STATE["zone"]
    if not zone:
        return None
    return tr(f"Часы компьютера отличаются на {zone['hours']} ч от страны VPN ({zone['country']}). "
              "Сайт может понять, что ты заходишь через VPN. Открой его через Яйцегейт: он даст сайту пояс страны VPN.",
              f"The computer's clock is {zone['hours']} h off the VPN country ({zone['country']}). "
              "A site can tell you're using a VPN. Open it through Yaytsegate: it gives the site the VPN country's zone.")


def zone_name():
    with LOCK:
        return (STATE["zone"] or {}).get("iana", "")


def blocking(rule):
    """The risk text when this rule site should wait for the user's answer, else None."""
    risk = current()
    if not risk or ACKED.get(rule.id) == risk:
        return None
    return risk


def warn(host, rule, risk):
    now = time.monotonic()
    if now - _LAST.get(rule.id, -999) < 30:
        return
    _LAST[rule.id] = now
    with LOCK:
        WARNINGS.append({"host": host, "name": rule.name, "url": rule.target, "rule": rule.id, "risk": risk})
        del WARNINGS[:-3]


def take():
    with LOCK:
        items = list(WARNINGS)
        WARNINGS.clear()
    return items


def accept(rule_id, risk):
    ACKED[rule_id] = risk


def solved():
    """After the clock was matched: the risk is gone until the next check says otherwise."""
    with LOCK:
        STATE.update(zone=None, checked=time.monotonic())
