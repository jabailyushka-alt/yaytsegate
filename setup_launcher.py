"""Self-contained per-user Windows installer."""
from i18n import tr
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import shutil
import sys
from contextlib import contextmanager
from uuid import uuid4
from zipfile import ZipFile

import product
import windows_shortcuts


def active_executable(local_data):
    state = local_data / product.APP_ID / product.STATE_FILE
    try:
        record = json.loads(state.read_text(encoding="utf-8"))
        executable = Path(record["exe"])
        if (record.get("ready") and executable.is_absolute() and len(executable.drive) == 2
                and executable.name.casefold() == product.EXECUTABLE.casefold()
                and re.fullmatch(r"app-[a-f0-9]{16}", executable.parent.name)):
            return executable
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def installation_folder(value):
    path = Path(value.strip()).expanduser()
    if path.is_absolute():
        path = path.resolve()
        if len(path.drive) == 2 and path != Path(path.anchor):
            return path
    raise ValueError(tr("Укажи подпапку на локальном диске, например D:\\Program Files\\Яйцегейт.",
                        "Choose a folder on a local drive, for example D:\\Program Files\\Яйцегейт."))


INK = {"bg": "#191919", "field": "#252525", "border": "#373737", "text": "#e6e6e6", "text2": "#9b9b9b",
       "blue": "#2383e2", "blue_hover": "#3a91e6", "hover": "#2c2c2c", "red": "#eb5757"}


def dark_titlebar(window):
    """Dark Windows caption that blends into the page, like the app."""
    try:
        import ctypes
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        on = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), 4)
        color = ctypes.c_int(0x00191919)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(color), 4)
    except (OSError, AttributeError):
        pass


def font(size, weight="normal", display=False):
    import tkinter.font as tkfont
    families = set(tkfont.families())
    for name in (("Segoe UI Variable Display", "Segoe UI Variable Text") if display else ("Segoe UI Variable Text",)) + ("Segoe UI",):
        if name in families:
            return (name, size, weight)
    return ("TkDefaultFont", size, weight)


class Button:
    """A rounded Notion button drawn on a canvas."""

    def __init__(self, parent, text, command, primary=False, width=128):
        import tkinter as tk
        self.command, self.primary, self.enabled = command, primary, True
        self.canvas = tk.Canvas(parent, width=width, height=36, bg=INK["bg"], highlightthickness=0, bd=0,
                                cursor="hand2")
        self.width, self.text = width, text
        self.draw(False)
        self.canvas.bind("<Enter>", lambda _e: self.draw(True))
        self.canvas.bind("<Leave>", lambda _e: self.draw(False))
        self.canvas.bind("<Button-1>", lambda _e: self.enabled and self.command())

    def draw(self, hover):
        c, w, h, r = self.canvas, self.width, 36, 8
        c.delete("all")
        if self.primary:
            fill = INK["blue_hover"] if hover and self.enabled else INK["blue"]
            outline = fill
            color = "#ffffff"
        else:
            fill = INK["hover"] if hover and self.enabled else INK["bg"]
            outline = INK["border"]
            color = INK["text"]
        if not self.enabled:
            color = INK["text2"] if not self.primary else "#bcd7f3"
        points = [r, 0, w - r, 0, w, 0, w, r, w, h - r, w, h, w - r, h, r, h, 0, h, 0, h - r, 0, r, 0, 0]
        c.create_polygon(points, smooth=True, fill=fill, outline=outline, width=1)
        c.create_text(w / 2, h / 2, text=self.text, fill=color, font=font(10, "bold" if self.primary else "normal"))

    def set(self, text=None, enabled=None):
        if text is not None:
            self.text = text
        if enabled is not None:
            self.enabled = enabled
            self.canvas.configure(cursor="hand2" if enabled else "arrow")
        self.draw(False)


def logo_image(window, size=56):
    import tkinter as tk
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    path = base / "assets" / "logo.png"
    try:
        image = tk.PhotoImage(master=window, file=str(path))
        step = max(1, round(image.width() / size))
        return image.subsample(step, step) if step > 1 else image
    except (tk.TclError, OSError):
        return None


