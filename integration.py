"""Install and verify the background task owned by this application."""
from i18n import tr
import base64
import json
import os
from pathlib import Path
import platform
import subprocess
import time

import automatic as runtime
from gate import Closed, ENV, process_details
import product

STATE = ENV / product.STATE_FILE
REPORT = ENV / "setup-diagnostics.txt"
TASK = product.APP_ID + " Background"
PS = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"


def state():
    return runtime.read_json(STATE) if STATE.exists() else None


def write_state(record):
    runtime.write_json(STATE, record)


def ps(code, stage=None):
    stage = stage or tr("Команда Windows", "Windows command")
    full = ("$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; try {\n") + code + """
    } catch {
        $native = $_.Exception
        while ($native.InnerException) { $native = $native.InnerException }
        $details = [ordered]@{ message=$native.Message; id=$_.FullyQualifiedErrorId
            hresult=('0x{0:X8}' -f $native.HResult); native=$native.NativeErrorCode }
        [Console]::Error.WriteLine(($details | ConvertTo-Json -Compress))
        exit 1
    }
    exit 0
    """
    # The code goes through standard input: long scripts don't fit on a command line (32K characters).
    reader = "[Console]::InputEncoding=[Text.Encoding]::UTF8; $c=[Console]::In.ReadToEnd(); Invoke-Expression $c"
    try:
        result = subprocess.run([str(PS), "-NoProfile", "-NonInteractive", "-Command", reader], input=full,
                                capture_output=True, encoding="utf-8", errors="replace", timeout=53,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as error:
        raise OSError(f"{stage}\n" + tr("Windows не ответила за 53 секунды.", "Windows did not respond within 53 seconds.")) from error
    except OSError as error:
        message = tr("Не удалось запустить PowerShell.", "Could not start PowerShell.")
        raise OSError(f"{stage}\n{message} {error.strerror or error}") from error
    if result.returncode:
        raise OSError(f"{stage}\n{error_detail(result)}")
    return result.stdout.strip()


def error_detail(result):
    for line in reversed(result.stderr.splitlines()):
        try:
            note = json.loads(line.lstrip("\ufeff"))
            if not isinstance(note, dict) or not note.get("message"):
                continue
        except ValueError:
            continue
        if note.get("native") == 1223:
            return tr("Запрос прав администратора был отменён (1223).", "The administrator prompt was canceled (1223).")
        suffix = " · ".join(str(note[key]) for key in ("hresult", "id") if note.get(key))
        return f"{note['message']}\n{suffix}".strip()
    lines = [line.strip() for line in result.stderr.splitlines() if line.strip()
             and not line.startswith(("#< CLIXML", "<Objs"))]
    return "\n".join(lines)[:650] if lines else tr(f"PowerShell завершился с кодом {result.returncode}.",
                                                  f"PowerShell exited with code {result.returncode}.")


def setup_report(error):
    detail = str(error)
    home = os.environ.get("USERPROFILE")
    if home:
        detail = detail.replace(home, "%USERPROFILE%").replace(home.lower(), "%USERPROFILE%")
    report = f"{product.NAME} {product.VERSION}\nWindows {platform.version()}\n\n{detail}"
    try:
        REPORT.write_text(report, encoding="utf-8")
    except OSError:
        pass
    return report


def literal(text):
    return "'" + str(text).replace("'", "''") + "'"


def inspect_task():
    output = ps(
        f"$task={literal(TASK)}; "
        "$t=Get-ScheduledTask | Where-Object { $_.TaskName -eq $task -and $_.TaskPath -eq '\\' } | Select-Object -First 1; "
        "if($t){$xml=Export-ScheduledTask -InputObject $t; "
        "[pscustomobject]@{exe=$t.Actions[0].Execute;args=$t.Actions[0].Arguments;count=@($t.Actions).Count;"
        "running=($t.State -eq 'Running');xml=$xml}|ConvertTo-Json -Compress}",
        tr("Проверка фоновой задачи", "Checking the background task"),
    )
    return json.loads(output) if output else None


def install_task(exe):
    ps(f"$task='{TASK}'; $exe={literal(exe)}; "
       "$existing=Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue; "
       "if($existing -and $existing.State -eq 'Running'){ "
       "Stop-ScheduledTask -InputObject $existing; Start-Sleep -Milliseconds 800 }; "
       "$user=[Security.Principal.WindowsIdentity]::GetCurrent().Name; "
       "$a=New-ScheduledTaskAction -Execute $exe -Argument '--background' -WorkingDirectory (Split-Path -Parent $exe); "
       "$atLogon=New-ScheduledTaskTrigger -AtLogOn -User $user; "
       "$heartbeat=New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(1)) "
       "-RepetitionInterval (New-TimeSpan -Minutes 1); "
       "$p=New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited; "
       "$s=New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([timespan]::Zero) -StartWhenAvailable "
       "-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew "
       "-RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1); "
       "Register-ScheduledTask -TaskName $task -Action $a -Trigger @($atLogon,$heartbeat) -Principal $p -Settings $s -Force | Out-Null; "
       "Start-ScheduledTask -TaskName $task", tr("Установка фоновой задачи", "Installing the background task"))


def replace_task(previous, current_exe):
    latest = inspect_task()
    if latest and (Path(latest["exe"]) != Path(current_exe) or latest["args"] != "--background"):
        if previous and latest["exe"] == previous["exe"] and latest["args"] == previous["args"]:
            return
        raise RuntimeError(tr("Фоновая задача изменена вне Яйцегейта. Её настройки сохранены.", "The background task was changed outside Gate. Its settings were preserved."))
    code = (f"$task='{TASK}'; $t=Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue; "
            "if($t){Stop-ScheduledTask -InputObject $t; Unregister-ScheduledTask -InputObject $t -Confirm:$false}; ")
    if previous:
        code += f"Register-ScheduledTask -TaskName $task -Xml {literal(previous['xml'])} -Force | Out-Null; "
        if previous["running"]:
            code += "Start-ScheduledTask -TaskName $task"
    ps(code, tr("Восстановление фоновой задачи", "Restoring the background task"))


def verify_worker(exe):
    for _ in range(36):
        try:
            snapshot = runtime.read_json(runtime.STATUS)
            if (snapshot.get("mode") == "global" and 0 <= time.time() - snapshot["time"] < 4 and
                    process_details(snapshot["pid"])[0] in (exe.resolve(), exe.resolve().with_name("yaytsegate-core.exe"))):
                return
        except (OSError, TypeError, ValueError, KeyError, Closed):
            pass
        time.sleep(.3)
    raise RuntimeError(tr("Windows не запустила фоновую задачу.", "Windows did not start the background task."))


def prepare_global(exe):
    exe = exe.resolve()
    if exe.name.casefold() != product.EXECUTABLE.casefold() or not exe.is_file():
        raise ValueError(tr("Исполняемый файл программы не найден.", "The application executable was not found."))
    current = state()
    registered = inspect_task()
    if current and not current.get("ready"):
        raise RuntimeError(tr("Отключи незавершённую настройку перед повтором.", "Disconnect the incomplete setup before retrying."))
    if registered and (registered["count"] != 1 or registered["args"] != "--background" or
                       not current or Path(registered["exe"]).resolve() != Path(current["exe"]).resolve()):
        raise RuntimeError(tr("Имя фоновой задачи уже используется другой программой.",
                              "Another app is already using the background task name."))
    if current and registered and registered["running"] and Path(current["exe"]).resolve() == exe:
        return current

    record = {"mode": "global", "ready": False, "exe": str(exe), "version": product.VERSION}
    write_state(record)
    try:
        install_task(exe)
        verify_worker(exe)
        record["ready"] = True
        write_state(record)
    except Exception:
        replace_task(registered, exe)
        if current:
            write_state(current)
        else:
            STATE.unlink(missing_ok=True)
        raise
    return record


def rollback():
    record = state()
    if record:
        replace_task(None, record["exe"])
        STATE.unlink(missing_ok=True)
    import link_router
    link_router.unregister()


def connection_report():
    import clients
    import strict_gate

    lines = [f"{tr('Диагностика подключения', 'Connection diagnostics')} · {product.NAME} {product.VERSION}"]
    record = state()
    if not record or not record.get("ready"):
        return "\n".join([*lines, tr("Настройка ещё не завершена.", "Setup is incomplete.")])
    try:
        details = runtime.read_json(runtime.STATUS)
        fresh = details.get("mode") == "global" and 0 <= time.time() - details["time"] < 12
    except (OSError, ValueError, KeyError, TypeError):
        fresh, details = False, {}
    found = clients.discover(0)
    lines.append(tr("Найденные программы:", "Detected clients:"))
    for item in found:
        lines.append(f"  · {clients.backend(item).describe()}")
    try:
        client = clients.active(found)
        lines.append(tr("Используется · ", "In use · ") + client.name)
        if client.running:
            lines.append(tr("Локальный прокси · порт ", "Local proxy · port ") + str(client.proxy_port()))
    except (Closed, OSError, ValueError) as error:
        lines.append(str(error))
    strict = details.get("strict") or {}
    if strict_gate.enabled():
        lines.append(tr("Строгий режим · порт ", "Strict mode · port ") + str(strict.get("port", "—")))
        if strict.get("last_block"):
            lines.append(tr("Последняя блокировка · ", "Last block · ") + strict["last_block"])
    lines.append(tr("Автопереключение · ", "Auto-switching · ") +
                 (tr("работает", "ready") if fresh else tr("фоновая задача не ответила", "background task did not respond")))
    if fresh and details.get("issue"):
        lines.append(details["issue"])
    return "\n".join(lines)
