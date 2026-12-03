"""Switch servers in the chosen proxy client and run the background loop."""
from i18n import tr
from contextlib import contextmanager
from ctypes import wintypes
import ctypes
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import winreg

import automatic
import catalog
import clients
import gate
import integration
import product
import routing_rules

OPTIONS = gate.ENV / "global-options.json"
PROTECTED = gate.ENV / "protected-apps.json"


def protected_apps():
    paths = automatic.read_json(PROTECTED) if PROTECTED.exists() else []
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        raise ValueError(tr("Не удалось прочитать список защищённых приложений.",
                            "Could not read the protected apps list."))
    default = Path(os.environ["LOCALAPPDATA"]) / "Programs/Yaytsatube/Yaytsatube.exe"
    if default.is_file():
        paths = [str(default), *paths]
    rules = [routing_rules.make_rule("app", "", path, must_exist=False) for path in dict.fromkeys(paths)]
    return rules


def protecting_downloads():
    """Off by default: a rule's server wins over running downloads."""
    try:
        return bool(OPTIONS.exists() and automatic.read_json(OPTIONS).get("protect_downloads"))
    except (OSError, ValueError, AttributeError):
        return False


def set_protecting_downloads(enabled):
    options = automatic.read_json(OPTIONS) if OPTIONS.exists() else {}
    automatic.write_json(OPTIONS, {**options, "protect_downloads": bool(enabled)})


def check_protected_apps():
    if not protecting_downloads():
        return
    active = routing_rules.processes(protected_apps())
    if active:
        names = ", ".join(sorted({item.name for item in active.values()}))
        raise gate.Closed(tr(f"Прокси сохранён для работающих приложений ({names}). Дождись окончания загрузок и закрой их перед сменой сервера.",
                             f"The proxy was kept for running apps ({names}). Let their downloads finish and close them before switching servers."))