def shell(title_text):
    import tkinter as tk
    window = tk.Tk()
    window.title(tr("Установка ", "Installing ") + product.NAME)
    window.configure(bg=INK["bg"])
    window.resizable(False, False)
    dark_titlebar(window)
    panel = tk.Frame(window, bg=INK["bg"], padx=36, pady=30)
    panel.pack(fill="both", expand=True)
    head = tk.Frame(panel, bg=INK["bg"])
    head.pack(fill="x")
    picture = logo_image(window)
    if picture is not None:
        window.logo = picture
        tk.Label(head, image=picture, bg=INK["bg"]).pack(side="left", padx=(0, 16))
        try:
            window.iconphoto(True, picture)
        except tk.TclError:
            pass
    names = tk.Frame(head, bg=INK["bg"])
    names.pack(side="left", fill="y")
    tk.Label(names, text=product.NAME, bg=INK["bg"], fg=INK["text"], font=font(20, "bold", True)).pack(anchor="w")
    tk.Label(names, text=title_text, bg=INK["bg"], fg=INK["text2"], font=font(10)).pack(anchor="w")
    return window, panel


def center(window):
    window.update_idletasks()
    w, h = window.winfo_reqwidth(), window.winfo_reqheight()
    x = (window.winfo_screenwidth() - w) // 2
    y = (window.winfo_screenheight() - h) // 3
    window.geometry(f"+{x}+{y}")


def run_installer(default, work):
    """Ask for the folder, then run work(folder) with a calm progress line. Returns the folder or None."""
    import threading
    import tkinter as tk
    from tkinter import filedialog

    outcome = {"folder": None, "error": None}
    window, panel = shell(tr("Установка " + product.VERSION, "Version " + product.VERSION))
    value = tk.StringVar(value=str(default))
    tk.Label(panel, text=tr("Папка", "Folder"), bg=INK["bg"], fg=INK["text2"], font=font(9, "bold")).pack(
        anchor="w", pady=(28, 6))
    box = tk.Frame(panel, bg=INK["field"], highlightthickness=1, highlightbackground=INK["border"],
                   highlightcolor=INK["blue"])
    box.pack(fill="x")
    field = tk.Entry(box, textvariable=value, bg=INK["field"], fg=INK["text"], insertbackground=INK["text"],
                     relief="flat", font=font(10), width=46, selectbackground=INK["blue"])
    field.pack(side="left", fill="x", expand=True, padx=(12, 6), ipady=8)
    change = tk.Label(box, text=tr("Изменить", "Change"), bg=INK["field"], fg=INK["text2"], font=font(10),
                      cursor="hand2", padx=12)
    change.pack(side="right")
    message = tk.Label(panel, text="", bg=INK["bg"], fg=INK["text2"], font=font(9), wraplength=440, justify="left")
    message.pack(anchor="w", pady=(10, 0))
    bar = tk.Canvas(panel, height=3, bg=INK["bg"], highlightthickness=0, bd=0)
    bar.pack(fill="x", pady=(6, 18))
    buttons = tk.Frame(panel, bg=INK["bg"])
    buttons.pack(fill="x")
    install_button = Button(buttons, tr("Установить", "Install"), lambda: accept(), primary=True)
    install_button.canvas.pack(side="right")
    cancel = Button(buttons, tr("Отмена", "Cancel"), window.destroy, width=96)
    cancel.canvas.pack(side="right", padx=(0, 10))
    busy = {"on": False, "x": 0}

    def browse(_event=None):
        if busy["on"]:
            return
        current = Path(value.get())
        folder = filedialog.askdirectory(parent=window, initialdir=current if current.is_dir() else current.parent)
        if folder:
            value.set(str(Path(folder)))

    def animate():
        if not busy["on"]:
            bar.delete("all")
            return
        width = max(bar.winfo_width(), 1)
        busy["x"] = (busy["x"] + 6) % (width + 120)
        bar.delete("all")
        bar.create_rectangle(0, 0, width, 3, fill=INK["field"], width=0)
        bar.create_rectangle(busy["x"] - 120, 0, busy["x"], 3, fill=INK["blue"], width=0)
        window.after(16, animate)

    def finished():
        busy["on"] = False
        if outcome["error"] is None:
            window.destroy()
            return
        message.configure(text=str(outcome["error"]), fg=INK["red"])
        install_button.set(tr("Установить", "Install"), True)
        cancel.set(enabled=True)
        field.configure(state="normal")

    def accept(_event=None):
        if busy["on"]:
            return
        try:
            folder = installation_folder(value.get())
        except (OSError, ValueError, RuntimeError) as error:
            message.configure(text=str(error), fg=INK["red"])
            return
        busy["on"] = True
        outcome["error"] = None
        message.configure(text=tr("Устанавливаю…", "Installing…"), fg=INK["text2"])
        install_button.set(tr("Подожди…", "Please wait…"), False)
        cancel.set(enabled=False)
        field.configure(state="disabled", disabledbackground=INK["field"], disabledforeground=INK["text2"])
        animate()

        def job():
            try:
                work(folder)
                outcome["folder"] = folder
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                outcome["error"] = error
            window.after(0, finished)
        threading.Thread(target=job, daemon=True).start()

    change.bind("<Button-1>", browse)
    change.bind("<Enter>", lambda _e: change.configure(fg=INK["text"]))
    change.bind("<Leave>", lambda _e: change.configure(fg=INK["text2"]))
    window.bind("<Return>", accept)
    window.bind("<Escape>", lambda _event: None if busy["on"] else window.destroy())
    window.protocol("WM_DELETE_WINDOW", lambda: None if busy["on"] else window.destroy())
    center(window)
    field.focus_set()
    field.icursor("end")
    window.mainloop()
    return outcome["folder"]



