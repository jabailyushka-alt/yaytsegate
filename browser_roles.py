"""Three browsers with three jobs, from comfortable to invisible:

* every day (Firefox): mail, social networks, YouTube with your accounts;
* private (Brave): searches and sites you don't want tied to you, always incognito;
* maximum stealth (Tor Browser): through the Tor network, nearly impossible to trace, slow.

Browsers that are not installed yet can be installed with winget, Windows' own package manager:
it downloads from the publisher's site and checks the file's hash before installing.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess

import browser_setup
from i18n import tr

# browser_setup's names -> the policy names privacy_guard writes for
POLICY_NAMES = {"Chrome": "Google Chrome", "Edge": "Microsoft Edge", "Brave": "Brave", "Chromium": "Chromium",
                "Vivaldi": "Vivaldi", "Яндекс Браузер": "Yandex", "Firefox": "Firefox"}
# already private by design: nothing to write for them
PRIVATE_BY_DESIGN = {"Mullvad Browser", "Tor Browser", "LibreWolf"}
FIREFOX_FAMILY = {"Firefox", "LibreWolf", "Waterfox", "Tor Browser", "Mullvad Browser"}


@dataclass(frozen=True)
class Offer:
    name: str
    winget: str
    role: str            # "private", "daily", "stealth" or "both"
    ru: str
    en: str
    site: str
    any_folder: bool = True   # the installer accepts a folder of the user's choice


OFFERS = (
    Offer("Mullvad Browser", "MullvadVPN.MullvadBrowser", "private",
          "Сделан вместе с создателями Tor: у всех пользователей одинаковый «отпечаток», поэтому сайту не за что "
          "зацепиться. История и cookies стираются при закрытии. Работает через твой VPN.",
          "Made with the Tor Project: every user has the same fingerprint, so a site has nothing to latch onto. "
          "History and cookies are wiped on exit. Works through your VPN.", "https://mullvad.net/browser"),
    Offer("LibreWolf", "LibreWolf.LibreWolf", "private",
          "Firefox без телеметрии, со встроенным блокировщиком рекламы и защитой от отпечатка браузера.",
          "Firefox without telemetry, with a built-in ad blocker and fingerprint protection.",
          "https://librewolf.net"),
    Offer("Brave", "Brave.Brave", "both",
          "Похож на Chrome, но сам блокирует рекламу, трекеры и сбор отпечатка. Расширения Chrome работают.",
          "Feels like Chrome but blocks ads, trackers and fingerprinting itself. Chrome extensions work.",
          "https://brave.com", any_folder=False),
    Offer("Firefox", "Mozilla.Firefox", "daily",
          "Удобный повседневный браузер от некоммерческой Mozilla. Яйцегейт закроет в нём утечки адреса.",
          "A comfortable everyday browser from non-profit Mozilla. Yaytsegate closes its address leaks.",
          "https://www.mozilla.org/firefox"),
    Offer("Tor Browser", "TorProject.TorBrowser", "stealth",
          "Максимальная анонимность через сеть Tor, а не через VPN. Медленный, многие сайты просят капчу.",
          "Maximum anonymity through the Tor network rather than the VPN. Slow; many sites ask for captchas.",
          "https://www.torproject.org"),
)


@dataclass(frozen=True)
class Tier:
    key: str             # "daily", "private" or "stealth": also the settings key <key>_browser
    browser: str         # the suggested browser
    alternatives: tuple  # other browsers that fit the job


TIERS = (
    Tier("daily", "Firefox", ("Firefox", "Chrome", "Edge", "Brave", "Vivaldi", "Яндекс Браузер", "Opera")),
    Tier("private", "Brave", ("Brave", "LibreWolf", "Mullvad Browser")),
    Tier("stealth", "Tor Browser", ("Tor Browser", "Mullvad Browser")),
)


def tier_text(key):
    """(title, one line) for a tier, in the current language."""
    return {
        "daily": (tr("Повседневный", "Everyday"),
                  tr("Почта, соцсети, YouTube под своими аккаунтами", "Mail, social networks, YouTube with your accounts")),
        "private": (tr("Приватный", "Private"),
                    tr("Поиск и сайты без аккаунтов. Всегда инкогнито", "Searches and sites without accounts. Always incognito")),
        "stealth": (tr("Максимально скрытный", "Maximum stealth"),
                    tr("Через сеть Tor: медленно, но почти не отследить", "Through Tor: slow, but nearly untraceable")),
    }[key]


def advice(tier, name):
    """(recommended, short reason) for a browser in this role."""
    notes = {
        "daily": {"Firefox": (True, tr("Рекомендуем: открытый код, мало телеметрии", "Recommended: open source, little telemetry")),
                  "Brave": (True, tr("Хорошо: сам блокирует рекламу", "Good: blocks ads by itself")),
                  "Vivaldi": (True, tr("Подходит", "Fits")),
                  "Chrome": (False, tr("Подходит, но Google видит много", "Fits, but Google sees a lot")),
                  "Edge": (False, tr("Подходит, но Microsoft видит много", "Fits, but Microsoft sees a lot")),
                  "Яндекс Браузер": (False, tr("Не рекомендуем: много данных уходит Яндексу", "Not recommended: a lot goes to Yandex")),
                  "Opera": (False, tr("Не рекомендуем: закрытый код, много телеметрии", "Not recommended: closed, much telemetry"))},
        "private": {"Brave": (True, tr("Рекомендуем: защита от отпечатка и рекламы из коробки", "Recommended: fingerprint and ad protection built in")),
                    "Mullvad Browser": (True, tr("Отлично: одинаковый отпечаток у всех, как в Tor", "Great: everyone looks the same, like Tor")),
                    "LibreWolf": (True, tr("Хорошо: Firefox без телеметрии", "Good: Firefox without telemetry"))},
        "stealth": {"Tor Browser": (True, tr("Рекомендуем: сеть Tor, лучший уровень скрытности", "Recommended: the Tor network, the best stealth")),
                    "Mullvad Browser": (True, tr("Хорошо, но без сети Tor", "Good, but without the Tor network"))},
    }
    return notes.get(tier, {}).get(name, (False, ""))


def offer(name):
    return next((item for item in OFFERS if item.name == name), None)


def drives():
    """[(root like "D:\\", free GB)] of local fixed drives."""
    import ctypes
    found = []
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        root = f"{letter}:\\"
        try:
            if ctypes.windll.kernel32.GetDriveTypeW(root) != 3:   # DRIVE_FIXED
                continue
            found.append((root, shutil.disk_usage(root).free // (1 << 30)))
        except OSError:
            continue
    return found


def folder_for(name, drive):
    """Where a browser goes on the chosen drive; None keeps the installer's own place (system drive)."""
    system = os.environ.get("SystemDrive", "C:").rstrip("\\") + "\\"
    if not drive or drive.upper() == system.upper():
        return None
    return str(Path(drive) / "Browsers" / name)


