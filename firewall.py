"""Windows Firewall rules that keep rule apps from reaching the internet past the gate.

Each app with a rule gets one outbound Block rule for every address except loopback, so it can
only talk to the local gate or proxy. Setup registers an elevated helper task once (one UAC
prompt); afterwards the app asks that task to resync the rules without prompting again.
"""
import base64
import os
from pathlib import Path
import sys
import time

import automatic
import gate
from i18n import tr
import integration
import product

GROUP = product.APP_ID + " strict"
HELPER = product.APP_ID + " Firewall"
WANTED = gate.ENV / "firewall-programs.json"
RESULT = gate.ENV / "firewall-result.txt"
REMOTE = ("0.0.0.0-126.255.255.255", "128.0.0.0-255.255.255.255",
          "::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff")


def sync_script():
    """PowerShell run elevated: rebuild only this app's rule group from the wanted list."""
    import policy_sync
    remote = ",".join(f"'{item}'" for item in REMOTE)
    return (
        policy_sync.script() +
        "$ErrorActionPreference='Stop'; "
        f"$group={integration.literal(GROUP)}; $file={integration.literal(WANTED)}; "
        f"$result={integration.literal(RESULT)}; "
        "try { "
        "$list=@(); if(Test-Path -LiteralPath $file){ $list=@((Get-Content -Raw -LiteralPath $file | ConvertFrom-Json) | ForEach-Object { $_ }) }; "
        "Get-NetFirewallRule -Group $group -ErrorAction SilentlyContinue | Remove-NetFirewallRule; "
        "$n=0; foreach($p in $list){ "
        " if(($p -is [string]) -and ($p -match '^[A-Za-z]:\\\\[^*?\"<>|]+\\.exe$')){ "
        f"  New-NetFirewallRule -DisplayName ('{product.APP_ID}: '+[IO.Path]::GetFileNameWithoutExtension($p)) "
        f"  -Group $group -Direction Outbound -Action Block -Program $p -RemoteAddress @({remote}) -Profile Any | Out-Null; $n++ }} }}; "
        "Set-Content -LiteralPath $result -Value ('ok '+$n) -Encoding UTF8 "
        "} catch { Set-Content -LiteralPath $result -Value ('error '+$_.Exception.Message) -Encoding UTF8; exit 1 }"
    )


def hidden_host():
    """conhost --headless runs PowerShell without the console window that otherwise flashes for a moment."""
    host = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "conhost.exe"
    try:
        build = sys.getwindowsversion().build
    except AttributeError:
        build = 0
    return host if host.is_file() and build >= 18362 else None


def launch(code):
    """(program, arguments) that run this PowerShell code without a window."""
    arguments = f"-NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand {encoded(code)}"
    host = hidden_host()
    if host:
        return str(host), f'--headless "{integration.PS}" {arguments}'
    return str(integration.PS), arguments


def current_user():
    """DOMAIN\\user of the person at the keyboard. An elevated PowerShell may run as another (admin) account,
    so the name is taken here, before elevation."""
    domain, user = os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", "")
    return f"{domain}\\{user}" if domain and user else user


def encoded(code):
    return base64.b64encode(code.encode("utf-16-le")).decode("ascii")


def elevated(code, stage):
    """Run PowerShell code with administrator rights: one UAC prompt.
    The code is passed as a file: encoded twice it would not fit on a command line."""
    import tempfile
    folder = Path(tempfile.mkdtemp(prefix="yg-admin-"))
    script = folder / "run.ps1"
    script.write_text("$ErrorActionPreference='Stop'; " + code, encoding="utf-8-sig")
    arguments = f'-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File "{script}"'
    host = hidden_host()
    program, arguments = (str(host), f'--headless "{integration.PS}" {arguments}') if host else         (str(integration.PS), arguments)
    try:
        integration.ps(
            f"$p=Start-Process -FilePath {integration.literal(program)} -Verb RunAs -Wait -PassThru "
            f"-WindowStyle Hidden -ArgumentList {integration.literal(arguments)}; "
            "if($p.ExitCode){ throw ('exit '+$p.ExitCode) }", stage)
    finally:
        import shutil
        shutil.rmtree(folder, ignore_errors=True)