UI = r"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class V2rayWindow {
 private delegate bool WindowCallback(IntPtr hwnd, IntPtr lParam);
 [DllImport("user32.dll")] private static extern bool EnumWindows(WindowCallback callback, IntPtr lParam);
 [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint processId);
 [DllImport("user32.dll", CharSet=CharSet.Unicode)] private static extern int GetWindowText(IntPtr hwnd, StringBuilder text, int maxLength);
 [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hwnd, int command);
 [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr hwnd, uint message, IntPtr w, IntPtr l);
 public static IntPtr FindMainWindow(uint processId) {
  var result = IntPtr.Zero;
  EnumWindows(delegate(IntPtr hwnd, IntPtr ignored) {
   uint owner;
   GetWindowThreadProcessId(hwnd, out owner);
   if(owner != processId) return true;
   var title = new StringBuilder(256);
   GetWindowText(hwnd, title, title.Capacity);
   if(!title.ToString().StartsWith("v2rayN", StringComparison.OrdinalIgnoreCase)) return true;
   result = hwnd;
   return false;
  }, IntPtr.Zero);
  return result;
 }
}
'@
$p=Get-Process -Id $pidV2
$hwnd=$p.MainWindowHandle
$hidden=$hwnd -eq [IntPtr]::Zero
if($hidden){$hwnd=[V2rayWindow]::FindMainWindow($p.Id)}
if($hwnd -eq [IntPtr]::Zero){throw $messages.window}
$t=[System.Windows.Automation.AutomationElement]
$walker=[System.Windows.Automation.TreeWalker]::RawViewWalker
function Children($element) {
 if(!$element){return}
 for($child=$walker.GetFirstChild($element);$child;$child=$walker.GetNextSibling($child)){$child}
}
if($hidden -or !$dry){
 [void][V2rayWindow]::ShowWindowAsync($hwnd,9)
}
for($attempt=0;$attempt -lt 12;$attempt++){
 $root=$t::FromHandle($hwnd)
 $view=Children $root | Where-Object {$_.Current.ClassName -eq 'ProfilesView'} | Select-Object -First 1
 $grid=Children $view | Where-Object {$_.Current.AutomationId -eq 'lstProfiles'} | Select-Object -First 1
 if($grid){break}
 Start-Sleep -Milliseconds 150
}
if(!$grid){throw $messages.grid}
function Match-Row($grid) {
 foreach($row in (Children $grid)){
  if($row.Current.ClassName -ne 'DataGridRow'){continue}
  $cells=@(Children $row | Where-Object {$_.Current.ClassName -eq 'DataGridCell'} |
   ForEach-Object {$_.Current.Name})
  if($cells.Count -ge 5 -and $cells[1] -ceq $profile.name -and $cells[2] -ieq $profile.address -and
     $cells[3] -eq $profile.port -and ($cells[4] -ieq $profile.network -or
       ($profile.network -in @('raw','tcp','') -and $cells[4] -in @('raw','tcp','')))){
   return $row
  }
 }
}
$row=Match-Row $grid
if(!$row){
 $groups=Children $view | Where-Object {$_.Current.AutomationId -eq 'lstGroup'} | Select-Object -First 1
 foreach($item in (Children $groups)){
  if(@(Children $item | Where-Object {$_.Current.Name -in @('All','Все','全部')}).Count){
   $item.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
   Start-Sleep -Milliseconds 300
   break
  }
 }
 $row=Match-Row $grid
 $pattern=$null
 if(!$row -and $grid.TryGetCurrentPattern([System.Windows.Automation.ScrollPattern]::Pattern,[ref]$pattern)){
  if($pattern.Current.VerticallyScrollable){
   $pattern.SetScrollPercent(-1,0)
   for($n=0;$n -lt 50;$n++){
    Start-Sleep -Milliseconds 65
    $row=Match-Row $grid
    if($row -or $pattern.Current.VerticalScrollPercent -ge 100){break}
    $pattern.Scroll([System.Windows.Automation.ScrollAmount]::NoAmount,[System.Windows.Automation.ScrollAmount]::LargeIncrement)
   }
  }
 }
}
if(!$row){throw $messages.row}
if(!$dry){
 $row.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
 $cell=@(Children $row | Where-Object {$_.Current.ClassName -eq 'DataGridCell' -and
      $_.Current.IsKeyboardFocusable} | Select-Object -First 1)
 if($cell.Count){$cell[0].SetFocus()}else{$grid.SetFocus()}
 if(!( [V2rayWindow]::PostMessage($hwnd,0x100,[IntPtr]13,[IntPtr]1) )){throw $messages.blocked}
 [void][V2rayWindow]::PostMessage($hwnd,0x101,[IntPtr]13,[IntPtr]3221225473)
}
'FOUND'
"""


def select_profile(rows, approvals, priority, active, delay):
    allowed = [row for row in rows if row.approval in approvals]
    if not allowed:
        raise gate.Closed(tr("Отметь хотя бы один сервер.", "Select at least one server."))
    # weak servers only when nothing else is ticked
    allowed = [row for row in allowed if not getattr(row, "risk", "")] or allowed
    return min(allowed, key=lambda row: (
        row.approval != priority, delay[row.id] if delay.get(row.id, 0) > 0 else float("inf"),
        row.id != active))


def v2rayn_pid(root):
    """The running v2rayN from this folder. Works when v2rayN runs as administrator too
    (PowerShell's Get-Process cannot read an elevated process's path, Windows' image name query can)."""
    import os
    import psutil
    expected = os.path.normcase(os.path.realpath(Path(root) / gate.V2RAY_NAME))
    same_name = []
    for process in psutil.process_iter(["name"]):
        if (process.info.get("name") or "").casefold() != gate.V2RAY_NAME.casefold():
            continue
        same_name.append(process.pid)
        try:
            if os.path.normcase(os.path.realpath(process.exe())) == expected:
                return process.pid
        except (psutil.Error, OSError):
            continue
    return same_name[0] if len(same_name) == 1 else None


def switch(root, row, *, dry=False):
    records = catalog.profiles(root)
    keys = lambda item: (item.name, item.address.casefold(), item.port,
                         "tcp" if item.transport in ("tcp", "raw", "") else item.transport.casefold())
    if sum(keys(item) == keys(row) for item in records) != 1:
        raise gate.Closed(tr("В списке v2rayN найдено несколько одинаковых строк. Дай нужному серверу уникальное имя.", "v2rayN contains duplicate entries. Give the server a unique name."))
    payload = json.dumps({"name": row.name, "address": row.address, "port": str(row.port),
                          "network": row.transport}, ensure_ascii=False)
    messages = json.dumps({
        "start": tr("Сначала открой v2rayN.", "Open v2rayN first."),
        "window": tr("Открой окно v2rayN из трея и повтори.", "Open v2rayN from the tray and try again."),
        "grid": tr("Список серверов v2rayN не найден.", "The v2rayN server list was not found."),
        "row": tr("Сервер не найден. Проверь фильтр v2rayN.", "Server not found. Check the v2rayN filter."),
        "blocked": tr("Windows заблокировала переключение v2rayN.", "Windows blocked v2rayN profile switching."),
    }, ensure_ascii=False)
    found = v2rayn_pid(root)
    if found is None:
        raise gate.Closed(tr("Сначала открой v2rayN.", "Open v2rayN first."))
    script = (f"$messages={integration.literal(messages)} | ConvertFrom-Json; $pidV2={found}; "
              f"$profile={integration.literal(payload)} | ConvertFrom-Json; "
              f"$dry=${'true' if dry else 'false'}; ")
    if integration.ps(script + UI, tr("Переключение профиля v2rayN", "Switching v2rayN profile")) != "FOUND":
        raise gate.Closed(tr("v2rayN не подтвердил команду выбора сервера.", "v2rayN did not confirm the server selection."))


def local_port():
    """Port of the client's own local proxy: learned by the strict gate, else the system proxy."""
    import strict_gate
    learned = strict_gate.upstream_hint()
    if learned:
        return learned
    from browser_setup import INET
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INET) as key:
        if winreg.QueryValueEx(key, "ProxyEnable")[0] != 1:
            raise gate.Closed(tr("В v2rayN нужно включить «Установить системный прокси».", "Enable Set system proxy in v2rayN."))
        setting = str(winreg.QueryValueEx(key, "ProxyServer")[0])
    match = re.search(r"(?:^|;)(?:https?=)?(?:127\.0\.0\.1|localhost):(\d+)(?:;|$)", setting, re.I)
    if not match:
        raise gate.Closed(tr("Системный прокси Windows не указывает на локальный порт v2rayN.", "The Windows system proxy does not point to a local v2rayN port."))
    return int(match[1])


