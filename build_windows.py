"""Build a standalone Windows installer from this checkout."""
from pathlib import Path
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

import product

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / ".build" / (product.APP_ID + "-v" + product.VERSION)
DIST = ROOT / "Windows" / product.APP_ID


def freeze(name, script, dist, *arguments):
    work = BUILD / name
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--log-level", "WARN", "--noconfirm", "--windowed",
         "--name", name, "--icon", str(ROOT / "gate.ico"), "--distpath", str(dist),
         "--workpath", str(work), "--specpath", str(work), *arguments, str(ROOT / script)],
        cwd=ROOT, check=True,
    )


def version_file(description):
    """Version details Windows shows in Task Manager (the "Description" column) and in file properties."""
    numbers = tuple(int(part) for part in product.VERSION.split(".")) + (0,) * (4 - len(product.VERSION.split(".")))
    text = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
                    subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('041904B0', [
      StringStruct('CompanyName', 'Yaytsa Cloud'),
      StringStruct('FileDescription', {description!r}),
      StringStruct('FileVersion', {product.VERSION!r}),
      StringStruct('ProductName', {product.NAME!r}),
      StringStruct('ProductVersion', {product.VERSION!r})])]),
    VarFileInfo([VarStruct('Translation', [0x0419, 1200])])])
"""
    target = BUILD / ("version-" + str(abs(hash(description))) + ".txt")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return str(target)


def build_core(destination):
    """yaytsegate-core.exe (Rust, see docs/REWRITE.md), put next to Yaytsegate.exe."""
    import os
    import shutil
    dev = Path("D:/dev")
    env = dict(os.environ, RUSTUP_HOME=str(dev / "rustup"), CARGO_HOME=str(dev / "cargo"),
               CARGO_TARGET_DIR=str(dev / "target"), YG_VERSION=product.VERSION)
    env["PATH"] = os.pathsep.join([str(dev / "cargo" / "bin"), str(dev / "llvm-mingw" / "bin"), env.get("PATH", "")])
    subprocess.run([str(dev / "cargo" / "bin" / "cargo.exe"), "build", "--release", "--bin", "yaytsegate-core"], cwd=ROOT / "core", env=env, check=True)
    shutil.copy2(Path(env["CARGO_TARGET_DIR"]) / "release" / "yaytsegate-core.exe", destination / "yaytsegate-core.exe")


def main():
    if sys.platform != "win32":
        raise SystemExit("The Windows installer must be built on Windows.")
    package = BUILD / "app"
    freeze(product.APP_ID, "settings_app.py", package,
           "--add-data", str(ROOT / "checked.png") + ":.",
           "--add-data", str(ROOT / "assets") + ":assets",
           "--version-file", version_file(product.NAME))
    payload = BUILD / "payload.zip"
    files = package / product.APP_ID
    build_core(files)
    with ZipFile(payload, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        for file in sorted(files.rglob("*")):
            if file.is_file():
                archive.write(file, file.relative_to(files).as_posix())
    freeze(Path(product.INSTALLER).stem, "setup_launcher.py", DIST,
           "--onefile", "--version-file", version_file(product.NAME + " — установка"), "--add-data", str(payload) + ":.", "--add-data", str(ROOT / "assets" / "logo.png") + ":assets")
    print(DIST / product.INSTALLER)


if __name__ == "__main__":
    main()
