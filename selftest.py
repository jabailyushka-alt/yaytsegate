"""Live self-test of Yaytsegate on this computer, using YouTube as the example.

Safe by default: the strict gate runs on a private port for the duration of the test only.
The Windows system proxy, saved rules and settings are not changed. The optional server-switch
test changes the server in the VPN client and switches it back afterwards; it asks first.
"""
from datetime import datetime
import os
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import product

REPORT = Path(__file__).with_name("selftest-report.txt")
YOUTUBE = "https://www.youtube.com/generate_204"
VIDEO_HOST = "https://i.ytimg.com/generate_204"
PLAIN_SITE = "https://www.wikipedia.org/"
IP_SERVICE = "https://api.ipify.org"
lines = []
results = []


def say(text=""):
    print(text, flush=True)
    lines.append(text)


def check(name, ok, detail=""):
    results.append(ok)
    mark = "[ OK ]" if ok else "[FAIL]"
    say(f"{mark} {name}" + (f" — {detail}" if detail else ""))


def info(text):
    say(f"       {text}")


def fetch(url, proxy_port=None, timeout=12):
    """Return (status, body) or raise. proxy_port=None means a direct connection."""
    proxies = {"http": f"http://127.0.0.1:{proxy_port}", "https": f"http://127.0.0.1:{proxy_port}"} if proxy_port else {}
    opener = build_opener(ProxyHandler(proxies))
    request = Request(url, headers={"User-Agent": f"{product.APP_ID}-selftest/{product.VERSION}"})
    with opener.open(request, timeout=timeout) as response:
        return response.status, response.read(2000)


def blocked(url, port):
    try:
        status, _ = fetch(url, port, timeout=8)
        return False, f"ответ {status}"
    except HTTPError as error:
        return error.code in (403, 502), f"HTTP {error.code}"
    except (URLError, OSError) as error:
        text = str(getattr(error, "reason", error))
        return "403" in text or "Tunnel" in text or "refused" in text.casefold(), text


def ask(question):
    try:
        return input(f"\n{question} [y/N]: ").strip().casefold() in ("y", "yes", "д", "да")
    except EOFError:
        return False


