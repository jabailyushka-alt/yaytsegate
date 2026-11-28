"""Language preference shared by settings, the tray and the installer."""
from functools import lru_cache
import os
from pathlib import Path

PREFERENCE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ClaudeNodeGate" / "language.txt"


@lru_cache(maxsize=2)
def read_language(path, modified):
    return "en" if path.read_text(encoding="utf-8").strip() == "en" else "ru"


def language():
    try:
        return read_language(PREFERENCE, PREFERENCE.stat().st_mtime_ns)
    except OSError:
        return "ru"


def set_language(value):
    if value not in {"ru", "en"}:
        raise ValueError("Unsupported language.")
    PREFERENCE.parent.mkdir(parents=True, exist_ok=True)
    temporary = PREFERENCE.with_suffix(".tmp")
    temporary.write_text(value, encoding="utf-8")
    temporary.replace(PREFERENCE)
    read_language.cache_clear()


def tr(russian, english):
    return english if language() == "en" else russian
