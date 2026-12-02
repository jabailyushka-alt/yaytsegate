"""Visual styles and small line icons for the Windows interface."""
from functools import lru_cache
from math import sin, tau
import os
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QDialog, QLabel, QMenu, QPushButton, QWidget

TEXT = "#eceae6"
MUTED = "#aaa79f"
ACCENT = "#c4d9be"
WARM = "#e4bd7a"
STYLE = """
QWidget { background: #191918; color: #eceae6; font-size: 14px; }
QLabel { background: transparent; }
QLabel#title { font-size: 26px; font-weight: 700; }
QLabel#section { font-size: 17px; font-weight: 650; }
QLabel#serverName { font-size: 14px; font-weight: 600; }
QLabel#muted, QLabel#detail { color: #aaa79f; }
QLabel#active { color: #c4d9be; font-size: 13px; font-weight: 600; }
QLabel#status { color: #c4d9be; background: #29332a; padding: 5px 9px; border-radius: 6px; }
QFrame#rows, QFrame#privacyCard { background: #212120; border: 1px solid #333330; border-radius: 12px; }
QFrame#row { background: #212120; border: none; border-bottom: 1px solid #323230; }
QFrame#row:hover { background: #282826; }
QWidget#list, QScrollArea { background: #212120; border: none; }
QWidget#progressPanel, QCheckBox { background: transparent; }
QPushButton, QLineEdit, QComboBox {
    background: #272725; border: 1px solid #3b3a36; border-radius: 7px;
    min-height: 20px; padding: 6px 10px;
}
QPushButton { font-weight: 600; }
QPushButton:hover, QComboBox:hover { background: #32312d; border-color: #494740; }
QPushButton:pressed { background: #373631; }
QPushButton:disabled { color: #89857d; background: #222220; border-color: #2d2c28; }
QPushButton:focus, QLineEdit:focus, QComboBox:focus { border-color: #a4b69d; }
QPushButton#quiet, QPushButton#icon, QPushButton#priority {
    background: transparent; border-color: transparent; padding: 4px 6px;
}
QPushButton#quiet:hover { background: #32312d; }
QPushButton#quiet:focus, QPushButton#icon:focus, QPushButton#priority:focus { border-color: #a4b69d; }
QPushButton#primary { background: #d3dfcd; border-color: #d3dfcd; color: #202b1e; }
QPushButton#primary:hover { background: #e4eedf; border-color: #e4eedf; }
QPushButton#privacy { color: #f1d1c7; background: #3a2d28; border-color: #5a4138; }
QPushButton#privacy:hover { background: #4d3932; }
QLineEdit { selection-background-color: #455846; }
QComboBox QAbstractItemView { background: #282826; selection-background-color: #3a4839; }
QListWidget { background: #212120; border: 1px solid #383731; border-radius: 8px; outline: none; }
QListWidget::item { padding: 12px 8px; }
QListWidget::item:selected { background: #333e32; color: #f4f3ee; }
QCheckBox { spacing: 8px; padding: 4px 3px; border: 1px solid transparent; border-radius: 5px; }
QCheckBox::indicator { width: 17px; height: 17px; border: 1px solid #77756e; border-radius: 4px; background: #252522; }
QCheckBox::indicator:checked { background: #c4d9be; border-color: #c4d9be; image: url("CHECK_PATH"); }
QCheckBox::indicator:disabled { background: #242422; border-color: #44433e; }
QCheckBox:disabled { color: #89857d; }
QCheckBox:focus { border-color: #a4b69d; }
QScrollBar:vertical { width: 8px; background: #212120; margin: 3px; }
QScrollBar::handle:vertical { background: #57554e; min-height: 28px; border-radius: 3px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QProgressBar { background: #353530; border: none; border-radius: 3px; min-height: 7px; max-height: 7px; }
QProgressBar::chunk { background: #c4d9be; border-radius: 3px; }
QMenu { background: #262624; border: 1px solid #44423d; padding: 5px; border-radius: 7px; }
QMenu::item { padding: 7px 25px 7px 26px; border-radius: 4px; }
QMenu::item:selected { background: #383832; }
QToolTip { background: #302f2b; color: #f1eee8; border: 1px solid #45433b; padding: 5px; }
"""