def system_proxy(root):
    local = ("127.0.0.1", local_port())
    for row in gate.tcp_table():
        if row.state == 2 and gate.local_side(row) == local:
            binary, _ = gate.process_details(row.pid)
            if binary.is_relative_to((root / "bin").resolve()):
                return automatic.Route(local, row.pid)
    raise gate.Closed(tr("Ожидаю запуска системного прокси v2rayN.", "Waiting for the v2rayN system proxy to start."))


def clean_before_web():
    return bool(OPTIONS.exists() and automatic.read_json(OPTIONS).get("clear_before_web"))


def choose_default_browser():
    import browser_setup

    shlwapi = ctypes.WinDLL("shlwapi")
    size = wintypes.DWORD(32768)
    text = ctypes.create_unicode_buffer(size.value)
    if shlwapi.AssocQueryStringW(0x1000, 2, "https", "open", text, ctypes.byref(size)) == 0:
        executable = Path(text.value).resolve()
        for browser, path in browser_setup.discover():
            if path.resolve() == executable:
                return browser, executable
    raise gate.Closed(tr("Не удалось распознать браузер Windows для автоматической очистки cookies.", "The default Windows browser was not recognized for automatic cookie cleanup."))


def clean_browser_before_web():
    import privacy_cleanup

    browser, executable = choose_default_browser()
    profiles = list(dict.fromkeys(privacy_cleanup.profiles_for(browser, executable)))
    if not profiles:
        raise gate.Closed(tr("У браузера не найдены профили, в которых можно безопасно очистить cookies.", "No supported profiles were found for this browser."))
    result = privacy_cleanup.clean_browser(browser, executable, profiles,
                                           privacy_cleanup.load_policy(), lambda *_: None)
    if not result.complete:
        raise gate.Closed(result.note or tr("Очистка cookies не завершилась.", "Cookie cleanup did not finish."))


@contextmanager
def switching():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.CreateMutexW(None, False, fr"Local\{product.APP_ID}.GlobalSwitch")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if kernel.WaitForSingleObject(handle, 20000) not in (0, 128):
            raise gate.Closed(tr("Уже выполняется переключение v2rayN.", "v2rayN is already switching profiles."))
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


STICKY = gate.ENV / "sticky-servers.json"


def pinned():
    try:
        data = automatic.read_json(STICKY) if STICKY.exists() else {}
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def rule_profile(rule, approvals=None):
    """The server a rule needs: its own, or for "keep the server" the one it got first, while still ticked."""
    if rule.profile or not getattr(rule, "keep_server", False):
        return rule.profile
    server = pinned().get(rule.id)
    if server and (approvals is None or any(item[0] == server for item in approvals)):
        return server
    return None


def remember(rule, server_id):
    if server_id and getattr(rule, "keep_server", False) and not rule.profile and pinned().get(rule.id) != server_id:
        data = pinned()
        data[rule.id] = server_id
        automatic.write_json(STICKY, data)