def helper_state():
    """"missing", "old" (opens a console window or runs as another account) or "ok"."""
    try:
        output = integration.ps(
            f"$t=Get-ScheduledTask -TaskName {integration.literal(HELPER)} -TaskPath '\\' -ErrorAction SilentlyContinue; "
            "if($t){ $t.Actions[0].Execute + '|' + $t.Principal.UserId + '|' + $t.Actions[0].Arguments }",
            tr("Проверка помощника брандмауэра", "Checking the firewall helper")).strip()
    except OSError:
        return "missing"
    if not output:
        return "missing"
    execute, _sep, rest = output.partition("|")
    user, _sep, arguments = rest.partition("|")
    if arguments.strip() != launch(sync_script())[1].strip():
        return "old"   # an earlier version of the helper script
    wanted_host = hidden_host()
    if wanted_host and Path(execute).name.casefold() != "conhost.exe":
        return "old"
    own = os.environ.get("USERNAME", "").casefold()
    if own and user and user.split("\\")[-1].casefold() != own:
        return "old"
    return "ok"


def helper_installed():
    return helper_state() != "missing"


def install_helper():
    """Register the elevated helper task and apply the current list (asks for admin rights once)."""
    program, arguments = launch(sync_script())
    code = (
        f"$task={integration.literal(HELPER)}; "
        f"$user={integration.literal(current_user())}; "
        f"$a=New-ScheduledTaskAction -Execute {integration.literal(program)} "
        f"-Argument {integration.literal(arguments)}; "
        "$p=New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest; "
        "$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 2); "
        "Register-ScheduledTask -TaskPath '\\' -TaskName $task -Action $a -Principal $p -Settings $s -Force | Out-Null; "
        "Start-ScheduledTask -TaskPath '\\' -TaskName $task"
    )
    elevated(code, tr("Настройка брандмауэра Windows", "Setting up Windows Firewall"))


def wanted():
    """Executables that must not bypass the gate: app rules minus the apps neighbours keep."""
    import neighbors
    import routing_rules
    skip = neighbors.bypass_apps()
    programs = []
    for rule in routing_rules.load():
        if rule.kind == "app" and Path(rule.target).name.casefold() not in skip and Path(rule.target).is_file():
            programs.append(rule.target)
    return sorted(dict.fromkeys(programs), key=str.casefold)


def current():
    output = integration.ps(
        f"Get-NetFirewallRule -Group {integration.literal(GROUP)} -ErrorAction SilentlyContinue | "
        "Get-NetFirewallApplicationFilter | ForEach-Object { $_.Program }",
        tr("Чтение правил брандмауэра", "Reading firewall rules"))
    return sorted({line.strip() for line in output.splitlines() if line.strip()}, key=str.casefold)


def in_sync(programs=None):
    programs = wanted() if programs is None else programs
    return {os.path.normcase(item) for item in current()} == {os.path.normcase(item) for item in programs}


def sync(programs=None, *, allow_prompt=True):
    """Bring the firewall in line with the rules. Returns the number of blocked apps."""
    programs = wanted() if programs is None else programs
    import diagnostics
    automatic.write_json(WANTED, programs)
    RESULT.unlink(missing_ok=True)
    state = helper_state()
    diagnostics.log("firewall", f"sync start: {len(programs)} apps, helper {state}, prompt {allow_prompt}")
    if state == "ok" or (state == "old" and not allow_prompt):
        integration.ps(f"Start-ScheduledTask -TaskPath '\\' -TaskName {integration.literal(HELPER)}",
                       tr("Обновление брандмауэра", "Updating the firewall"))
    elif allow_prompt:
        install_helper()   # registers the task and starts it once
    else:
        raise OSError(tr("Помощник брандмауэра не установлен.", "The firewall helper is not installed."))
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not RESULT.exists():
        time.sleep(.3)
    try:
        result = RESULT.read_text(encoding="utf-8-sig").strip()
    except OSError:
        raise OSError(tr("Брандмауэр не ответил.", "The firewall did not respond.")) from None
    diagnostics.log("firewall", "sync result: " + result[:300])
    if not result.startswith("ok"):
        raise OSError(result.removeprefix("error ").strip())
    count = int(result.split()[1])
    if count < len(programs):   # say so instead of silently asking to update again
        raise OSError(tr(f"Брандмауэр закрыл {count} из {len(programs)} программ. Отправь отчёт из «Диагностики».",
                         f"The firewall covered {count} of {len(programs)} apps. Send the report from Diagnostics."))
    return count


def remove_all():
    """Delete this app's firewall rules and helper task (one UAC prompt)."""
    elevated(f"Get-NetFirewallRule -Group {integration.literal(GROUP)} -ErrorAction SilentlyContinue | Remove-NetFirewallRule; "
             f"Unregister-ScheduledTask -TaskName {integration.literal(HELPER)} -TaskPath '\\' -Confirm:$false -ErrorAction SilentlyContinue",
             tr("Удаление правил брандмауэра", "Removing firewall rules"))
    WANTED.unlink(missing_ok=True)