@contextmanager
def staging_folder(install_root):
    # Use the installation folder's ACL so the standard-user background task can read the app.
    staging = install_root / (".install-" + uuid4().hex)
    staging.mkdir()
    try:
        yield staging
    finally:
        shutil.rmtree(staging)


def install(zip_path, install_root):
    install_root.mkdir(parents=True, exist_ok=True)
    with zip_path.open("rb") as source:
        version = hashlib.file_digest(source, "sha256").hexdigest()[:16]
    target = install_root / ("app-" + version)
    if (target / product.EXECUTABLE).is_file() and (target / "_internal").is_dir():
        return target
    with staging_folder(install_root) as root:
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
        if not (payload / product.EXECUTABLE).is_file() or not (payload / "_internal").is_dir():
            raise ValueError("Install archive is incomplete.")
        try:
            payload.rename(target)
        except FileExistsError:
            if not (target / product.EXECUTABLE).is_file() or not (target / "_internal").is_dir():
                raise
    return target


def close_previous_window(executable):
    base = str(executable.parent.parent).replace("'", "''")
    code = (
        "$ErrorActionPreference='Stop'; "
        f"$base='{base}'+[IO.Path]::DirectorySeparatorChar; "
        f"foreach($old in (Get-Process -Name {product.APP_ID} -ErrorAction SilentlyContinue)){{ "
        "if($old.Path -and $old.Path.StartsWith($base,[StringComparison]::OrdinalIgnoreCase) "
        f"-and $old.MainWindowTitle -eq '{product.NAME}'){{ "
        "if(!$old.CloseMainWindow() -or !$old.WaitForExit(4500)){exit 2} } }; exit 0"
    )
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    args = base64.b64encode(code.encode("utf-16-le")).decode("ascii")
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", args],
                            capture_output=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode == 2:
        raise OSError(tr(f"Закрой окно «{product.NAME}» и запусти установщик ещё раз.",
                         f"Close {product.NAME} and run the installer again."))
    if result.returncode:
        raise OSError(tr(f"Проверка предыдущей версии завершилась с кодом Windows {result.returncode}.",
                         f"The previous installation check returned Windows code {result.returncode}."))


