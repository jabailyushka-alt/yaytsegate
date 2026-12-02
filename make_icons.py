"""Render assets/logo.svg to the PNG and multi-size ICO used by the app and installer."""
from pathlib import Path
import sys

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

ROOT = Path(__file__).resolve().parent
SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)


def render(renderer, size):
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(painter)
    painter.end()
    return image


def png_bytes(image):
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(data)


def ico(images):
    header = bytearray(b"\0\0\1\0" + len(images).to_bytes(2, "little"))
    offset = 6 + 16 * len(images)
    blobs = []
    for size, image in images:
        blob = png_bytes(image)
        side = 0 if size >= 256 else size
        header += bytes([side, side, 0, 0]) + (1).to_bytes(2, "little") + (32).to_bytes(2, "little")
        header += len(blob).to_bytes(4, "little") + offset.to_bytes(4, "little")
        offset += len(blob)
        blobs.append(blob)
    return bytes(header) + b"".join(blobs)


def main():
    QGuiApplication(sys.argv[:1])
    renderer = QSvgRenderer(str(ROOT / "assets" / "logo.svg"))
    render(renderer, 512).save(str(ROOT / "assets" / "logo.png"))
    (ROOT / "gate.ico").write_bytes(ico([(size, render(renderer, size)) for size in SIZES]))
    print("icons written")


if __name__ == "__main__":
    main()
