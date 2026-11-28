"""Self-contained per-user Windows installer."""
import base64
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import shutil
import sys
import tempfile
from zipfile import ZipFile

import product


def install(zip_path, install_root):
    install_root.mkdir(parents=True, exist_ok=True)
    with zip_path.open("rb") as source:
        version = hashlib.file_digest(source, "sha256").hexdigest()[:16]
    target = install_root / ("app-" + version)
    if (target / "ClaudeGate.exe").is_file() and (target / "_internal").is_dir():
        return target
    with tempfile.TemporaryDirectory(prefix="install-", dir=install_root) as folder:
        root = Path(folder).resolve()
        payload = root / "payload"
        payload.mkdir()
        prior = sorted((path for path in install_root.glob("app-*") if path.is_dir() and path != target),
                       key=lambda path: path.stat().st_mtime_ns, reverse=True)
        with ZipFile(zip_path) as archive:
            entries = archive.infolist()
            for item in entries:
                path = PurePosixPath(item.filename)
                if path.is_absolute() or not path.parts or ".." in path.parts or ":" in item.filename or "\\" in item.filename:
                    raise ValueError("Install archive contains an invalid path.")
            for item in entries:
                if item.is_dir():
                    continue
                relative = PurePosixPath(item.filename)
                destination = payload.joinpath(*relative.parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                candidate = prior[0].joinpath(*relative.parts) if prior else None
                reuse = False
                if candidate and candidate.is_file() and candidate.stat().st_size == item.file_size:
                    with candidate.open("rb") as old, archive.open(item) as expected:
                        reuse = hashlib.file_digest(old, "sha256").digest() == hashlib.file_digest(expected, "sha256").digest()
                if reuse:
                    shutil.copyfile(candidate, destination)
                else:
                    with archive.open(item) as source, destination.open("wb") as output:
                        shutil.copyfileobj(source, output)
        if not (payload / "ClaudeGate.exe").is_file() or not (payload / "_internal").is_dir():
            raise ValueError("Install archive is incomplete.")
        payload.rename(target)
    return target


def shortcut_code(executable, close_existing):
    value = "'" + str(executable).replace("'", "''") + "'"
    close = (
            "foreach($old in (Get-Process -Name ClaudeGate -ErrorAction SilentlyContinue)){ "
            "if($old.Path -and $old.Path.StartsWith($base+[IO.Path]::DirectorySeparatorChar) "
            f"-and $old.MainWindowTitle -in @('{product.LEGACY_NAME}','{product.NAME}')){{ "
            f"if(!$old.CloseMainWindow() -or !$old.WaitForExit(4500)){{throw 'Сначала закрой окно {product.NAME}.'}} }} }}; "
    ) if close_existing else ""
    return ("$ErrorActionPreference='Stop'; "
            "$programs=[Environment]::GetFolderPath('Programs'); "
            f"$folder=Join-Path $programs '{product.NAME}'; "
            "[void](New-Item -ItemType Directory -Path $folder -Force); "
            f"$exe={value}; $shell=New-Object -ComObject WScript.Shell; "
            "$base=(Split-Path -Parent (Split-Path -Parent $exe)); "
            + close +
            "function Write-Link($path,$argsValue){ $link=$shell.CreateShortcut($path); "
            "$link.TargetPath=$exe; $link.Arguments=$argsValue; $link.WorkingDirectory=(Split-Path -Parent $exe); "
            "$link.IconLocation=$exe+',0'; $link.Save() }; "
            f"Write-Link (Join-Path $folder '{product.NAME}.lnk') ''; "
            f"$legacy=Join-Path $programs '{product.LEGACY_NAME}'; "
            f"foreach($item in @(@('{product.LEGACY_NAME}',''),@('Claude Web','--open-web'))){{ "
            "$path=Join-Path $legacy ($item[0]+'.lnk'); "
            "if(Test-Path -LiteralPath $path){ $oldLink=$shell.CreateShortcut($path); "
            "if($oldLink.TargetPath.StartsWith($base+[IO.Path]::DirectorySeparatorChar)){Write-Link $path $item[1]} } }")


def shortcuts(executable, *, close_existing=True):
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    args = base64.b64encode(shortcut_code(executable, close_existing).encode("utf-16-le")).decode("ascii")
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", args],
                            capture_output=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise OSError(f"Не удалось создать ярлыки меню «Пуск». Код Windows {result.returncode}.")


def show_error(error):
    import tkinter as tk
    from tkinter import ttk

    window = tk.Tk()
    window.title("Установка " + product.NAME)
    window.resizable(False, False)
    panel = ttk.Frame(window, padding=21)
    panel.grid()
    ttk.Label(panel, text="Установка не завершилась", font=("Segoe UI", 13, "bold")).grid(sticky="w")
    ttk.Label(panel, text=str(error), wraplength=420, justify="left").grid(sticky="w", pady=(9, 17))
    close = ttk.Button(panel, text="Закрыть", command=window.destroy)
    close.grid(sticky="e")
    close.focus_set()
    window.bind("<Escape>", lambda _event: window.destroy())
    window.mainloop()


def main():
    payload = Path(__file__).with_name("payload.zip")
    test = len(sys.argv) == 3 and sys.argv[1] == "--verify"
    silent = len(sys.argv) == 3 and sys.argv[1] == "--silent-update"
    if len(sys.argv) != 1 and not (test or silent):
        return 1
    root = Path(sys.argv[2]) if test else Path(os.environ["LOCALAPPDATA"]) / "Programs" / product.LEGACY_NAME
    try:
        if silent:
            if not getattr(sys, "frozen", False) or not re.fullmatch(r"[a-f0-9]{64}", sys.argv[2]):
                return 1
            with open(sys.executable, "rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != sys.argv[2]:
                    return 1
        folder = install(payload, root)
        exe = folder / "ClaudeGate.exe"
        if test:
            image = root / "setup-preview.png"
            result = subprocess.run([str(exe), "--verify", str(image)], cwd=folder, timeout=35)
            return 0 if result.returncode == 0 and image.is_file() else 1
        if silent:
            result = subprocess.run([str(exe), "--apply-update"], cwd=folder, timeout=240)
            if result.returncode == 0:
                shortcuts(exe, close_existing=False)
            return result.returncode
        shortcuts(exe)
        subprocess.Popen([str(exe), "--first-run"], cwd=folder)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        if not test and not silent:
            show_error(error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
