"""Track the exact browser, task and Windows Filtering Platform changes we own."""
from i18n import tr
import base64
from collections import Counter
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import platform
import ssl
import subprocess
import sys
import time
import tempfile

import automatic as runtime
import browser_policy as legacy
import browser_setup as browsers
import catalog
from gate import ENV
import product
import wfp

STATE = ENV / "installed-protection.json"
REPORT = ENV / "setup-diagnostics.txt"
TASK = "Claude Gate Background"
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
    encoded = base64.b64encode(full.encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run([str(PS), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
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
       "$socket=Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 10883 -State Listen -ErrorAction SilentlyContinue; "
       "$old=if($socket){Get-Process -Id $socket.OwningProcess -ErrorAction SilentlyContinue}; "
       "Stop-ScheduledTask -InputObject $existing; "
       "if($old -and $old.Path -eq $existing.Actions[0].Execute){ "
       "Wait-Process -Id $old.Id -Timeout 7 -ErrorAction SilentlyContinue }; "
       "Start-Sleep -Milliseconds 800 }; "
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
        raise RuntimeError(tr("Фоновая задача изменена вне Claude Gate. Её настройки сохранены.", "The background task was changed outside Gate. Its settings were preserved."))
    code = (f"$task='{TASK}'; $t=Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue; "
            "if($t){Stop-ScheduledTask -InputObject $t; Unregister-ScheduledTask -InputObject $t -Confirm:$false}; ")
    if previous:
        code += f"Register-ScheduledTask -TaskName $task -Xml {literal(previous['xml'])} -Force | Out-Null; "
        if previous["running"]:
            code += "Start-ScheduledTask -TaskName $task"
    ps(code, tr("Восстановление фоновой задачи", "Restoring the background task"))


def elevated(arguments, stage):
    if getattr(sys, "frozen", False):
        exe, args = sys.executable, subprocess.list2cmdline(arguments)
    else:
        exe = sys.executable
        args = subprocess.list2cmdline([str(Path(__file__).with_name("settings_app.py")), *arguments])
    code = (f"$p=Start-Process -FilePath {literal(exe)} -ArgumentList {literal(args)} "
            "-Verb RunAs -PassThru -Wait -WindowStyle Hidden; "
            "if($p.ExitCode -ne 0){throw ('Компонент установки завершился с кодом ' + $p.ExitCode)}")
    ps(code, stage)


def change_firewall(enable):
    elevated(["--network-rule-on" if enable else "--network-rule-off"], tr("Правила брандмауэра Claude Desktop", "Claude Desktop firewall rules"))
    if wfp.status() != enable:
        raise RuntimeError(tr("Windows не подтвердила правила для Claude Desktop.", "Windows did not confirm the Claude Desktop rules."))


def apply_browser_rules(changes, restore=False):
    if not changes:
        return []
    action = browsers.restore if restore else browsers.apply
    try:
        return action(changes) or []
    except PermissionError:
        pass
    with tempfile.NamedTemporaryFile(prefix="policies-", suffix=".json", dir=ENV, delete=False) as file:
        plan = Path(file.name)
    try:
        runtime.write_json(plan, {"changes": changes, "restore": restore, "user": os.environ.get("USERPROFILE")})
        elevated(["--browser-policy-plan", str(plan)], tr("Правила браузеров", "Browser rules"))
        result = runtime.read_json(plan)
        if "result" not in result:
            raise RuntimeError(tr("Windows не подтвердила изменение правил браузеров.", "Windows did not confirm the browser rule changes."))
        return result["result"]
    finally:
        plan.unlink(missing_ok=True)


def run_browser_plan(filename):
    plan = Path(filename).resolve()
    if plan.parent != ENV.resolve() or not plan.name.startswith("policies-") or plan.suffix != ".json":
        raise ValueError("Invalid policy plan path")
    data = runtime.read_json(plan)
    if data["user"] != os.environ.get("USERPROFILE") or not all(browsers.allowed_change(row) for row in data["changes"]):
        raise ValueError("Invalid policy plan")
    action = browsers.restore if data["restore"] else browsers.apply
    runtime.write_json(plan, {"result": action(data["changes"]) or []})


def verify_worker(exe, *, global_mode=False):
    from gate import Closed, LISTENER, local_side, process_details, tcp_table
    from desktop import ADDRESS
    for _ in range(36):
        if global_mode:
            try:
                snapshot = runtime.read_json(runtime.STATUS)
                if (snapshot.get("mode") == "global" and 0 <= time.time() - snapshot["time"] < 4 and
                        process_details(snapshot["pid"])[0] == Path(exe).resolve()):
                    return
            except (OSError, TypeError, ValueError, KeyError, Closed):
                pass
            time.sleep(.3)
            continue
        owners = {local_side(r): r.pid for r in tcp_table()
                  if r.state == 2 and local_side(r) in (LISTENER, ADDRESS)}
        if len(owners) == 2 and len(set(owners.values())) == 1:
            try:
                path, _ = process_details(next(iter(owners.values())))
                if path == Path(exe).resolve():
                    return
            except Exception:
                pass
        time.sleep(.3)
    raise RuntimeError(tr("Windows не запустила фоновую защиту.", "Windows did not start the background task."))


def gate_pac(value):
    if not value or not isinstance(value[0], str):
        return False
    address = value[0]
    if address.startswith("{"):
        try:
            address = json.loads(address).get("ProxyPacUrl", "")
        except ValueError:
            return False
    if not address.startswith(legacy.PAC_TYPE):
        return False
    try:
        content = base64.b64decode(address[len(legacy.PAC_TYPE):]).decode()
    except (ValueError, UnicodeError):
        return False
    return ('protectedDomain = "claude.ai"' in content and
            ("127.0.0.1:10883" in content or "127.0.0.1:10808" in content))


def migration_rules(record):
    rows = []
    for item in (record.get("browser_rules", []) + record.get("cookie_rules", [])):
        if browsers.read(item["path"], item["name"]) != item["after"]:
            continue
        baseline = item["before"]
        if gate_pac(baseline):
            baseline = None
        if (item["name"], item["path"], baseline) == ("Mode", legacy.FIREFOX[0], ["autoConfig", 1]):
            if gate_pac(browsers.read(legacy.FIREFOX[0], "AutoConfigURL")):
                baseline = None
        if item["after"] != baseline:
            rows.append({**item, "before": item["after"], "after": baseline})
    return rows


def legacy_firewall_rules():
    return (
        "$packageMap='HKCU:\\Software\\Classes\\Local Settings\\Software\\Microsoft\\Windows\\CurrentVersion\\AppContainer\\Mappings'; "
        "$sid=@(Get-ChildItem -LiteralPath $packageMap -ErrorAction SilentlyContinue | "
        "Where-Object {$_.GetValue('Moniker') -eq 'Claude_pzs8sxrjxfjjc'} | ForEach-Object PSChildName); "
        "$rules=@(Get-NetFirewallRule -PolicyStore PersistentStore -ErrorAction Stop | "
        "Where-Object {$_.Enabled -eq 'True' -and $_.Direction -eq 'Outbound' -and $_.Action -eq 'Block' -and "
        "($_.DisplayName -in @('Selective-Claude-Desktop-1','Selective-Claude-Desktop-2','Selective-Claude-Desktop-3') "
        "-or $_.Name -eq 'Selective-Claude-Package')} | Where-Object {"
        "$app=$_ | Get-NetFirewallApplicationFilter; ( $app.Package -in $sid -and $app.Package ) "
        "-or $app.Program -match '\\\\WindowsApps\\\\Claude_[^\\\\]+pzs8sxrjxfjjc\\\\app\\\\'}); "
    )


def prepare_global(root, exe):
    current = state()
    if current and current.get("mode") == "global" and current.get("ready") and current["exe"] == str(exe):
        return current
    registered = inspect_task()
    if registered and (registered["count"] != 1 or registered["args"] != "--background" or
                       Path(registered["exe"]).name.casefold() not in {"claudeautomation.exe", "claudegate.exe"}):
        raise RuntimeError(tr("Имя фоновой задачи уже занято другой программой.", "Another app is already using the background task name."))
    if current and not current.get("ready"):
        raise RuntimeError(tr("Есть незавершённая предыдущая установка. Выполни откат перед обновлением.", "An earlier installation is incomplete. Roll it back before updating."))
    record = {"mode": "global", "ready": False, "exe": str(exe), "version": product.VERSION, "task_touched": False,
              "task_before": None, "browser_rules": [], "cookie_rules": [], "browsers": [],
              "unavailable": [], "cookies": False, "firewall": False}
    converting = current and current.get("mode") != "global"
    rules = migration_rules(current) if converting else []
    had_wfp = bool(converting and wfp.status())
    write_state(record)
    try:
        apply_browser_rules(rules)
        if had_wfp:
            change_firewall(False)
        if not runtime.PREFS.exists():
            allowed, priority = runtime.preferences(catalog.profiles(root))
            runtime.write_json(runtime.PREFS, {"approved": sorted(allowed), "priority": priority})
        record["task_touched"] = True
        write_state(record)
        install_task(exe)
        verify_worker(exe, global_mode=True)
        if converting and ps(legacy_firewall_rules() + "$rules.Count", tr("Проверка старых правил", "Checking for legacy rules")) != "0":
            elevated(["--remove-legacy-desktop"], tr("Отключение старых правил Claude Desktop", "Removing legacy Claude Desktop rules"))
        record["ready"] = True
        write_state(record)
        return record
    except Exception as problem:
        try:
            if record["task_touched"]:
                replace_task(registered, exe)
            apply_browser_rules(rules, restore=True)
            if had_wfp and not wfp.status():
                change_firewall(True)
            if current:
                write_state(current)
            else:
                STATE.unlink(missing_ok=True)
        except Exception as rollback_error:
            reason = tr("Откат установки", "Setup rollback")
            raise RuntimeError(f"{problem}\n\n{reason}\n{rollback_error}") from problem
        raise


def existing_pac():
    if legacy.policy_status():
        return legacy.read_value(legacy.FIREFOX)
    return None


def rules_for_browsers():
    found = browsers.discover()
    applied, unavailable, changes = [], [], []
    try:
        pac = existing_pac() or browsers.system_pac()
    except ValueError:
        pac = None
    for browser, path in found:
        policies = browsers.proxy_changes(browser, pac) if browser.policy and pac else None
        if policies is None:
            unavailable.append(browser.name)
            continue
        applied.append({"name": browser.name, "exe": str(path), "rules": policies})
        changes.extend(policies)
    return applied, unavailable, changes


def initialize(root, exe):
    current = state()
    if current and current.get("ready") and current["exe"] == str(exe):
        return current
    if current and not current.get("ready"):
        raise RuntimeError(tr("Есть незавершённая настройка. Сначала выберите «Убрать правила защиты».", "Setup is incomplete. Disconnect the integration before trying again."))
    registered = inspect_task()
    if registered and (registered["count"] != 1 or registered["args"] != "--background" or
                       Path(registered["exe"]).name.casefold() not in {"claudeautomation.exe", "claudegate.exe"}):
        raise RuntimeError(tr("Другая программа уже использует задачу Claude Gate Background.", "Another app is already using the Claude Gate Background task."))
    found, unavailable, entries = rules_for_browsers() if not current else (
        current["browsers"], current["unavailable"], [])
    previous = {"browser_rules": entries, "browsers": found, "unavailable": unavailable,
                "cookie_rules": [], "cookies": False, "firewall": False,
                "task_before": registered, "task_touched": False}
    record = {**(current or previous), "exe": str(exe), "ready": False}
    write_state(record)
    try:
        if not current:
            apply_browser_rules(entries)
            try:
                import desktop
                desktop.package_sid()
            except Exception:
                pass  # Claude Desktop is optional.
            else:
                if not wfp.status():
                    record["firewall"] = True
                    write_state(record)
                    change_firewall(True)
        if not runtime.PREFS.exists():
            approved, priority = runtime.preferences(catalog.profiles(root))
            runtime.write_json(runtime.PREFS, {"approved": sorted(approved), "priority": priority})
        record["task_touched"] = True
        write_state(record)
        install_task(exe)
        verify_worker(exe)
        record["ready"] = True
        write_state(record)
        return record
    except Exception as initial_error:
        try:
            if current:
                replace_task(registered, exe)
                write_state(current)
            else:
                rollback(record)
        except Exception as rollback_error:
            reason = tr("Откат также не завершился", "Rollback also failed")
            raise RuntimeError(f"{initial_error}\n\n{reason}\n{rollback_error}") from initial_error
        raise


def rollback(record=None):
    record = record or state()
    if not record:
        return
    if record["task_touched"]:
        replace_task(record["task_before"], record["exe"])
        record["task_touched"] = False
        write_state(record)
    conflicts = apply_browser_rules(record["cookie_rules"] + record["browser_rules"], restore=True)
    if record["firewall"] and wfp.status():
        change_firewall(False)
    if conflicts:
        record.update(ready=False, firewall=False, cookie_rules=[], browser_rules=conflicts)
        write_state(record)
        raise RuntimeError(tr("Настройки, изменённые вне Claude Gate, сохранены. Резервная копия осталась на диске.", "Settings changed outside Gate and the backup were preserved."))
    STATE.unlink(missing_ok=True)


def set_cookies(enable):
    record = state()
    if not record or not record["ready"]:
        raise RuntimeError(tr("Сначала установите защиту Windows.", "Complete Windows setup first."))
    if enable == record["cookies"]:
        return record
    if not enable:
        if apply_browser_rules(record["cookie_rules"], restore=True):
            raise RuntimeError(tr("Некоторые правила cookies были изменены вне программы.", "Some cookie rules were changed outside Gate."))
        record.update(cookies=False, cookie_rules=[], cookie_skipped=[])
    else:
        rows, skipped = [], []
        for browser, _ in browsers.discover():
            changes = browsers.cookie_changes(browser) if browser.policy else None
            if changes is None:
                skipped.append(browser.name)
            else:
                rows.extend(changes)
        record.update(cookies=True, cookie_rules=rows, cookie_skipped=skipped)
        write_state(record)
        try:
            apply_browser_rules(rows)
        except BaseException:
            apply_browser_rules(rows, restore=True)
            record.update(cookies=False, cookie_rules=[], cookie_skipped=[])
            write_state(record)
            raise
    write_state(record)
    return record


def protected_paths():
    record = state()
    if not record or not record.get("ready"):
        return []
    return [Path(browser["exe"]) for browser in record["browsers"] if
            Path(browser["exe"]).is_file() and all(
                browsers.read(row["path"], row["name"]) == row["after"] for row in browser["rules"])]


def connection_report():
    from gate import Closed, LISTENER, TARGET, local_side, process_details, tcp_table

    lines = [f"{tr('Диагностика подключения', 'Connection diagnostics')} · {product.NAME} {product.VERSION}"]
    record = state()
    if not record or not record.get("ready"):
        return "\n".join([*lines, tr("Настройка защиты ещё не завершена.", "Setup is incomplete.")])
    if record.get("mode") == "global":
        try:
            details = runtime.read_json(runtime.STATUS)
            fresh = details.get("mode") == "global" and 0 <= time.time() - details["time"] < 12
        except (OSError, ValueError, KeyError, TypeError):
            fresh, details = False, {}
        lines.append(tr("Маршрут · системный прокси v2rayN", "Route · v2rayN system proxy"))
        lines.append(tr("Автопереключение · ", "Auto-switching · ") + (tr("работает", "ready") if fresh else tr("фоновая задача не ответила", "background task did not respond")))
        if fresh and details.get("issue"):
            lines.append(details["issue"])
        return "\n".join(lines)
    paths = protected_paths()
    lines.append(tr("Браузеры с правилами · ", "Browsers with rules · ") + (", ".join(path.name for path in paths) or tr("нет", "none")))
    if record.get("unavailable"):
        lines.append(tr("Браузеры без правил · ", "Browsers without rules · ") + ", ".join(record["unavailable"]))
    try:
        has_desktop_rule = wfp.status()
    except OSError:
        lines.append(tr("Правила Claude Desktop · Windows не разрешила проверить", "Claude Desktop rules · Windows denied access"))
    else:
        lines.append(tr("Правила Claude Desktop · ", "Claude Desktop rules · ") + (tr("действуют", "active") if has_desktop_rule else tr("отсутствуют", "missing")))
    lines.append(tr("Блокировка cookies · ", "Cookie blocking · ") + (tr("включена", "enabled") if record.get("cookies") else tr("выключена", "disabled")))
    if runtime.PURGING.exists():
        return "\n".join([*lines, tr("Обнаружена блокировка на время очистки данных.", "Data cleanup is in progress.")])
    try:
        info = runtime.read_json(runtime.STATUS)
        if time.time() - info["time"] > 18:
            raise ValueError("Stale background status")
    except (OSError, KeyError, TypeError, ValueError):
        return "\n".join([*lines, tr("Фоновая задача не отвечает.", "The background task is not responding.")])
    if info.get("config_error"):
        return "\n".join([*lines, tr("Фоновая задача не смогла прочитать профили v2rayN или список разрешений.", "The background task could not read the v2rayN profiles or selected servers.")])
    selected, checked = info.get("selected", "—"), len(info.get("delay", {}))
    lines.append(tr(f"Серверы · отмечено {selected}, прошли проверку {checked}",
                    f"Servers · {selected} selected, {checked} passed checks"))
    if info.get("selected", 0) > info.get("loaded", 0):
        lines.append(tr("Часть выбранных профилей изменилась или недоступна в v2rayN.", "Some selected profiles changed or are unavailable in v2rayN."))
    for reason, count in Counter(info.get("issues", {}).values()).items():
        lines.append(f"{runtime.failure(reason, tr('Проверка не завершилась', 'Check did not finish'))} · {count}")
    if not info.get("active"):
        return "\n".join([*lines, tr("Подходящего защищённого соединения пока нет.", "No eligible protected connection is available.")])
    try:
        pids = {row.pid for row in tcp_table() if row.state == 2 and local_side(row) == LISTENER}
        if len(pids) != 1:
            raise Closed("Expected one protected listener")
        owner = next(iter(pids))
        if process_details(owner)[0] != Path(record["exe"]).resolve():
            raise Closed("Unexpected protected listener owner")
        route = runtime.Route((), LISTENER, owner)
        with closing(runtime.HealthConnection(route, TARGET)) as connection:
            connection.request("HEAD", "/")
            status = connection.getresponse().status
    except ssl.SSLCertVerificationError:
        lines.append(tr("Claude через защищённый прокси · ошибка сертификата", "Claude through the protected proxy · certificate error"))
    except (OSError, Closed, http.client.HTTPException):
        lines.append(tr("Claude через защищённый прокси · нет HTTPS-ответа", "Claude through the protected proxy · no HTTPS response"))
    else:
        lines.append(tr(f"Claude через защищённый прокси · сервер ответил HTTP {status}",
                        f"Claude through the protected proxy · HTTP {status}"))
    return "\n".join(lines)
