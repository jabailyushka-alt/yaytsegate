"""Build a standalone Windows installer from this checkout."""
from pathlib import Path
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

import product

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / ".build" / ("release-v" + product.VERSION)


def freeze(name, script, dist, *arguments):
    work = BUILD / name
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--log-level", "WARN", "--noconfirm", "--windowed",
         "--name", name, "--icon", str(ROOT / "gate.ico"), "--distpath", str(dist),
         "--workpath", str(work), "--specpath", str(work), *arguments, str(ROOT / script)],
        cwd=ROOT, check=True,
    )


def main():
    if sys.platform != "win32":
        raise SystemExit("The Windows installer must be built on Windows.")
    package = BUILD / "app"
    freeze("ClaudeGate", "settings_app.py", package,
           "--add-data", str(ROOT / "checked.png") + ":.",
           "--add-data", str(ROOT / "assets") + ":assets")
    payload = BUILD / "payload.zip"
    files = package / "ClaudeGate"
    with ZipFile(payload, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        for file in sorted(files.rglob("*")):
            if file.is_file():
                archive.write(file, file.relative_to(files).as_posix())
    freeze(Path(product.INSTALLER).stem, "setup_launcher.py", ROOT / "Windows",
           "--onefile", "--add-data", str(payload) + ":.")
    print(ROOT / "Windows" / product.INSTALLER)


if __name__ == "__main__":
    main()