# Each option is a policy level in privacy_guard ("private.<key>"), written only for the private browser.
def options():
    """[(key, title, description)] in the current language."""
    return [
    ("always_private", tr("Всегда приватное окно", "Always a private window"),
     tr("Браузер открывается сразу в режиме инкогнито: после закрытия не остаётся ни истории, ни cookies",
        "The browser opens straight in incognito: nothing stays after closing, no history, no cookies")),
    ("no_saving", tr("Ничего не запоминать", "Remember nothing"),
     tr("Не сохранять пароли, адреса, карты и историю", "Don't save passwords, addresses, cards or history")),
    ("no_account", tr("Без аккаунта браузера", "No browser account"),
     tr("Вход в Google / Firefox-аккаунт и синхронизация выключены, чтобы поиски не привязались к тебе",
        "Signing in to Google / Firefox accounts and sync are off, so searches aren't tied to you")),
    ("https_only", tr("Только HTTPS", "HTTPS only"),
     tr("Незащищённые сайты открываются только после предупреждения", "Insecure sites open only after a warning")),
    ("less_tracking", tr("Меньше слежки", "Less tracking"),
     tr("Сторонние cookies, предзагрузка, подсказки поиска и статистика выключены",
        "Third-party cookies, preloading, search suggestions and usage reports are off")),
    ("fingerprint", tr("Защита от отпечатка", "Fingerprint protection"),
     tr("Холст, шрифты и железо выглядят типовыми или слегка шумят. Firefox и Brave",
        "Canvas, fonts and hardware look standard or slightly noisy. Firefox and Brave")),
    ]


OPTION_KEYS = ("always_private", "no_saving", "no_account", "https_only", "less_tracking", "fingerprint")
# Incognito-only and "remember nothing" (history, cookies, passwords) are off unless the user turns them on.
DEFAULT_OPTIONS = {key: key not in ("always_private", "no_saving") for key in OPTION_KEYS}


