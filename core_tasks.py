"""Short jobs the Rust core (yaytsegate-core.exe) hands to this exe while they are not ported yet.

`Yaytsegate.exe --core-task <name> [argument]`. Started before the window code is imported, so a job
that shows nothing loads no Qt. The answer is one line on the pipe the core gave (see `answer`).
"""
import ctypes
import json
import sys
from pathlib import Path

CORE = "yaytsegate-core.exe"


def answer(text, which=-11):
    """Write to the core's pipe (a windowed exe has no sys.stdout)."""
    data = (str(text) + "\n").encode("utf-8")
    kernel = ctypes.WinDLL("kernel32")
    kernel.GetStdHandle.restype = ctypes.c_void_p
    handle = kernel.GetStdHandle(which)
    if handle and handle != ctypes.c_void_p(-1).value:
        written = ctypes.c_ulong(0)
        kernel.WriteFile(ctypes.c_void_p(handle), data, len(data), ctypes.byref(written), None)


def log(area, text):
    try:
        import diagnostics
        diagnostics.log(area, text)
    except Exception:
        pass


# ------------------------------------------------------------------ handing the background to the core

def core_exe():
    import os
    if os.environ.get("YG_CORE"):
        return Path(os.environ["YG_CORE"])
    candidate = Path(sys.executable).with_name(CORE)
    return candidate if getattr(sys, "frozen", False) and candidate.is_file() else None


def core_suits():
    """The core handles v2rayN only for now; other clients keep the Python background."""
    import gate
    if (gate.ENV / "python-background").exists():
        return False
    try:
        import clients
        return isinstance(clients.active(clients.discover(30.0)), clients.V2rayN)
    except Exception:
        return False


def run_core(exe):
    """Run the core and wait for it with almost no memory: the scheduled task keeps running while we wait,
    and stopping the task ends the core with us (same job)."""
    import subprocess
    process = subprocess.Popen([str(exe)], close_fds=True, creationflags=0x08000000)
    kernel = ctypes.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.K32EmptyWorkingSet.argtypes = [ctypes.c_void_p]
    kernel.K32EmptyWorkingSet(kernel.GetCurrentProcess())
    return process.wait()


# ------------------------------------------------------------------ jobs

def start_vpn():
    import client_autostart
    client_autostart.start_quietly(lambda text: log("vpn", text))


def lists():
    import privacy_guard
    settings = privacy_guard.settings()
    if settings["block_trackers"] or settings["clean_links"]:
        import filter_lists
        log("lists", str(filter_lists.refresh()))


def forget_old():
    import privacy_guard
    privacy_guard.forget_old()


def cleanup():
    import site_cleanup
    site_cleanup.run_due()


def risk_check(port):
    """Ask the VPN's exit country; answer {"risk": text, "zone": iana} (empty when the clocks agree)."""
    import risk_check as risks
    risks.refresh(int(port))
    answer(json.dumps({"risk": risks.current() or "", "zone": risks.zone_name()}, ensure_ascii=False))


def risk_dialog(item):
    """The leak risk question; answers "open" when the user accepts the risk for this rule."""
    import link_router
    import routing_rules
    import zone_browser
    from PySide6.QtWidgets import QApplication
    from i18n import tr
    import settings_app
    from widgets import show_dialog
    item = json.loads(item)
    app = QApplication.instance() or settings_app.create_application()
    app.setQuitOnLastWindowClosed(False)
    zone = item.get("zone", "")
    actions = (("cancel", tr("Не открывать", "Don't open")), ("open", tr("Открыть всё равно", "Open anyway")))
    rule = next((r for r in routing_rules.load() if r.id == item["rule"]), None) if zone else None
    browser = getattr(rule, "browser", None) or link_router.fallback()
    if zone and zone_browser.supported(browser):
        actions += (("fix", tr("Открыть с поясом страны VPN", "Open with the VPN country's zone")),)
    else:
        zone = ""
    choice = show_dialog(None, tr("Риск утечки", "Leak risk"),
                         tr(f"«{item['name']}» ждёт твоего ответа", f"“{item['name']}” waits for your answer"),
                         item["risk"], actions=actions, default="fix" if zone else "cancel", on_top=True)
    if choice == "fix":
        zone_browser.launch(browser, item["url"], rule, zone)
    elif choice == "open":
        answer("open")
        link_router.open_url(item["url"])


def update():
    """One look for an update. Installs it quietly when the window is closed; answers
    "installing <version>", "available <version>" or nothing."""
    import automatic
    import gate
    import integration
    import updates
    from PySide6.QtCore import QLockFile
    record = integration.state()
    if not getattr(sys, "frozen", False) or not record or not record.get("ready"):
        return
    if Path(record["exe"]).resolve() != Path(sys.executable).resolve():
        return
    cache = gate.ENV / "updates"
    try:
        pending = updates.get_update(cache)
        (cache / "update-error.txt").unlink(missing_ok=True)
    except Exception as error:
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "update-error.txt").write_text(str(error), encoding="utf-8")
        return
    if not pending:
        return
    name = pending.tag.removeprefix(updates.TAG_PREFIX)
    lock = QLockFile(str(gate.ENV / "settings.lock"))
    lock.setStaleLockTime(0)
    if automatic.PURGING.exists() or not lock.tryLock(0):
        answer("available " + name)
        return
    lock.unlock()
    try:
        updates.schedule(pending)
    except Exception as error:
        log("update", f"{type(error).__name__}: {error}")
        answer("available " + name)
        return
    answer("installing " + name)


def install_update():
    """From the tray menu: ask, then restart into the downloaded update."""
    import gate
    import product
    import updates
    import settings_app
    from i18n import tr
    from widgets import alert, confirm
    settings_app.create_application()
    pending = updates.get_update(gate.ENV / "updates")
    if not pending:
        return
    name = pending.tag.removeprefix(updates.TAG_PREFIX)
    if confirm(None, product.NAME, tr(f"Перезапустить {product.NAME} и установить {name}?",
                                      f"Restart {product.NAME} and install {name}?"),
               action=tr("Перезапустить и обновить", "Restart and update")):
        try:
            updates.schedule(pending)
        except Exception as error:
            alert(None, product.NAME, str(error))


def confirm_off():
    """From the tray menu: ask, then turn Yaytsegate off (the core gives the proxy back)."""
    import product
    import settings_app
    from i18n import tr
    from widgets import confirm
    settings_app.create_application()
    if confirm(None, product.NAME, tr(f"Выключить {product.NAME}?", f"Turn {product.NAME} off?"),
               tr("Сайты и приложения из правил будут работать как обычно, без своего сервера, строгий "
                  "режим выключится. Включить снова можно в окне Яйцегейта.",
                  "Rule sites and apps will work as usual without their server and strict mode turns off. "
                  "You can turn it back on in the Yaytsegate window."),
               action=tr("Выключить", "Turn off"), danger=True):
        answer("off")


JOBS = {"start-vpn": start_vpn, "lists": lists, "forget-old": forget_old, "cleanup": cleanup,
        "risk-check": risk_check, "risk-dialog": risk_dialog, "update": update,
        "install-update": install_update, "confirm-off": confirm_off}


def main(args):
    if not args or args[0] not in JOBS:
        answer("unknown job", -12)
        return 2
    try:
        JOBS[args[0]](*args[1:])
    except Exception as error:
        log("core task", f"{args[0]}: {type(error).__name__}: {error}")
        answer(f"{type(error).__name__}: {error}", -12)
        return 1
    return 0
