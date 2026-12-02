"""Select an existing v2rayN profile using its own Windows interface."""
from i18n import tr
from contextlib import contextmanager
from ctypes import wintypes
import ctypes
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
import winreg

import automatic
import catalog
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


def check_protected_apps():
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
        raise gate.Closed(tr("Отметь хотя бы один сервер v2rayN.", "Select at least one v2rayN server."))
    return min(allowed, key=lambda row: (
        row.approval != priority, delay[row.id] if delay.get(row.id, 0) > 0 else float("inf"),
        row.id != active))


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
    script = ("$exe=" + integration.literal(root / gate.V2RAY_NAME) + "; "
              f"$messages={integration.literal(messages)} | ConvertFrom-Json; "
              "$p=Get-Process v2rayN -ErrorAction SilentlyContinue | Where-Object {$_.Path -eq $exe} | Select-Object -First 1; "
              "if(!$p){throw $messages.start}; $pidV2=$p.Id; "
              f"$profile={integration.literal(payload)} | ConvertFrom-Json; "
              f"$dry=${'true' if dry else 'false'}; ")
    if integration.ps(script + UI, tr("Переключение профиля v2rayN", "Switching v2rayN profile")) != "FOUND":
        raise gate.Closed(tr("v2rayN не подтвердил команду выбора сервера.", "v2rayN did not confirm the server selection."))


def system_proxy(root):
    from browser_setup import INET
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INET) as key:
        if winreg.QueryValueEx(key, "ProxyEnable")[0] != 1:
            raise gate.Closed(tr("В v2rayN нужно включить «Установить системный прокси».", "Enable Set system proxy in v2rayN."))
        setting = str(winreg.QueryValueEx(key, "ProxyServer")[0])
    match = re.search(r"(?:^|;)(?:https=)?(?:127\.0\.0\.1|localhost):(\d+)(?:;|$)", setting, re.I)
    if not match:
        raise gate.Closed(tr("Системный прокси Windows не указывает на локальный порт v2rayN.", "The Windows system proxy does not point to a local v2rayN port."))
    local = ("127.0.0.1", int(match[1]))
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
                                           privacy_cleanup.cookie_exceptions(), lambda *_: None)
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


def prepare(root, profile=None):
    with switching():
        rows = catalog.profiles(root)
        approvals, priority = automatic.preferences()
        if not approvals:
            raise gate.Closed(tr("Отметь хотя бы один сервер v2rayN.", "Select at least one v2rayN server."))
        if not gate.v2ray_running(root):
            subprocess.Popen([str(root / gate.V2RAY_NAME)], cwd=root)
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                try:
                    system_proxy(root)
                    break
                except (OSError, gate.Closed):
                    time.sleep(.25)
        previous = catalog.selected(root)
        with catalog.db(root) as db:
            try:
                delay = dict(db.execute("SELECT IndexId,Delay FROM ProfileExItem WHERE Delay>0"))
            except sqlite3.OperationalError:
                delay = {}
        if profile:
            matching = [row for row in rows if row.id == profile and row.approval in approvals]
            if not matching:
                raise gate.Closed(tr("Профиль этого правила уже недоступен. Проверь галочки v2rayN.", "The rule's profile is unavailable. Check the selected v2rayN servers."))
            target = matching[0]
        else:
            target = select_profile(rows, approvals, priority, previous, delay)
        old = system_proxy(root)
        if target.id != previous:
            check_protected_apps()
            switch(root, target)
        deadline = time.monotonic() + 14
        while time.monotonic() < deadline:
            try:
                if catalog.selected(root) == target.id:
                    route = system_proxy(root)
                    if (target.id == previous or route.pid != old.pid):
                        return target.id
            except (OSError, ValueError, gate.Closed):
                pass
            time.sleep(.25)
        raise gate.Closed(tr("v2rayN не подтвердил смену профиля. Проверь активный сервер в его окне.", "v2rayN did not confirm the change. Check the active server in v2rayN."))


def run():
    seen = set()
    issue = ""
    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    previous_foreground = None
    initial = True
    while True:
        active = None
        focused = None
        try:
            active = catalog.selected(gate.ROOT)
            apps = routing_rules.processes(routing_rules.load())
            present = {rule.id for rule in apps.values()}
            foreground = wintypes.DWORD()
            user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(foreground))
            focused = apps[foreground.value].id if foreground.value in apps else None
            if not initial and not automatic.PURGING.exists():
                chosen = None
                if focused and focused != previous_foreground:
                    chosen = apps[foreground.value]
                elif present - seen:
                    chosen = next(rule for rule in apps.values() if rule.id in present - seen)
                if chosen:
                    try:
                        active = prepare(gate.ROOT, chosen.profile)
                        issue = ""
                    except (OSError, ValueError, KeyError, sqlite3.Error, gate.Closed) as error:
                        issue = f"{chosen.name} · {error}"
            initial = False
            seen, previous_foreground = present, focused
        except (OSError, ValueError, KeyError, sqlite3.Error, gate.Closed) as error:
            issue = str(error)
            previous_foreground = focused
        automatic.write_json(automatic.STATUS, {"time": time.time(), "mode": "global", "active": active,
                                                "pid": os.getpid(), "issue": issue})
        time.sleep(.55)