def assign(tier, name, exe=None):
    """Give a browser its job and set it up for it:
    every day: links from other apps open in it, and the browser protection covers it;
    private: incognito, no account, no saved passwords, less tracking (see options());
    stealth: remembered, nothing to change in Tor Browser itself."""
    import privacy_guard
    import diagnostics
    diagnostics.log("browsers", f"{tier} = {name or '-'}")
    if tier == "daily":
        privacy_guard.set_roles(daily_browser=name)
        if exe:
            import link_router
            link_router.set_fallback(exe)
        if name and not privacy_guard.settings()["browser_guard"]:
            privacy_guard.set_guard(True)
        configure_daily(name)
    elif tier == "private":
        privacy_guard.set_roles(private_browser=name)
        if name and not privacy_guard.settings()["browser_guard"]:
            privacy_guard.set_guard(True)
    elif tier == "stealth":
        privacy_guard.update(stealth_browser=name)


def configure_daily(name):
    """The everyday Chrome gets uBlock Origin Lite through its policy; the browser that had it before gets it
    taken back. Brave blocks ads by itself; Firefox is left alone, because Tor Browser reads its policies."""
    import diagnostics
    import privacy_guard
    target = policy_name(name)
    before = privacy_guard.settings().get("daily_blocker") or ""
    try:
        if before and before != target:
            privacy_guard.set_blocker(before, False)
        placed = bool(target) and privacy_guard.set_blocker(target, True)
    except OSError as error:
        diagnostics.log_error("blocker", error)
        return None
    privacy_guard.update(daily_blocker=target if placed else "")
    return placed


def private_exe(found=None):
    """The private browser's executable, or None when none is chosen or it is gone."""
    import privacy_guard
    name = privacy_guard.settings()["private_browser"]
    if not name:
        return None
    for item, exe in (found if found is not None else installed()):
        if item == name:
            return exe
    return None


BROWSER_EXES = {"firefox.exe", "chrome.exe", "msedge.exe", "brave.exe", "vivaldi.exe", "opera.exe", "chromium.exe",
                "browser.exe", "librewolf.exe", "waterfox.exe", "mullvadbrowser.exe", "floorp.exe", "zen.exe",
                "yandex.exe", "iexplore.exe", "thorium.exe", "arc.exe"}


def policy_name(name):
    return POLICY_NAMES.get(name or "")


def supports(name, option):
    if option == "fingerprint":
        return name in ("Firefox", "Brave")
    return policy_name(name) is not None


def installed(fresh=False):
    """[(name, exe)] of installed browsers."""
    return [(browser.name, str(path)) for browser, path in browser_setup.discover(0 if fresh else browser_setup.FRESH)]


def offers_missing(found=None):
    names = {name for name, _exe in (found if found is not None else installed())}
    return [offer for offer in OFFERS if offer.name not in names]


def winget():
    path = shutil.which("winget")
    if path:
        return path
    candidate = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "winget.exe"
    return str(candidate) if candidate.exists() else None


def install(offer, location=None):
    """Install a browser with winget, into `location` when the installer allows it.
    Returns None on success, raises OSError otherwise."""
    tool = winget()
    if not tool:
        raise OSError(tr("В Windows нет winget. Скачай браузер с сайта: ", "Windows has no winget. Get the browser "
                         "from its site: ") + offer.site)
    command = [tool, "install", "--id", offer.winget, "--exact", "--silent", "--accept-package-agreements",
               "--accept-source-agreements", "--disable-interactivity"]
    if location and offer.any_folder:
        command += ["--location", location]
    import diagnostics
    diagnostics.log("install", f"{offer.winget} location={'custom' if location else 'default'}")
    result = subprocess.run(command,
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            creationflags=subprocess.CREATE_NO_WINDOW, timeout=1800)
    # 0: installed; -1978335189 (0x8A15002B): already installed and nothing newer
    if result.returncode not in (0, -1978335189, 2316632107):
        tail = "\n".join((result.stdout or result.stderr or "").strip().splitlines()[-3:])
        diagnostics.log("install", f"{offer.winget} failed {result.returncode}: {tail}")
        raise OSError(tr(f"winget не смог установить {offer.name}.", f"winget could not install {offer.name}.") +
                      (f"\n{tail}" if tail else ""))
    return None
