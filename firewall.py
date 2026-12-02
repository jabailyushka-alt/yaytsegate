"""Windows Firewall rules that keep rule apps from reaching the internet past the gate.

Each app with a rule gets one outbound Block rule for every address except loopback, so it can
only talk to the local gate or proxy. Setup registers an elevated helper task once (one UAC
prompt); afterwards the app asks that task to resync the rules without prompting again.
"""
import base64
import os
from pathlib import Path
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
    remote = ",".join(f"'{item}'" for item in REMOTE)
    return (
        "$ErrorActionPreference='Stop'; "
        f"$group={integration.literal(GROUP)}; $file={integration.literal(WANTED)}; "
        f"$result={integration.literal(RESULT)}; "
        "try { "
        "$list=@(); if(Test-Path -LiteralPath $file){ $list=@(Get-Content -Raw -LiteralPath $file | ConvertFrom-Json) }; "
        "Get-NetFirewallRule -Group $group -ErrorAction SilentlyContinue | Remove-NetFirewallRule; "
        "$n=0; foreach($p in $list){ "
        " if(($p -is [string]) -and ($p -match '^[A-Za-z]:\\\\[^*?\"<>|]+\\.exe$') -and (Test-Path -LiteralPath $p -PathType Leaf)){ "
        f"  New-NetFirewallRule -DisplayName ('{product.APP_ID}: '+[IO.Path]::GetFileNameWithoutExtension($p)) "
        f"  -Group $group -Direction Outbound -Action Block -Program $p -RemoteAddress @({remote}) -Profile Any | Out-Null; $n++ }} }}; "
        "Set-Content -LiteralPath $result -Value ('ok '+$n) -Encoding UTF8 "
        "} catch { Set-Content -LiteralPath $result -Value ('error '+$_.Exception.Message) -Encoding UTF8; exit 1 }"
    )


def encoded(code):
    return base64.b64encode(code.encode("utf-16-le")).decode("ascii")


def elevated(code, stage):
    """Run PowerShell code with administrator rights: one UAC prompt."""
    inner = encoded(code)
    integration.ps(
        f"$p=Start-Process -FilePath {integration.literal(integration.PS)} -Verb RunAs -Wait -PassThru "
        f"-WindowStyle Hidden -ArgumentList '-NoProfile','-NonInteractive','-EncodedCommand','{inner}'; "
        "if($p.ExitCode){ throw ('exit '+$p.ExitCode) }", stage)


def helper_installed():
    try:
        output = integration.ps(
            f"$t=Get-ScheduledTask -TaskName {integration.literal(HELPER)} -TaskPath '\\' -ErrorAction SilentlyContinue; "
            "if($t){'yes'}", tr("Проверка помощника брандмауэра", "Checking the firewall helper"))
        return output.strip() == "yes"
    except OSError:
        return False


def install_helper():
    """Register the elevated helper task and apply the current list (asks for admin rights once)."""
    action = encoded(sync_script())
    code = (
        f"$task={integration.literal(HELPER)}; "
        "$user=[Security.Principal.WindowsIdentity]::GetCurrent().Name; "
        f"$a=New-ScheduledTaskAction -Execute {integration.literal(integration.PS)} "
        f"-Argument '-NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand {action}'; "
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
    automatic.write_json(WANTED, programs)
    RESULT.unlink(missing_ok=True)
    if helper_installed():
        integration.ps(f"Start-ScheduledTask -TaskPath '\\' -TaskName {integration.literal(HELPER)}",
                       tr("Обновление брандмауэра", "Updating the firewall"))
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and not RESULT.exists():
            time.sleep(.3)
    elif allow_prompt:
        install_helper()
    else:
        raise OSError(tr("Помощник брандмауэра не установлен.", "The firewall helper is not installed."))
    try:
        result = RESULT.read_text(encoding="utf-8-sig").strip()
    except OSError:
        raise OSError(tr("Брандмауэр не ответил.", "The firewall did not respond.")) from None
    if not result.startswith("ok"):
        raise OSError(result.removeprefix("error ").strip())
    return int(result.split()[1])


def remove_all():
    """Delete this app's firewall rules and helper task (one UAC prompt)."""
    elevated(f"Get-NetFirewallRule -Group {integration.literal(GROUP)} -ErrorAction SilentlyContinue | Remove-NetFirewallRule; "
             f"Unregister-ScheduledTask -TaskName {integration.literal(HELPER)} -TaskPath '\\' -Confirm:$false -ErrorAction SilentlyContinue",
             tr("Удаление правил брандмауэра", "Removing firewall rules"))
    WANTED.unlink(missing_ok=True)

