"""Open each site in the browser chosen for it.

Yaytsegate registers itself as a browser that Windows may use for http/https links. When a link
arrives, a rule with its own browser wins; every other link goes to the user's usual browser.
"""
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit
import winreg as reg

import automatic
import browser_setup
from gate import ENV
import product

PROG_ID = product.APP_ID + "URL"
CLIENT = rf"Software\Clients\StartMenuInternet\{product.APP_ID}"
CLASSES = rf"Software\Classes\{PROG_ID}"
REGISTERED = r"Software\RegisteredApplications"
CHOICE = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\{}\UserChoice"
STATE = ENV / "link-router.json"


def ours(path):
    try:
        return Path(path).resolve() == Path(sys.executable).resolve()
    except OSError:
        return False


def browsers(max_age=browser_setup.FRESH):
    """Installed browsers except Yaytsegate itself: [(name, exe path)]."""
    return [(browser.name, str(path)) for browser, path in sorted(browser_setup.discover(max_age),
                                                                  key=lambda item: item[0].name.casefold())
            if browser.name != product.NAME and not ours(path)]


def user_choice(scheme="https"):
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, CHOICE.format(scheme)) as key:
            return str(reg.QueryValueEx(key, "ProgId")[0])
    except OSError:
        return ""


def command_of(prog_id):
    try:
        with reg.OpenKey(reg.HKEY_CLASSES_ROOT, prog_id + r"\shell\open\command") as key:
            return browser_setup.exe_from_command(reg.QueryValueEx(key, "")[0])
    except OSError:
        return None


def system_default():
    prog_id = user_choice()
    if not prog_id or prog_id == PROG_ID:
        return None
    path = command_of(prog_id)
    return str(path) if path and path.is_file() and not ours(path) else None


def settings():
    try:
        data = automatic.read_json(STATE) if STATE.exists() else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def fallback():
    """The browser for links without their own: chosen by the user, else the one Windows had before."""
    chosen = settings().get("fallback")
    if chosen and Path(chosen).is_file():
        return chosen
    current = system_default()
    if current:
        return current
    found = browsers()
    return found[0][1] if found else None


def set_fallback(path):
    automatic.write_json(STATE, {**settings(), "fallback": path})


def active():
    return user_choice("https") == PROG_ID or user_choice("http") == PROG_ID


def registered():
    try:
        reg.OpenKey(reg.HKEY_CURRENT_USER, CLIENT).Close()
        return True
    except OSError:
        return False


def launch_command():
    exe = Path(sys.executable).resolve()
    if getattr(sys, "frozen", False):
        return f'"{exe}"', str(exe)
    script = Path(__file__).with_name("settings_app.py").resolve()
    pythonw = exe.with_name("pythonw.exe")
    return f'"{pythonw if pythonw.exists() else exe}" "{script}"', str(exe)


def write(path, values):
    with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, path, 0, reg.KEY_WRITE) as key:
        for name, value in values.items():
            reg.SetValueEx(key, name, 0, reg.REG_SZ, value)


def register():
    """Offer Yaytsegate to Windows as a browser (current user only). The user then picks it in Settings."""
    if not settings().get("fallback"):
        current = system_default()
        if current:
            set_fallback(current)
    command, exe = launch_command()
    icon = f'"{exe}",0'
    write(CLASSES, {"": f"{product.NAME} URL", "URL Protocol": ""})
    write(CLASSES + r"\DefaultIcon", {"": icon})
    write(CLASSES + r"\shell\open\command", {"": f'{command} --url "%1"'})
    write(CLIENT, {"": product.NAME})
    write(CLIENT + r"\DefaultIcon", {"": icon})
    write(CLIENT + r"\shell\open\command", {"": command})
    write(CLIENT + r"\Capabilities", {"ApplicationName": product.NAME, "ApplicationIcon": icon,
                                       "ApplicationDescription": "Opens each site in its own browser"})
    write(CLIENT + r"\Capabilities\URLAssociations", {"http": PROG_ID, "https": PROG_ID})
    write(CLIENT + r"\Capabilities\StartMenu", {"StartMenuInternet": product.APP_ID})
    write(REGISTERED, {product.APP_ID: CLIENT + r"\Capabilities"})


def delete_tree(path):
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, path, 0, reg.KEY_READ | reg.KEY_WRITE) as key:
            while True:
                try:
                    child = reg.EnumKey(key, 0)
                except OSError:
                    break
                delete_tree(path + "\\" + child)
        reg.DeleteKey(reg.HKEY_CURRENT_USER, path)
    except OSError:
        pass


def unregister():
    delete_tree(CLASSES)
    delete_tree(CLIENT)
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, REGISTERED, 0, reg.KEY_WRITE) as key:
            reg.DeleteValue(key, product.APP_ID)
    except OSError:
        pass


def open_default_apps():
    os.startfile(f"ms-settings:defaultapps?registeredAppUser={product.APP_ID}")


def rule_for(url, rules, *, with_browser=False):
    """The most specific site rule that covers this link, or None."""
    import strict_gate

    host = (urlsplit(url).hostname or "").casefold()
    best, length = None, -1
    for rule in rules:
        browser = getattr(rule, "browser", None)
        if rule.kind != "site" or (with_browser and (not browser or not Path(browser).is_file())):
            continue
        domains = strict_gate.site_domains(rule)
        if strict_gate.matches(host, domains):
            own = (urlsplit(rule.target).hostname or "").casefold().removeprefix("www.")
            score = len(own) if strict_gate.matches(host, {own}) else 0
            if score > length:
                best, length = rule, score
    return best


def browser_for(url, rules):
    """The browser of the most specific site rule that covers this link, or None."""
    rule = rule_for(url, rules, with_browser=True)
    return rule.browser if rule else None


def open_url(url):
    import routing_rules

    try:
        rules = routing_rules.load()
    except (OSError, ValueError, KeyError, TypeError):
        rules = []
    import privacy_guard
    if privacy_guard.settings()["clean_links"]:
        url = privacy_guard.clean_link(url)
    rule = rule_for(url, rules)
    private = None
    if rule is not None and getattr(rule, "private_only", False):
        import browser_roles
        private = browser_roles.private_exe()
    browser = private or browser_for(url, rules) or fallback()
    if browser is None:
        raise OSError("No browser found")
    if rule is not None:
        import zone_browser
        zone = zone_browser.wanted()
        if zone and zone_browser.supported(browser):
            zone_browser.launch(browser, url, rule, zone)
            return
    if rule is not None and getattr(rule, "isolated", False):
        import site_profiles
        subprocess.Popen(site_profiles.command(browser, url, rule), close_fds=True)
        return
    subprocess.Popen([browser, url], close_fds=True)