def main():
    say(f"{product.NAME} {product.VERSION} · самопроверка · {datetime.now():%Y-%m-%d %H:%M}")
    say("Системный прокси и ваши настройки не меняются.\n")

    import clients
    import neighbors
    import routing_rules
    import strict_gate

    # 1. What is on this computer
    say("1. Поиск программ")
    found = clients.discover(0)
    for item in found:
        info(f"{item.name}: {clients.backend(item).status()}")
    try:
        client = clients.active(found)
    except clients.Closed as error:
        check("Программа VPN найдена", False, str(error))
        return
    check("Программа VPN найдена", True, client.name)
    if not client.running:
        check(f"{client.name} запущен", False, "запустите программу VPN и повторите проверку")
        return
    try:
        upstream = client.proxy_port()
        servers = client.servers()
        current = client.selected()
    except Exception as error:
        check(f"Яйцегейт видит серверы {client.name}", False, str(error))
        return
    names = {row.id: row.name for row in servers}
    check(f"Яйцегейт видит серверы {client.name}", bool(servers),
          f"серверов {len(servers)}, активный: {names.get(current, '—')}, локальный порт {upstream}")
    tools = neighbors.scan()
    for tool in tools:
        info(f"Соседняя программа: {tool.name} ({tool.describe()}, режим: {neighbors.mode(tool.key)})")

    # 2. YouTube through the gate, VPN on
    say("\n2. YouTube через Яйцегейт (VPN включён)")
    rule = routing_rules.make_rule("site", "YouTube", "youtube.com", None, id="selftest-youtube")

    def no_switch(_profile):
        raise RuntimeError("переключение не ожидалось в этом тесте")

    policy = strict_gate.Policy(client=lambda: client, rules=lambda: [rule], prepare=no_switch, approvals=set)
    gate = strict_gate.Gate(policy, 0)
    try:
        try:
            status, _ = fetch(YOUTUBE, gate.port)
            check("youtube.com открывается", status == 204, f"ответ {status}")
        except (HTTPError, URLError, OSError) as error:
            check("youtube.com открывается", False, str(error))
        try:
            status, _ = fetch(VIDEO_HOST, gate.port)
            check("Видео-домены YouTube (ytimg) тоже под правилом", policy.decide("i.ytimg.com").rule == rule,
                  f"ответ {status}")
        except (HTTPError, URLError, OSError) as error:
            check("Видео-домены YouTube (ytimg) тоже под правилом", False, str(error))
        check("YouTube идёт только через VPN", policy.decide("www.youtube.com").action == "vpn")
        try:
            direct_ip = fetch(IP_SERVICE)[1].decode().strip()
            vpn_ip = fetch(IP_SERVICE, upstream)[1].decode().strip()
            check("VPN меняет IP-адрес", direct_ip != vpn_ip, f"без VPN {direct_ip}, через VPN {vpn_ip}")
        except (HTTPError, URLError, OSError) as error:
            info(f"IP сравнить не удалось: {error}")
    finally:
        gate.stop()

    # 3. VPN drops
    say("\n3. Имитация: VPN отвалился")
    down = strict_gate.Policy(client=lambda: client, rules=lambda: [rule], prepare=no_switch, approvals=set,
                              port_alive=lambda port: False)
    gate = strict_gate.Gate(down, 0)
    try:
        ok, detail = blocked(YOUTUBE, gate.port)
        check("YouTube заблокирован без VPN", ok, detail)
        try:
            status, _ = fetch(PLAIN_SITE, gate.port)
            check("Остальные сайты работают без VPN", status == 200, f"wikipedia.org · ответ {status}")
        except (HTTPError, URLError, OSError) as error:
            check("Остальные сайты работают без VPN", False, str(error))
    finally:
        gate.stop()

    # 4. Neighbours
    say("\n4. Соседние программы")
    discord = Path(os.environ.get("LOCALAPPDATA", "")) / "Discord" / "app-1" / "Discord.exe"
    if any(tool.key == "zapret" for tool in tools):
        decision = policy.decide("discord.com", str(discord)).action
        expected = "direct" if neighbors.mode("zapret") == "coexist" else "vpn"
        check("Discord не мешаем Discord Fix", decision == expected, f"трафик Discord: {decision}")
    else:
        info("Discord Fix не найден — проверка пропущена")

    # 5. Optional: automatic server switch
    say("\n5. Автопереключение сервера")
    others = [row for row in servers if row.id != current]
    import global_mode
    try:
        global_mode.check_protected_apps()
        protected = ""
    except clients.Closed as error:
        protected = str(error)
    if not others or not current:
        info("Нужно минимум два сервера — проверка пропущена")
    elif protected:
        info("Пропущено: в «Защите загрузок» включено «не переключать сервер», а такая программа")
        info("сейчас работает. Закройте её или выключите эту опцию и повторите проверку.")
        info(protected)
    elif ask(f"Проверить автопереключение? {client.name} переключится на «{others[0].name}», "
             f"а потом вернётся на «{names.get(current)}»."):
        target = others[0]
        switching_rule = routing_rules.make_rule("site", "YouTube", "youtube.com", target.id, id="selftest-switch")
        live = strict_gate.Policy(client=lambda: client, rules=lambda: [switching_rule],
                                  prepare=lambda profile: global_mode.prepare(profile, client=client), approvals=set)
        gate = strict_gate.Gate(live, 0)
        try:
            started = time.monotonic()
            status, _ = fetch(YOUTUBE, gate.port, timeout=30)
            now = client.selected()
            check("Яйцегейт сам включил нужный сервер для YouTube", now == target.id and status == 204,
                  f"сервер «{names.get(now)}», {time.monotonic() - started:.1f} с")
        except (HTTPError, URLError, OSError) as error:
            check("Яйцегейт сам включил нужный сервер для YouTube", False, gate.last_block or str(error))
        finally:
            gate.stop()
            try:
                global_mode.prepare(current, client=client)
                check("Исходный сервер возвращён", client.selected() == current, names.get(current, ""))
            except Exception as error:
                check("Исходный сервер возвращён", False, f"{error} — верните сервер вручную")
    else:
        info("Пропущено")

    failed = results.count(False)
    say("\n" + ("Всё в порядке!" if not failed else f"Проблем: {failed}. Пришлите файл selftest-report.txt."))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        say("\nОстановлено.")
    finally:
        REPORT.write_text("\n".join(lines), encoding="utf-8")
        print(f"\nОтчёт сохранён: {REPORT}")