@lru_cache(maxsize=1)
def animations_enabled():
    return os.environ.get("QT_QPA_PLATFORM") != "offscreen"


def reveal(window):
    if not animations_enabled():
        return
    transition = getattr(window, "_reveal", None)
    if transition is None:
        transition = window._reveal = QPropertyAnimation(window, b"windowOpacity", window)
        transition.setDuration(160)
        transition.setEasingCurve(QEasingCurve.Type.OutCubic)
        transition.setStartValue(.25)
        transition.setEndValue(1.0)
    transition.stop()
    transition.start()


class Dialog(QDialog):
    def showEvent(self, event):
        super().showEvent(event)
        reveal(self)


class Menu(QMenu):
    def showEvent(self, event):
        super().showEvent(event)
        reveal(self)


class Mascots(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(106, 58)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        sheet = QPixmap(str(Path(__file__).with_name("assets") / "mascots.png"))
        self.sprites = (sheet.copy(258, 5, 512, 717), sheet.copy(1361, 6, 565, 715))
        self.motion = QVariantAnimation(self)
        self.motion.setStartValue(0.0)
        self.motion.setEndValue(1.0)
        self.motion.setDuration(2400)
        self.motion.setLoopCount(-1)
        self.motion.valueChanged.connect(lambda _: self.update())

    def showEvent(self, event):
        super().showEvent(event)
        if animations_enabled():
            self.motion.start()

    def hideEvent(self, event):
        self.motion.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        phase = self.motion.currentValue() or 0.0
        for index, sprite in enumerate(self.sprites):
            if sprite.isNull():
                continue
            hop = sin(tau * (phase + index / 2))
            width = 46 * sprite.width() / sprite.height()
            painter.save()
            painter.translate(30 + 43 * index, 51 - 5 * max(hop, 0))
            painter.rotate(9 * hop)
            painter.drawPixmap(QRectF(-width / 2, -46, width, 46), sprite, QRectF(sprite.rect()))
            painter.restore()
        painter.end()


class IconButton(QPushButton):
    def __init__(self, *arguments, **properties):
        super().__init__(*arguments, **properties)
        self.hover = QVariantAnimation(self)
        self.hover.setStartValue(0.0)
        self.hover.setEndValue(1.0)
        self.hover.setDuration(145)
        self.hover.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.hover.valueChanged.connect(lambda _value: self.update())

    def enterEvent(self, event):
        super().enterEvent(event)
        if animations_enabled():
            self.hover.setDirection(QVariantAnimation.Direction.Forward)
            self.hover.start()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if animations_enabled():
            self.hover.setDirection(QVariantAnimation.Direction.Backward)
            self.hover.start()

    def paintEvent(self, event):
        if self.isEnabled():
            strength = self.hover.currentValue() if animations_enabled() else int(self.underMouse())
            if strength:
                painter = QPainter(self)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 249, 236, round(24 * strength)))
                painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 6, 6)
                painter.end()
        super().paintEvent(event)


class OnlineIndicator(QLabel):
    def __init__(self):
        super().__init__(objectName="active")
        self.connected = False
        self.pulse = None
        self.setMinimumHeight(20)

    def set_online(self, connected):
        if self.connected == connected:
            return
        self.connected = connected
        if self.pulse:
            self.pulse.stop()
        if connected and animations_enabled():
            if self.pulse is None:
                self.pulse = QVariantAnimation(self)
                self.pulse.setStartValue(0.0)
                self.pulse.setEndValue(1.0)
                self.pulse.setDuration(2300)
                self.pulse.setLoopCount(-1)
                self.pulse.valueChanged.connect(lambda _value: self.update())
            self.pulse.start()
        self.update()

    def paintEvent(self, event):
        if not self.connected:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        center = QPointF(self.width() - 8, self.height() / 2)
        if self.pulse:
            progress = self.pulse.currentValue() or 0
            halo = 4.2 + 4 * progress
            painter.setBrush(QColor(137, 198, 146, round(80 * (1 - progress))))
            painter.drawEllipse(center, halo, halo)
        painter.setBrush(QColor("#8ac697"))
        painter.drawEllipse(center, 4, 4)
        painter.end()


