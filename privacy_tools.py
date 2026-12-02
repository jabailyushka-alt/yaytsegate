"""Tools for what you share: photos without hidden data and text without personal details.

* Photos: the picture is drawn again into a new file, so EXIF (GPS place, camera, serial number,
  date) and every other hidden block stay behind. Orientation is applied first, so nothing turns sideways.
* Text: a quick local pass replaces e-mails, phone numbers, cards, IP addresses and the like.
  With Ollama (ollama.com) installed, a local language model can also rewrite the text in a neutral
  style, so the writing manner doesn't give away its author. Nothing leaves the computer: Ollama runs
  on 127.0.0.1 and requests to it skip every proxy.
"""
import json
from pathlib import Path
import re
from urllib.request import ProxyHandler, Request, build_opener

OLLAMA = "http://127.0.0.1:11434"
SUGGESTED_MODEL = "qwen2.5:3b"   # about 2 GB, writes Russian and English well on an ordinary laptop
LOCAL = build_opener(ProxyHandler({}))  # never through the system proxy or the VPN

# ------------------------------------------------------------------ text

PATTERNS = (
    ("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.U)),
    ("card", re.compile(r"\b(?:\d[ -]?){15,18}\d\b")),
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}\b")),
    ("ip", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")),
    ("phone", re.compile(r"(?<![\w+])(?:\+?\d{1,3}[ \-.]?)?\(?\d{3}\)?[ \-.]?\d{3}[ \-.]?\d{2}[ \-.]?\d{2}(?!\w)")),
    ("passport", re.compile(r"\b\d{2} ?\d{2} ?\d{6}\b")),
    ("handle", re.compile(r"(?<![\w@])@[A-Za-z0-9_]{4,32}\b")),
    ("link", re.compile(r"https?://\S+")),
)
LABELS = {"email": ("[почта]", "[email]"), "card": ("[карта]", "[card]"), "iban": ("[счёт]", "[account]"),
          "ip": ("[IP]", "[IP]"), "phone": ("[телефон]", "[phone]"), "passport": ("[документ]", "[document]"),
          "handle": ("[ник]", "[handle]"), "link": ("[ссылка]", "[link]")}


def luhn(digits):
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


def scrub(text, russian=True, keep=()):
    """(clean text, {kind: count}). `keep` lists kinds to leave as they are."""
    found = {}
    for kind, pattern in PATTERNS:
        if kind in keep:
            continue

        def replace(match, kind=kind):
            value = match.group(0)
            if kind == "card" and not luhn(re.sub(r"\D", "", value)):
                return value
            found[kind] = found.get(kind, 0) + 1
            return LABELS[kind][0 if russian else 1]
        text = pattern.sub(replace, text)
    return text, found


# ------------------------------------------------------------------ local language model

def _call(path, body=None, timeout=4.0):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = Request(OLLAMA + path, data=data, headers={"Content-Type": "application/json"},
                      method="POST" if data is not None else "GET")
    return LOCAL.open(request, timeout=timeout)


def models():
    """Installed Ollama models, or None when Ollama isn't running."""
    try:
        with _call("/api/tags", timeout=1.5) as response:
            data = json.loads(response.read(1 << 20))
    except (OSError, ValueError):
        return None
    return sorted(item.get("name", "") for item in data.get("models", []) if item.get("name"))


def models_ready():
    """True when Ollama answers and has at least one model (never raises)."""
    try:
        return bool(models())
    except Exception:
        return False


def pull(model, progress=None):
    """Download a model into Ollama; progress(fraction or None, status) is called as it goes."""
    with _call("/api/pull", {"model": model, "stream": True}, timeout=60) as response:
        for line in response:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if item.get("error"):
                raise OSError(item["error"])
            if progress:
                total, done = item.get("total"), item.get("completed")
                progress(done / total if total and done is not None else None, item.get("status", ""))


PROMPT_RU = ("Перепиши текст ниже нейтральным простым стилем, чтобы по манере письма нельзя было узнать автора: "
             "другие слова и порядок фраз, без характерных словечек, смайликов и опечаток. Убери или обобщи всё, "
             "что указывает на человека: имена, адреса, места, даты, работу, родственников, номера. Смысл сохрани. "
             "Ответь только новым текстом, на том же языке.\n\nТекст:\n")
PROMPT_EN = ("Rewrite the text below in a plain neutral style so the author can't be recognised by their writing: "
             "different words and sentence order, no pet phrases, emoji or typos. Remove or generalise anything "
             "that points to a person: names, addresses, places, dates, job, relatives, numbers. Keep the meaning. "
             "Reply with the new text only, in the same language.\n\nText:\n")


def rewrite(text, model, russian=True, timeout=300):
    body = {"model": model, "prompt": (PROMPT_RU if russian else PROMPT_EN) + text, "stream": False,
            "options": {"temperature": 0.7}}
    with _call("/api/generate", body, timeout=timeout) as response:
        data = json.loads(response.read(8 << 20))
    if data.get("error"):
        raise OSError(data["error"])
    return (data.get("response") or "").strip()


# ------------------------------------------------------------------ photos

PHOTO_TYPES = ("*.jpg", "*.jpeg", "*.png", "*.webp", "*.bmp", "*.tif", "*.tiff", "*.heic")


def clean_photo(source):
    """Save a copy without metadata next to the original. Returns the new path."""
    from PySide6.QtGui import QColorSpace, QImage, QImageReader, QImageWriter, QPainter
    source = Path(source)
    reader = QImageReader(str(source))
    reader.setAutoTransform(True)       # apply the EXIF rotation before EXIF is dropped
    image = reader.read()
    if image.isNull():
        raise OSError(reader.errorString() or str(source))
    suffix = source.suffix.lower()
    if suffix not in (".png", ".webp", ".jpg", ".jpeg"):
        suffix = ".png" if image.hasAlphaChannel() else ".jpg"
    target = source.with_name(f"{source.stem} (clean){suffix}")
    number = 2
    while target.exists():
        target = source.with_name(f"{source.stem} (clean {number}){suffix}")
        number += 1
    if image.colorSpace().isValid():
        image = image.convertedToColorSpace(QColorSpace(QColorSpace.NamedColorSpace.SRgb))
    clean = QImage(image.size(), QImage.Format.Format_ARGB32 if image.hasAlphaChannel() else QImage.Format.Format_RGB32)
    clean.fill(0)
    painter = QPainter(clean)            # only the pixels move over: no EXIF, XMP, text keys or ICC names
    painter.drawImage(0, 0, image)
    painter.end()
    writer = QImageWriter(str(target))
    if suffix in (".jpg", ".jpeg", ".webp"):
        writer.setQuality(95)
    if not writer.write(clean):
        raise OSError(writer.errorString())
    return target