def forget_rules(keep_ids):
    data = pinned()
    rest = {key: value for key, value in data.items() if key in keep_ids}
    if rest != data:
        automatic.write_json(STICKY, rest)


def satisfied(server_id, profile, approvals):
    """Whether the active server already fits a rule."""
    if not server_id:
        return False
    if profile:
        return server_id == profile
    return not approvals or any(item[0] == server_id for item in approvals)


def prepare(profile=None, *, client=None):
    """Make the chosen client use the rule's server and return that server's id."""
    with switching():
        client = client or clients.active()
        if not client.running:
            client.launch()
            client.wait_ready()
        rows = client.servers()
        approvals, priority = automatic.preferences()
        previous = client.selected()
        if profile:
            matching = [row for row in rows if row.id == profile]
            if not matching:
                raise gate.Closed(tr("Сервер этого правила недоступен. Проверь список серверов.",
                                     "The rule's server is unavailable. Check the server list."))
            target = matching[0]
        else:
            if not approvals:
                if previous:
                    return previous
                raise gate.Closed(tr("Отметь хотя бы один сервер.", "Select at least one server."))
            target = select_profile(rows, approvals, priority, previous, client.delays())
        if target.id != previous:
            check_protected_apps()
            client.select(target)
        return target.id


def run():
    import strict_gate
    seen = set()
    issue = ""
    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    previous_foreground = None
    previous_pid = 0
    initial = True
    keeper = strict_gate.Keeper()
    heavy_at, apps, client, written = 0.0, {}, None, (None, 0.0)
    rules_seen = (None, [])
    while True:
        active = None
        focused = None
        client_name = ""
        try:
            keeper.tick()
        except Exception as error:  # the gate must never stop the worker loop
            issue = tr("Строгий режим: ", "Strict mode: ") + str(error)
        try:
            import site_cleanup
            site_cleanup.tick()
        except Exception:  # scheduled cache cleanup is best effort
            pass
        try:
            # The light part runs every half second (which window is in front); the scan of all
            # processes, the client and the rules runs every few seconds: it was the background's main load.
            foreground = wintypes.DWORD()
            user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(foreground))
            new_front = foreground.value and foreground.value not in apps and foreground.value != previous_pid
            if time.monotonic() - heavy_at > 3.0 or new_front or client is None:
                heavy_at = time.monotonic()
                client = clients.active(clients.discover(30.0))
                try:
                    stamp = routing_rules.FILE.stat().st_mtime_ns
                except OSError:
                    stamp = None
                if stamp != rules_seen[0]:
                    rules_seen = (stamp, routing_rules.load())
                apps = routing_rules.processes(rules_seen[1])
                active = client.selected() if client.running else None
                run.active = active
            else:
                active = getattr(run, "active", None)
            previous_pid = foreground.value
            client_name = client.name
            present = {rule.id for rule in apps.values()}
            focused = apps[foreground.value].id if foreground.value in apps else None
            if not initial and not automatic.PURGING.exists():
                chosen = None
                if focused and focused != previous_foreground:
                    chosen = apps[foreground.value]
                elif present - seen:
                    chosen = next(rule for rule in apps.values() if rule.id in present - seen)
                if chosen:
                    try:
                        active = prepare(rule_profile(chosen, automatic.preferences()[0]), client=client)
                        remember(chosen, active)
                        run.active = active
                        issue = ""
                    except (OSError, ValueError, KeyError, sqlite3.Error, gate.Closed) as error:
                        issue = f"{chosen.name} · {error}"
            initial = False
            seen, previous_foreground = present, focused
            if keeper.issue:
                issue = keeper.issue
            elif issue.startswith(tr("Строгий режим: ", "Strict mode: ")):
                issue = ""
        except (OSError, ValueError, KeyError, sqlite3.Error, gate.Closed) as error:
            issue = str(error)
            previous_foreground = focused
        if issue != getattr(run, "last_issue", ""):
            run.last_issue = issue
            if issue:
                import diagnostics
                diagnostics.log("worker", f"{client_name}: {issue}")
        status = {"mode": "global", "active": active, "client": client_name, "pid": os.getpid(), "issue": issue,
                  "strict": keeper.snapshot()}
        if status != written[0] or time.monotonic() - written[1] > 4.0:   # readers want it under 12 s old
            automatic.write_json(automatic.STATUS, {"time": time.time(), **status})
            written = (status, time.monotonic())
        time.sleep(.55)