def shortcuts(executable, programs):
    folder = programs / product.NAME
    folder.mkdir(parents=True, exist_ok=True)
    shortcut = folder / (product.NAME + ".lnk")
    windows_shortcuts.write(shortcut, executable)
    return shortcut


def refresh_shortcuts(executable):
    report = executable.parent.parent / "shortcut-error.txt"
    try:
        shortcuts(executable, windows_shortcuts.programs_folder())
        report.unlink(missing_ok=True)
    except OSError as error:
        try:
            report.write_text(str(error), encoding="utf-8")
        except OSError:
            pass


def show_error(error):
    import tkinter as tk
    window, panel = shell(tr("Установка не завершилась", "Installation failed"))
    tk.Label(panel, text=str(error), bg=INK["bg"], fg=INK["text"], font=font(10), wraplength=440,
             justify="left").pack(anchor="w", pady=(26, 22))
    close = Button(panel, tr("Закрыть", "Close"), window.destroy, primary=True, width=110)
    close.canvas.pack(anchor="e")
    window.bind("<Escape>", lambda _event: window.destroy())
    window.bind("<Return>", lambda _event: window.destroy())
    center(window)
    window.mainloop()


def finish(payload, root, previous):
    folder = install(payload, root)
    exe = folder / product.EXECUTABLE
    close_previous_window(previous or exe)
    changed = previous is not None and previous != exe
    if changed and subprocess.run([str(exe), "--apply-install-location"], cwd=folder, timeout=240,
                                  creationflags=subprocess.CREATE_NO_WINDOW).returncode:
        raise OSError(tr("Не удалось переключить фоновую задачу на новую папку. Прежняя установка сохранена.",
                        "Could not switch the background task to the new folder. The previous installation was kept."))
    refresh_shortcuts(exe)
    subprocess.Popen([str(exe)] if previous else [str(exe), "--first-run"], cwd=folder)


def main():
    payload = Path(__file__).with_name("payload.zip")
    test = len(sys.argv) == 3 and sys.argv[1] == "--verify"
    restart = len(sys.argv) == 3 and sys.argv[1] == "--restart-update"
    if len(sys.argv) != 1 and not (test or restart):
        return 1
    try:
        if restart:
            if not getattr(sys, "frozen", False) or not re.fullmatch(r"[a-f0-9]{64}", sys.argv[2]):
                return 1
            with open(sys.executable, "rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != sys.argv[2]:
                    return 1
        local_data = product.data_dir().parent
        previous = None if test else active_executable(local_data)
        if restart and (previous is None or not previous.is_file()):
            return 1
        root = previous.parent.parent if previous else local_data / "Programs" / product.NAME
        if test:
            root = Path(sys.argv[2])
        elif not restart:
            def setup(folder_root):
                finish(payload, folder_root, previous)
            run_installer(root, setup)
            return 0
        folder = install(payload, root)
        exe = folder / product.EXECUTABLE
        if test:
            close_previous_window(exe)
            shortcut = shortcuts(exe, root / "Пробное меню Пуск" / "Programs")
            if windows_shortcuts.read(shortcut) != (exe, ""):
                return 1
            image = root / "setup-preview.png"
            result = subprocess.run([str(exe), "--verify", str(image)], cwd=folder, timeout=35)
            return 0 if result.returncode == 0 and image.is_file() else 1
        close_previous_window(previous or exe)
        if restart:
            result = subprocess.run([str(exe), "--apply-update"], cwd=folder, timeout=240)
            if result.returncode:
                subprocess.Popen([str(previous)], cwd=previous.parent)
                show_error(tr("Прежняя версия запущена снова.", "The previous version reopened."))
                return result.returncode
            refresh_shortcuts(exe)
            # the background part was restarted by --apply-update; an update never opens a window by itself
            subprocess.Popen([str(exe), "--updated"], cwd=folder)
            return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        if not test:
            show_error(error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
