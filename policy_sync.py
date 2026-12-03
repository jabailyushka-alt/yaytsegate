"""Browser policies go through the administrator helper.

HKCU\\Software\\Policies is read-only without administrator rights. So Yaytsegate copies the browsers'
policy keys into its own mirror (HKCU\\Software\\Yaytsegate\\PolicyMirror), makes its changes there, and hands
only the difference to the helper task that the firewall already uses (one UAC prompt when it is installed).
Values of other programs are copied as they are, so the difference never touches them.
"""
import time
import winreg as reg

import automatic
import gate
from i18n import tr

POLICIES = r"Software\Policies"
MIRROR = r"Software\Yaytsegate\PolicyMirror"
OPS = gate.ENV / "policy-ops.json"
RESULT = gate.ENV / "policy-result.txt"
KINDS = {reg.REG_DWORD: "DWord", reg.REG_SZ: "String", reg.REG_MULTI_SZ: "MultiString"}


def managed():
    import privacy_guard
    return sorted(set(privacy_guard.CHROMIUM.values()) | {privacy_guard.FIREFOX})


def _values(path):
    found = {}
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, path) as key:
            index = 0
            while True:
                try:
                    name, value, kind = reg.EnumValue(key, index)
                except OSError:
                    break
                found[name] = (kind, value)
                index += 1
    except OSError:
        pass
    return found


def _drop_mirror():
    def drop(path):
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, path) as key:
                names = []
                while True:
                    try:
                        names.append(reg.EnumKey(key, len(names)))
                    except OSError:
                        break
            for name in names:
                drop(path + "\\" + name)
            reg.DeleteKey(reg.HKEY_CURRENT_USER, path)
        except OSError:
            pass
    drop(MIRROR)


def prepare():
    """A fresh mirror holding a copy of the real policy values."""
    _drop_mirror()
    for path in managed():
        values = _values(POLICIES + "\\" + path)
        if not values:
            continue
        with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, MIRROR + "\\" + path, 0, reg.KEY_SET_VALUE) as key:
            for name, (kind, value) in values.items():
                reg.SetValueEx(key, name, 0, kind, value)


def difference():
    ops = []
    for path in managed():
        real, wanted = _values(POLICIES + "\\" + path), _values(MIRROR + "\\" + path)
        for name, (kind, value) in wanted.items():
            if real.get(name) != (kind, value) and kind in KINDS:
                ops.append({"p": path, "n": name, "t": KINDS[kind], "v": value})
        for name in real:
            if name not in wanted:
                ops.append({"p": path, "n": name, "t": "", "v": None})
    return ops


def apply(ops, allow_prompt=True):
    """Hand the changes to the helper and wait for its answer."""
    import diagnostics
    import firewall
    import integration
    if not ops:
        return 0
    automatic.write_json(OPS, ops)
    RESULT.unlink(missing_ok=True)
    state = firewall.helper_state()
    diagnostics.log("policies", f"{len(ops)} changes, helper {state}")
    if state == "ok":
        integration.ps(f"Start-ScheduledTask -TaskPath '\\' -TaskName {integration.literal(firewall.HELPER)}",
                       tr("Настройка браузеров", "Setting up browsers"))
    elif allow_prompt:
        firewall.install_helper()
    else:
        raise OSError(tr("Нужно разрешение администратора.", "Administrator permission is needed."))
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not RESULT.exists():
        time.sleep(.2)
    try:
        result = RESULT.read_text(encoding="utf-8-sig").strip()
    except OSError:
        raise OSError(tr("Помощник не ответил. Попробуй ещё раз.", "The helper did not answer. Try again.")) from None
    diagnostics.log("policies", result[:300])
    if not result.startswith("ok"):
        raise OSError(result.removeprefix("error ").strip())
    done = int(result.split()[1]) if len(result.split()) > 1 and result.split()[1].isdigit() else 0
    if done < len(ops):
        raise OSError(tr(f"Помощник применил {done} из {len(ops)} настроек браузеров. Отправь отчёт из «Диагностики».",
                         f"The helper applied {done} of {len(ops)} browser settings. Send the report from Diagnostics."))
    return len(ops)


def run(change, allow_prompt=True):
    """change(root) edits the mirror; the real keys follow through the helper."""
    prepare()
    try:
        result = change(MIRROR)
        apply(difference(), allow_prompt)
        return result
    finally:
        _drop_mirror()


def script():
    """PowerShell for the helper: apply policy-ops.json to the allowed browser keys only."""
    import integration
    allowed = ",".join(integration.literal(path) for path in managed())
    return (
        f"$ops={integration.literal(OPS)}; $res={integration.literal(RESULT)}; "
        "if(Test-Path -LiteralPath $ops){ try { "
        f"$allowed=@({allowed}); $base='HKCU:\\Software\\Policies\\'; $touched=@{{}}; "
        "$n=0; foreach($o in @((Get-Content -Raw -LiteralPath $ops | ConvertFrom-Json) | ForEach-Object { $_ })){ "
        " if($allowed -notcontains $o.p){ continue }; $k=$base+$o.p; $touched[$k]=1; $n++; "
        " if($null -eq $o.v){ Remove-ItemProperty -LiteralPath $k -Name $o.n -ErrorAction SilentlyContinue } "
        " else { if(-not (Test-Path -LiteralPath $k)){ New-Item -Path $k -Force | Out-Null }; "
        "  $v=$o.v; if($o.t -eq 'MultiString'){ $v=[string[]]@($o.v) } elseif($o.t -eq 'DWord'){ $v=[int]$o.v }; "
        "  New-ItemProperty -LiteralPath $k -Name $o.n -PropertyType $o.t -Value $v -Force | Out-Null } }; "
        "foreach($k in $touched.Keys){ $i=Get-Item -LiteralPath $k -ErrorAction SilentlyContinue; "
        " if($i -and $i.ValueCount -eq 0 -and $i.SubKeyCount -eq 0){ Remove-Item -LiteralPath $k } }; "
        "Remove-Item -LiteralPath $ops; Set-Content -LiteralPath $res -Value ('ok '+$n) -Encoding UTF8 "
        "} catch { Set-Content -LiteralPath $res -Value ('error '+$_.Exception.Message) -Encoding UTF8 } }; "
    )