@lru_cache(maxsize=64)
def icon(name, color=TEXT, filled=False):
    pixmap = QPixmap(96, 96)
    pixmap.fill(Qt.GlobalColor.transparent)
    pen = QPen(QColor(color), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(4, 4)
    p.setPen(pen)

    def line(*points):
        p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))

    def box(x, y, width, height, radius=2):
        p.drawRoundedRect(QRectF(x, y, width, height), radius, radius)

    def circle(x, y, radius):
        p.drawEllipse(QPointF(x, y), radius, radius)

    if name == "brand":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#c4d9be"))
        box(0.5, 0.5, 23, 23, 6)
        pen.setColor(QColor("#243122"))
        pen.setWidthF(1.8)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        line((6, 15), (10, 15), (14, 9), (18, 9))
        p.setBrush(QColor("#c4d9be"))
        circle(6, 15, 2)
        circle(18, 9, 2)
    elif name == "globe":
        circle(12, 12, 9)
        p.drawEllipse(QRectF(8.5, 3, 7, 18))
        line((3, 12), (21, 12))
    elif name == "rules":
        for y, x in ((6, 8), (12, 15), (18, 10)):
            line((3, y), (x - 2, y))
            line((x + 2, y), (21, y))
            circle(x, y, 2)
    elif name == "search":
        circle(10.5, 10.5, 5.5)
        line((14.5, 14.5), (20, 20))
    elif name == "shield":
        line((12, 3), (20, 6), (20, 13), (17, 17), (12, 21), (7, 17), (4, 13), (4, 6), (12, 3))
        line((8.5, 12), (11, 14.5), (15.5, 9.5))
    elif name == "more":
        p.setBrush(QColor(color))
        for x in (5, 12, 19):
            circle(x, 12, .9)
    elif name == "activity":
        line((2, 12), (7, 12), (10, 5), (14, 19), (17, 12), (22, 12))
    elif name == "power":
        p.drawArc(QRectF(4, 4, 16, 16), 120 * 16, 300 * 16)
        line((12, 3), (12, 11))
    elif name == "star":
        points = [(12, 2.8), (14.8, 8.5), (21.2, 9.4), (16.6, 13.9), (17.6, 20.2),
                  (12, 17.2), (6.4, 20.2), (7.4, 13.9), (2.8, 9.4), (9.2, 8.5)]
        if filled:
            p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in points]))
    elif name == "app":
        box(3, 4, 18, 14, 2)
        line((8, 21), (16, 21))
    elif name == "plus":
        line((5, 12), (19, 12))
        line((12, 5), (12, 19))
    elif name == "edit":
        line((4, 16), (16, 4), (20, 8), (8, 20), (4, 20), (4, 16))
        line((13, 7), (17, 11))
    elif name == "trash":
        line((4, 7), (20, 7))
        line((7, 7), (8, 20), (16, 20), (17, 7))
        line((9, 7), (9, 4), (15, 4), (15, 7))
    elif name == "open":
        line((13, 4), (20, 4), (20, 11))
        line((20, 4), (11, 13))
        line((9, 5), (4, 5), (4, 20), (19, 20), (19, 15))
    elif name == "cookie":
        circle(12, 12, 8.5)
        for x, y in ((9, 8), (15, 10), (8, 14), (13, 16)):
            circle(x, y, .55)
    p.end()
    return QIcon(pixmap)


def icon_button(symbol, tooltip, text="", *, style="icon", color=TEXT):
    widget = IconButton if style in {"icon", "priority"} else QPushButton
    button = widget(icon(symbol, color), text, objectName=style)
    button.setIconSize(QSize(18, 18))
    button.setMinimumHeight(34)
    if not text:
        button.setFixedWidth(35)
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button
