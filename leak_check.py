"""What a site can learn about the user: the VPN's exit, time zone, WebRTC, QUIC and IPv6.

The exit address is asked only through the VPN (ipwho.is sees the VPN's address, never the user's).
Results are items (state, title, detail, fix): state is "ok", "warn" or "bad"; fix names an action
the window can offer ("guard" turns on the browser protection, "strict" opens Protection).
"""
from datetime import datetime
import json
import socket
from urllib.request import ProxyHandler, Request, build_opener

import automatic
from gate import ENV
from i18n import tr
import product

EXIT = ENV / "exit-info.json"
SERVICE = "https://ipwho.is/"


def exit_info(port, timeout=12):
    opener = build_opener(ProxyHandler({"http": f"http://127.0.0.1:{port}", "https": f"http://127.0.0.1:{port}"}))
    request = Request(SERVICE, headers={"User-Agent": product.APP_ID})
    with opener.open(request, timeout=timeout) as response:
        data = json.loads(response.read(64 * 1024))
    if not data.get("success", True):
        raise OSError(data.get("message") or "ipwho.is")
    zone = data.get("timezone") or {}
    return {"ip": data.get("ip", ""), "country": data.get("country", ""), "code": data.get("country_code", ""),
            "zone": zone.get("id", ""), "offset": zone.get("offset")}


def local_offset():
    return int(datetime.now().astimezone().utcoffset().total_seconds())


def ipv6_direct(timeout=2.5):
    """Whether this computer reaches the internet over IPv6 without the VPN."""
    for address in ("2606:4700:4700::1111", "2001:4860:4860::8888"):
        try:
            with socket.create_connection((address, 443), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def remember_exit(server_id, info):
    """Keep only what the site cards need: the server's country and time offset, no addresses."""
    try:
        data = automatic.read_json(EXIT) if EXIT.exists() else {}
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    data[server_id] = {"country": info.get("country", ""), "offset": info.get("offset")}
    automatic.write_json(EXIT, data)


def known_exit(server_id):
    try:
        data = automatic.read_json(EXIT) if EXIT.exists() else {}
        return data.get(server_id) if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def zone_mismatch(offset):
    """Hours between the computer's clock and the server's country, or 0."""
    if not isinstance(offset, int):
        return 0
    return round(abs(local_offset() - offset) / 3600)


def run(port, selected=None, *, strict=False, firewall=False):
    import privacy_guard
    items = []
    info = None
    if not port:
        items.append(("bad", tr("VPN не подключён", "The VPN is not connected"),
                      tr("Запусти программу для VPN и выбери сервер.", "Start your VPN app and pick a server."), None))
    else:
        try:
            info = exit_info(port)
            if selected:
                remember_exit(selected, info)
            items.append(("ok", tr(f"Сайты видят: {info['country']}", f"Sites see: {info['country']}"),
                          tr(f"Адрес VPN {info['ip']}. Твой настоящий адрес скрыт.",
                             f"VPN address {info['ip']}. Your real address is hidden."), None))
        except (OSError, ValueError) as error:
            items.append(("bad", tr("VPN не отвечает", "The VPN does not answer"), str(error), None))
    if info:
        hours = zone_mismatch(info.get("offset"))
        if hours:
            items.append(("warn", tr(f"Часовой пояс отличается на {hours} ч", f"The time zone differs by {hours} h"),
                          tr("Сайт может заметить, что часы компьютера не совпадают со страной VPN. Для важных сайтов "
                             "открывай их через Яйцегейт: в Chrome, Edge, Brave и других Chromium он даст сайту пояс страны VPN, "
                             "а часы Windows останутся твоими. Firefox в отдельном профиле показывает сайтам UTC.",
                             "A site can notice that the computer's clock does not match the VPN country. For important "
                             "sites open them through Yaytsegate: in Chrome, Edge, Brave and other Chromium browsers it gives the site "
                             "the VPN country's zone while Windows keeps yours. Firefox in an own profile shows sites UTC."),
                          "zone:" + info["zone"] if info.get("zone") else None))
        else:
            items.append(("ok", tr("Часовой пояс совпадает со страной VPN", "The time zone matches the VPN country"),
                          "", None))
    if not all(privacy_guard.guard_status().values()):
        items.append(("bad", tr("WebRTC и QUIC могут выдать настоящий адрес",
                                "WebRTC and QUIC can reveal your real address"),
                      tr("Браузер может связаться с сайтом напрямую по UDP мимо VPN. Включи защиту браузеров.",
                         "A browser can reach a site directly over UDP around the VPN. Turn on browser protection."),
                      "guard"))
    else:
        items.append(("ok", tr("WebRTC и QUIC идут только через VPN", "WebRTC and QUIC go through the VPN only"),
                      tr("Браузеры не раскроют адрес через звонки и HTTP/3.",
                         "Browsers won't reveal the address through calls or HTTP/3."), None))
    if privacy_guard.guard_status()["Google Chrome"]:
        items.append(("ok", tr("Браузеры не выдают местоположение", "Browsers don't give away your location"),
                      tr("Сайты не получат место по Wi-Fi и GPS.", "Sites can't get your place from Wi-Fi or GPS."),
                      None))
    else:
        items.append(("warn", tr("Сайты могут узнать твоё место", "Sites may learn where you are"),
                      tr("Если разрешить сайту геолокацию, браузер покажет настоящее место по Wi-Fi, и VPN тут не "
                         "поможет. Защита браузеров это закрывает.",
                         "If a site gets location access, the browser reports your real place from Wi-Fi and the VPN "
                         "won't help. Browser protection closes this."), "guard"))
    if privacy_guard.windows_status():
        items.append(("ok", tr("Windows не помогает тебя узнать", "Windows doesn't help identify you"),
                      tr("Рекламный ID выключен, список языков скрыт от сайтов, место закрыто для программ.",
                         "Advertising ID off, language list hidden from sites, location closed to apps."), None))
    else:
        items.append(("warn", tr("Windows может помочь тебя узнать", "Windows may help identify you"),
                      tr("Рекламный ID, список языков системы и доступ программ к местоположению.",
                         "The advertising ID, the system language list and apps' access to location."), "windows"))
    if ipv6_direct():
        if strict and firewall:
            items.append(("ok", tr("IPv6 закрыт для приложений из правил", "IPv6 is closed for rule apps"),
                          tr("Интернет по IPv6 есть, но приложения из правил выходят только через VPN.",
                             "IPv6 works, but rule apps only go out through the VPN."), None))
        else:
            items.append(("warn", tr("IPv6 работает мимо VPN", "IPv6 works around the VPN"),
                          tr("Браузеры ходят через VPN, но приложения из правил могут выйти по IPv6 напрямую. Включи "
                             "строгий режим и брандмауэр.",
                             "Browsers use the VPN, but rule apps could go out directly over IPv6. Turn on strict "
                             "mode and the firewall."), "strict"))
    else:
        items.append(("ok", tr("Утечек по IPv6 нет", "No IPv6 leaks"), "", None))
    if strict:
        items.append(("ok", tr("DNS не раскрывает сайты", "DNS does not reveal the sites"),
                      tr("Адреса сайтов из правил определяет сервер VPN, а не провайдер.",
                         "The VPN server, not your provider, looks up the rule sites."), None))
    else:
        items.append(("warn", tr("Провайдер может видеть названия сайтов", "Your provider may see site names"),
                      tr("Без строгого режима часть программ спрашивает адреса сайтов у провайдера.",
                         "Without strict mode some apps ask your provider for site addresses."), "strict"))
    return items
