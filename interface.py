"""Notion-like look shared by every window: themes, frameless windows and a few small widgets.

Colours, radii, type and motion follow Notion: quiet pages, 6px controls, 10px popovers with a soft
shadow, thin rows and a small blue switch. Nothing animates by itself; only hover, clicks and page
changes move. Ctrl + / Ctrl − scale everything.
"""
import ctypes
from ctypes import wintypes
from functools import lru_cache
import os
from pathlib import Path
import re

from PySide6.QtCore import (QEasingCurve, QEvent, QObject, QPoint, QPointF, QPropertyAnimation, QRectF, QSize, Qt,
                            QVariantAnimation, Signal)
from PySide6.QtGui import (QBrush, QColor, QTransform, QCursor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF,
                           )
from PySide6.QtWidgets import (QAbstractButton, QAbstractScrollArea, QApplication, QCheckBox, QDialog,
                               QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLineEdit, QListView, QMenu,
                               QPushButton, QStackedWidget, QVBoxLayout, QWidget)

ASSETS = Path(__file__).with_name("assets")
THEMES = {
    "dark": {
        "bg": "#191919", "side": "#202020", "hover": "rgba(255,255,255,0.055)", "active": "rgba(255,255,255,0.09)",
        "callout": "#252525", "input": "rgba(255,255,255,0.055)", "menu": "#252525", "dialog": "#202020",
        "text": "#d3d3d3", "text2": "#9b9b9b", "text3": "#5a5a5a",
        "border": "rgba(255,255,255,0.094)", "strong": "rgba(255,255,255,0.13)",
        "blue": "#2383e2", "bluehover": "#0077d4", "bluesoft": "rgba(35,131,226,0.25)",
        "green": "#4dab9a", "red": "#ff7369", "yellow": "#ffdc49", "orange": "#ffa344",
        "track": "#3d3d3d", "tag": "#373737", "selection": "#28456c", "scroll": "rgba(255,255,255,0.14)",
        "scrollhover": "rgba(255,255,255,0.24)", "focus": "rgba(35,131,226,0.57)",
    },
    "light": {
        "bg": "#ffffff", "side": "#f7f7f5", "hover": "rgba(55,53,47,0.06)", "active": "rgba(55,53,47,0.1)",
        "callout": "#f1f1ef", "input": "rgba(242,241,238,0.6)", "menu": "#ffffff", "dialog": "#ffffff",
        "text": "#37352f", "text2": "#787774", "text3": "#a5a4a1",
        "border": "rgba(55,53,47,0.09)", "strong": "rgba(55,53,47,0.16)",
        "blue": "#2383e2", "bluehover": "#0077d4", "bluesoft": "rgba(35,131,226,0.14)",
        "green": "#448361", "red": "#d44c47", "yellow": "#cb912f", "orange": "#d9730d",
        "track": "#d5d4d1", "tag": "#e3e2e0", "selection": "#cfe2f6", "scroll": "rgba(55,53,47,0.16)",
        "scrollhover": "rgba(55,53,47,0.3)", "focus": "rgba(35,131,226,0.57)",
    },
}
C = dict(THEMES["dark"], name="dark")
TEXT = C["text"]
MUTED = C["text2"]
ACCENT = C["blue"]
WARM = "#e8a23c"
GOOD = C["green"]
SCALE = [1.0]


def px(value):
    """A size in the current interface scale."""
    return round(value * SCALE[0])


def set_scale(value):
    SCALE[0] = max(.8, min(1.6, round(value, 2)))
    icon.cache_clear()
    return SCALE[0]


def system_theme():
    return "dark"


def use_theme(name):
    global TEXT, MUTED, ACCENT, GOOD
    C.clear()
    C.update(THEMES[name if name in THEMES else "dark"])
    C["name"] = name if name in THEMES else "dark"
    TEXT, MUTED, ACCENT, GOOD = C["text"], C["text2"], C["blue"], C["green"]
    icon.cache_clear()


def stylesheet():
    return """
QWidget { background: transparent; color: %(text)s; font-size: 14px; font-family: "FONT_FAMILY"; }
QWidget#window { background: %(bg)s; }
QDialog#dialog, QWidget#dialog { background: %(dialog)s; }
QWidget#sidebar { background: %(side)s; }
QWidget#page, QWidget#list, QScrollArea, QStackedWidget, QAbstractScrollArea > QWidget > QWidget { background: transparent; border: none; }
QLabel { background: transparent; }
QLabel#appName { font-size: 16px; font-weight: 600; font-family: "TITLE_FAMILY"; }
QLabel#status { font-size: 12px; color: %(text2)s; }
QLabel#pageTitle { font-size: 32px; font-weight: 700; font-family: "TITLE_FAMILY"; }
QLabel#pageSub, QLabel#muted, QLabel#detail, QLabel#desc { color: %(text2)s; }
QLabel#pageSub { font-size: 14px; }
QLabel#desc { font-size: 12px; }
QLabel#risk { color: %(orange)s; font-size: 13px; font-weight: 800; padding-right: 4px; }
QLabel#flag { color: %(text3)s; font-size: 10px; font-weight: 600; }
QPushButton#more { border: none; border-radius: 8px; background: transparent; color: %(text2)s; padding: 0 14px;
    min-height: 38px; margin-top: 6px; font-size: 13px; }
QPushButton#more:hover { background: %(hover)s; color: %(text)s; }
QLabel#bannerText { color: %(text)s; font-size: 13px; }
QLabel#section { font-size: 12px; font-weight: 600; color: %(text2)s; padding: 0 2px 4px 2px; }
QLabel#big { font-size: 18px; font-weight: 600; font-family: "TITLE_FAMILY"; }
QLabel#setLabel { font-size: 14px; font-weight: 400; }
QLabel#serverName { font-size: 15px; font-weight: 500; font-family: "TITLE_FAMILY"; }
QLabel#active { color: %(green)s; font-size: 12px; font-weight: 500; }
QLabel#warning { color: %(orange)s; }
QLabel#topTitle { color: %(text2)s; font-size: 13px; }
QLabel#tag { background: %(tag)s; border-radius: 4px; padding: 1px 7px; font-size: 12px; color: %(text)s; }
QFrame#callout { background: %(callout)s; border-radius: 8px; }
QFrame#card { background: %(callout)s; border-radius: 10px; }
QFrame#tile { background: %(callout)s; border-radius: 10px; }
QFrame#tile:hover { background: %(hover)s; }
QFrame#tourBubble { background: %(dialog)s; border: 1px solid %(border)s; border-radius: 12px; }
QFrame#finderPanel { background: %(dialog)s; border: 1px solid %(border)s; border-radius: 10px; }
QPushButton#finderRow { background: transparent; border: none; border-radius: 6px; text-align: left; padding: 0; }
QPushButton#finderRow:hover { background: %(hover)s; }
QPushButton#finderRow[current="true"] { background: %(hover)s; }
QPlainTextEdit { background: %(input)s; border: 1px solid %(border)s; border-radius: 8px; padding: 6px 8px; }
QPlainTextEdit:focus { border: 1px solid %(focus)s; }
QFrame#row { background: transparent; border: none; border-radius: 8px; }
QLabel#prop { color: %(text2)s; font-size: 14px; min-width: 110px; }
QFrame#row:hover { background: %(hover)s; }
QFrame#setRow { background: transparent; }
QPushButton#nav { text-align: left; padding: 0 12px; border: none; border-radius: 8px;
    color: %(text2)s; font-size: 15px; font-weight: 500; background: transparent; min-height: 38px; max-height: 38px; }
QPushButton#nav:hover { background: %(hover)s; color: %(text)s; }
QPushButton#nav:checked { background: %(active)s; color: %(text)s; }
QPushButton#lang { border: none; border-radius: 8px; background: transparent; padding: 0; color: %(text2)s;
    font-size: 12px; font-weight: 600; min-height: 36px; max-height: 36px; min-width: 36px; max-width: 36px; }
QPushButton#lang:hover { background: %(hover)s; color: %(text)s; }
QPushButton#tool { border: none; border-radius: 8px; background: transparent; padding: 0; min-height: 36px; max-height: 36px; min-width: 36px; max-width: 36px; }
QPushButton#tool:hover { background: %(hover)s; }
QPushButton#tool:pressed { background: %(active)s; }
QPushButton#tab { border: none; border-radius: 0; background: transparent; padding: 6px 2px; color: %(text2)s;
    font-weight: 500; border-bottom: 2px solid transparent; }
QPushButton#tab:hover { color: %(text)s; }
QPushButton#tab:checked { color: %(text)s; border-bottom: 2px solid %(text)s; }
QPushButton#winctl, QPushButton#winclose { border: none; border-radius: 0; background: transparent;
    padding: 0; color: %(text2)s; font-family: "GLYPH_FAMILY"; font-size: 10px; }
QPushButton#winctl:hover { background: %(hover)s; color: %(text)s; }
QPushButton#winctl:pressed { background: %(active)s; }
QPushButton#winclose:hover { background: #c42b1c; color: #ffffff; }
QPushButton#winclose:pressed { background: #b22a1b; color: #ffffff; }
QPushButton#dialogClose { border: none; border-radius: 6px; background: transparent; padding: 0; color: %(text2)s;
    font-family: "GLYPH_FAMILY"; font-size: 9px; }
QPushButton#dialogClose:hover { background: %(hover)s; color: %(text)s; }
QPushButton { background: transparent; border: 1px solid %(strong)s; border-radius: 6px; padding: 5px 12px;
    font-weight: 500; min-height: 20px; }
QPushButton:hover { background: %(hover)s; }
QPushButton:pressed { background: %(active)s; }
QPushButton:disabled { color: %(text3)s; border-color: %(border)s; }
QPushButton#primary { background: %(blue)s; border: none; color: #ffffff; padding: 6px 14px; }
QPushButton#primary:hover { background: %(bluehover)s; }
QPushButton#primary:disabled { background: %(bluesoft)s; color: %(text3)s; }
QPushButton#danger, QPushButton#privacy { color: %(red)s; border-color: rgba(235,87,87,0.4); }
QPushButton#danger:hover, QPushButton#privacy:hover { background: rgba(235,87,87,0.1); }
QPushButton#quiet, QPushButton#icon, QPushButton#priority, QPushButton#ghost {
    border: none; background: transparent; padding: 4px 8px; color: %(text2)s; }
QPushButton#quiet:hover, QPushButton#icon:hover, QPushButton#priority:hover, QPushButton#ghost:hover {
    background: %(hover)s; color: %(text)s; }
QPushButton#select { border: none; background: transparent; border-radius: 6px; padding: 4px 24px 4px 8px;
    color: %(text2)s; font-weight: 400; text-align: left; }
QPushButton#select:hover { background: %(hover)s; color: %(text)s; }
QPushButton#field { text-align: left; background: %(input)s; border: 1px solid %(border)s; border-radius: 6px;
    padding: 6px 26px 6px 10px; font-weight: 400; }
QPushButton#field:hover { background: %(hover)s; }
QLineEdit { background: %(input)s; border: 1px solid %(border)s; border-radius: 6px; padding: 6px 10px;
    selection-background-color: %(selection)s; }
QLineEdit:focus { border: 1px solid %(focus)s; }
QLineEdit#search { background: %(input)s; border: 1px solid transparent; border-radius: 6px; padding: 5px 8px 5px 30px; }
QLineEdit#search:hover { background: %(hover)s; }
QLineEdit#search:focus { border: 1px solid %(focus)s; background: %(input)s; }
QListWidget { background: transparent; border: none; outline: none; }
QListWidget::item { padding: 8px 8px; border: none; border-radius: 6px; }
QListWidget::item:hover { background: %(hover)s; }
QListWidget::item:selected { background: %(active)s; color: %(text)s; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator { width: 14px; height: 14px; border: 1.5px solid %(text3)s; border-radius: 4px; background: transparent; }
QCheckBox::indicator:hover { background: %(hover)s; border-color: %(text2)s; }
QCheckBox::indicator:checked { background: %(blue)s; border-color: %(blue)s; image: url("CHECK_PATH"); }
QScrollBar:vertical { width: 10px; background: transparent; margin: 2px 1px 2px 1px; }
QScrollBar::handle:vertical { background: %(scroll)s; min-height: 32px; border-radius: 4px; margin: 0 2px; }
QScrollBar::handle:vertical:hover { background: %(scrollhover)s; }
QScrollBar:horizontal { height: 0; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QProgressBar { background: %(active)s; border: none; border-radius: 2px; min-height: 4px; max-height: 4px; }
QProgressBar::chunk { background: %(blue)s; border-radius: 2px; }
QMenu { background: %(menu)s; border: 1px solid %(border)s; padding: 6px; }
QMenu::item { padding: 6px 28px 6px 10px; border-radius: 6px; margin: 0; }
QMenu::item:selected { background: %(hover)s; }
QMenu::item:disabled { color: %(text3)s; }
QMenu::icon { padding-left: 8px; }
QMenu::indicator { width: 0; }
QMenu::separator { height: 1px; background: %(border)s; margin: 6px 4px; }
QFrame#popup { background: %(menu)s; border: 1px solid %(border)s; }
QListWidget#pickList { border: none; background: transparent; }
QListWidget#pickList::item { border: none; border-radius: 6px; padding: 6px 8px; }
QListWidget#pickList::item:hover { background: %(hover)s; }
QListWidget#pickList::item:selected { background: %(active)s; color: %(text)s; }
QToolTip { background: %(menu)s; color: %(text)s; border: 1px solid %(border)s; padding: 4px 8px; }
""" % C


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
        transition.setStartValue(0.0)
        transition.setEndValue(1.0)
    transition.stop()
    transition.start()


def round_corners(widget, small=False):
    """Windows 11 draws rounded corners and a soft shadow, like Notion's popovers."""
    try:
        preference = ctypes.c_int(3 if small else 2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(int(widget.winId()), 33, ctypes.byref(preference),
                                                   ctypes.sizeof(preference))
    except (AttributeError, OSError):
        pass


def dark_frame(widget):
    try:
        dark = ctypes.c_int(1 if C.get("name") == "dark" else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(int(widget.winId()), 20, ctypes.byref(dark), ctypes.sizeof(dark))
    except (AttributeError, OSError):
        pass


# ------------------------------------------------------------------ frameless windows

WM_NCCALCSIZE, WM_NCHITTEST = 0x0083, 0x0084
HT = {"client": 1, "caption": 2, "left": 10, "right": 11, "top": 12, "topleft": 13, "topright": 14,
      "bottom": 15, "bottomleft": 16, "bottomright": 17}


class NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [("rgrc", wintypes.RECT * 3), ("lppos", ctypes.c_void_p)]


class Frameless:
    """Hides the Windows title strip but keeps native resizing, snapping, shadow and rounded corners.

    Subclasses list widgets that drag the window in `self.drag_areas` and may set `self.resizable`.
    """
    resizable = True

    def make_frameless(self):
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.drag_areas = []

    def native_setup(self):
        try:
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            style = user32.GetWindowLongW(hwnd, -16)
            style |= 0x00C00000 | 0x00020000 | (0x00040000 | 0x00010000 if self.resizable else 0)  # caption, min, thick frame, max
            user32.SetWindowLongW(hwnd, -16, style)
            margins = (ctypes.c_int * 4)(0, 0, 1, 0)
            ctypes.windll.dwmapi.DwmExtendFrameIntoClientArea(hwnd, margins)
            dark = ctypes.c_int(1 if C.get("name", "dark") == "dark" else 0)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
            user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0027)  # frame changed, no move/size/zorder
        except (AttributeError, OSError):
            pass

    def frameless_event(self, event_type, message):
        if bytes(event_type) != b"windows_generic_MSG":
            return None
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == WM_NCCALCSIZE and msg.wParam:
            if self.isMaximized():
                user32 = ctypes.windll.user32
                frame = user32.GetSystemMetrics(32) + user32.GetSystemMetrics(92)  # size frame + padded border
                params = NCCALCSIZE_PARAMS.from_address(msg.lParam)
                rect = params.rgrc[0]
                rect.left += frame
                rect.top += frame
                rect.right -= frame
                rect.bottom -= frame
            return True, 0
        if msg.message == WM_NCHITTEST:
            pos = self.mapFromGlobal(QCursor.pos())
            x, y, w, h, edge = pos.x(), pos.y(), self.width(), self.height(), 6
            if self.resizable and not self.isMaximized():
                left, right, top, bottom = x < edge, x >= w - edge, y < edge, y >= h - edge
                for name, hit in (("topleft", top and left), ("topright", top and right),
                                  ("bottomleft", bottom and left), ("bottomright", bottom and right),
                                  ("left", left), ("right", right), ("top", top), ("bottom", bottom)):
                    if hit:
                        return True, HT[name]
            child = self.childAt(pos)
            for area in self.drag_areas:
                if area.isVisible() and area.rect().contains(area.mapFrom(self, pos)):
                    if child is None or child is area or not isinstance(child, (QAbstractButton,)) and \
                            child.objectName() not in ("nav",) and not hasattr(child, "clicked"):
                        return True, HT["caption"]
            return True, HT["client"]
        return None


GLYPHS = {"min": "\ue921", "max": "\ue922", "restore": "\ue923", "close": "\ue8bb"}


class CaptionButton(QPushButton):
    """A caption button keeps its own size whatever the stylesheet says about buttons."""

    def __init__(self, text, name, height):
        super().__init__(text, objectName=name)
        self.box = QSize(46, height)
        self.setFixedSize(self.box)

    def sizeHint(self):
        return self.box

    def minimumSizeHint(self):
        return self.box

    def polish(self):
        self.setFixedSize(self.box)

    def event(self, event):
        result = super().event(event)
        if event.type() in (event.Type.Polish, event.Type.StyleChange) and self.size() != self.box:
            self.setFixedSize(self.box)
        return result


class WindowControls(QWidget):
    """Minimize, maximize and close with the same glyphs Windows uses."""

    def __init__(self, window, *, maximize=True, height=40):
        super().__init__()
        self.window = window
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.buttons = {}
        for kind in ("min", "max", "close") if maximize else ("close",):
            button = CaptionButton(GLYPHS[kind], "winclose" if kind == "close" else "winctl", height)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setToolTip({"min": "Свернуть", "max": "Развернуть", "close": "Закрыть"}[kind])
            row.addWidget(button)
            self.buttons[kind] = button
        self.buttons["close"].clicked.connect(window.close)
        if maximize:
            self.buttons["min"].clicked.connect(window.showMinimized)
            self.buttons["max"].clicked.connect(self.toggle)

    def toggle(self):
        if self.window.isMaximized():
            self.window.showNormal()
        else:
            self.window.showMaximized()

    def sync(self):
        if "max" in self.buttons:
            self.buttons["max"].setText(GLYPHS["restore" if self.window.isMaximized() else "max"])


def fonts():
    """Notion's stack on Windows: Segoe UI Variable, falling back to Segoe UI."""
    from PySide6.QtGui import QFontDatabase
    available = set(QFontDatabase.families())
    pick = lambda *names: next((name for name in names if name in available), "Segoe UI")
    return {"FONT_FAMILY": pick("Segoe UI Variable Text", "Segoe UI Variable Display", "Segoe UI"),
            "TITLE_FAMILY": pick("Segoe UI Variable Display", "Segoe UI"),
            "GLYPH_FAMILY": pick("Segoe Fluent Icons", "Segoe MDL2 Assets")}


def styled():
    text = stylesheet()
    for key, value in fonts().items():
        text = text.replace(key, value)
    if SCALE[0] != 1:
        text = re.sub(r"(\d+(?:\.\d+)?)px", lambda m: (str(round(float(m.group(1)) * SCALE[0])) if float(m.group(1)) > 2
                                                     else m.group(1)) + "px", text)
    return text


class Dialog(Frameless, QDialog):
    """A Notion-style modal: no title strip, just a small close cross; drag it by its top edge."""
    resizable = False

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("dialog")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.make_frameless()
        self.shell = QVBoxLayout(self)
        self.shell.setContentsMargins(0, 0, 0, 0)
        self.shell.setSpacing(0)
        strip = QWidget()
        strip.setFixedHeight(px(36))
        line = QHBoxLayout(strip)
        line.setContentsMargins(0, px(8), px(8), 0)
        line.addStretch()
        close = QPushButton(GLYPHS["close"], objectName="dialogClose")
        close.setFixedSize(px(28), px(28))
        close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close.clicked.connect(self.reject)
        line.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        self.shell.addWidget(strip)
        self.drag_areas = [strip]
        self.body = QWidget()
        self.shell.addWidget(self.body, 1)

    def content(self):
        """Layout for the dialog's own widgets (use instead of QVBoxLayout(dialog))."""
        if self.body.layout() is None:
            QVBoxLayout(self.body)
        return self.body.layout()

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_native", False):
            self._native = True
            self.native_setup()
            round_corners(self)
        reveal(self)

    def nativeEvent(self, event_type, message):
        result = self.frameless_event(event_type, message)
        return result if result is not None else super().nativeEvent(event_type, message)


class Menu(QMenu):
    """Notion's popover: rounded corners and a soft shadow from Windows."""

    def showEvent(self, event):
        super().showEvent(event)
        round_corners(self)


class Switch(QCheckBox):
    """Notion's small switch: 30×18, the knob glides only when clicked."""

    def __init__(self, text=""):
        super().__init__(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.position = 0.0
        self.slide = QVariantAnimation(self)
        self.slide.setDuration(180)
        self.slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.slide.valueChanged.connect(self.move_knob)
        self.toggled.connect(self.glide)

    def move_knob(self, value):
        self.position = float(value)
        self.update()

    def glide(self, checked):
        target = 1.0 if checked else 0.0
        if not animations_enabled() or not self.isVisible():
            self.position = target
            self.update()
            return
        self.slide.stop()
        self.slide.setStartValue(self.position)
        self.slide.setEndValue(target)
        self.slide.start()

    def showEvent(self, event):
        super().showEvent(event)
        if self.slide.state() != QVariantAnimation.State.Running:
            self.position = 1.0 if self.isChecked() else 0.0

    def sizeHint(self):
        text = self.fontMetrics().horizontalAdvance(self.text()) + 10 if self.text() else 0
        return QSize(32 + text, 22)

    def minimumSizeHint(self):
        return QSize(32, 22)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        y = (self.height() - 18) / 2
        off, on = QColor(C["track"]), QColor(C["blue"])
        amount = max(0.0, min(1.0, self.position))
        track = QColor(round(off.red() + (on.red() - off.red()) * amount),
                       round(off.green() + (on.green() - off.green()) * amount),
                       round(off.blue() + (on.blue() - off.blue()) * amount))
        if not self.isEnabled():
            track.setAlpha(110)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(1, y, 30, 18), 9, 9)
        p.setBrush(QColor(0, 0, 0, 45))
        p.drawEllipse(QRectF(3 + 12 * self.position, y + 2.6, 14, 14))
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QRectF(3 + 12 * self.position, y + 2, 14, 14))
        if self.text():
            p.setPen(QColor(C["text"] if self.isEnabled() else C["text3"]))
            text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width() - 42)
            p.drawText(QRectF(42, 0, self.width() - 42, self.height()),
                       int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
        p.end()


Toggle = Switch


class FadeStack(QStackedWidget):
    """Pages appear like Notion's: a short fade and a 6px rise, only when the user switches."""

    def show_page(self, index):
        if index == self.currentIndex():
            return
        self.setCurrentIndex(index)
        page = self.currentWidget()
        if not animations_enabled():
            return
        effect = QGraphicsOpacityEffect(page)
        page.setGraphicsEffect(effect)
        fade = QPropertyAnimation(effect, b"opacity", page)
        fade.setDuration(220)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        fade.finished.connect(lambda: page.setGraphicsEffect(None))
        rise = QPropertyAnimation(page, b"pos", page)
        rise.setDuration(240)
        rise.setStartValue(page.pos() + QPoint(0, 6))
        rise.setEndValue(page.pos())
        rise.setEasingCurve(QEasingCurve.Type.OutCubic)
        page._transition = (fade, rise)
        fade.start()
        rise.start()


class Dot(QLabel):
    """A still status dot with text (no pulsing)."""

    def __init__(self, style="status"):
        super().__init__(objectName=style)
        self.color = QColor(C["text3"])
        self.setContentsMargins(12, 0, 0, 0)

    def set_state(self, text, color, _pulsing=False):
        self.setText(text)
        self.color = QColor(color)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self.color)
        p.drawEllipse(QPointF(3, self.height() / 2 + .5), 3, 3)
        p.end()


Pill = Dot


class OnlineIndicator(QLabel):
    """Latency text, or a still green dot for the active server."""

    def __init__(self):
        super().__init__(objectName="muted")
        self.connected = False
        self.setMinimumHeight(20)

    def set_online(self, connected):
        self.connected = connected
        self.update()

    def paintEvent(self, event):
        if not self.connected:
            super().paintEvent(event)
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C["green"]))
        p.drawEllipse(QPointF(self.width() - 8, self.height() / 2), 4, 4)
        p.end()


@lru_cache(maxsize=1)
def logo_pixmap():
    return QPixmap(str(ASSETS / "logo.png"))


class Logo(QLabel):
    def __init__(self, size=38):
        super().__init__()
        self.setFixedSize(size, size)
        self.setPixmap(logo_pixmap().scaled(size * 2, size * 2, Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation))
        self.setScaledContents(True)


class IconButton(QPushButton):
    pass


@lru_cache(maxsize=64)
def icon(name, color=None, filled=False):
    color = color or C["text2"]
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
        p.end()
        return QIcon(str(Path(__file__).with_name("assets") / "logo.png"))
    if name == "globe":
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
    elif name == "close":
        line((7, 7), (17, 17))
        line((17, 7), (7, 17))
    elif name == "chevron":
        line((9.5, 6), (15.5, 12), (9.5, 18))
    elif name == "activity":
        line((2, 12), (7, 12), (10, 5), (14, 19), (17, 12), (22, 12))
    elif name == "power":
        p.drawArc(QRectF(4, 4, 16, 16), 120 * 16, 300 * 16)
        line((12, 3), (12, 11))
    elif name == "star":
        import math
        star = QPolygonF()
        for index in range(10):
            radius = 8.6 if index % 2 == 0 else 4.4
            angle = math.radians(-90 + index * 36)
            star.append(QPointF(12 + radius * math.cos(angle), 12.8 + radius * math.sin(angle)))
        p.setPen(QPen(QColor(color), 2.4 if filled else 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        if filled:
            p.setBrush(QColor(color))
        p.drawPolygon(star)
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
    elif name == "lock":
        box(5, 11, 14, 10, 2.5)
        p.drawArc(QRectF(8, 4, 8, 12), 0, 180 * 16)
        line((8, 10), (8, 10.5))
        line((16, 10), (16, 10.5))
    elif name == "broom":
        line((15, 3), (11, 13))
        line((6, 13), (17, 13), (19, 21), (4, 21), (6, 13))
        line((9, 17), (9, 21))
        line((13.5, 17), (13.5, 21))
    elif name == "server":
        box(4, 4, 16, 7, 2)
        box(4, 13, 16, 7, 2)
        circle(8, 7.5, .6)
        circle(8, 16.5, .6)
    elif name == "network":
        circle(12, 5, 2.2)
        circle(5, 19, 2.2)
        circle(19, 19, 2.2)
        line((11, 7), (6, 17))
        line((13, 7), (18, 17))
        line((7.2, 19), (16.8, 19))
    elif name == "key":
        circle(8, 14, 4)
        line((11, 11), (20, 4))
        line((17, 7), (19.5, 9.5))
    elif name == "moon":
        outer, inner = QPainterPath(), QPainterPath()
        outer.addEllipse(QPointF(11.5, 12.5), 8, 8)
        inner.addEllipse(QPointF(16, 8), 7, 7)
        p.drawPath(outer.subtracted(inner))
    elif name == "sun":
        import math
        circle(12, 12, 4)
        for index in range(8):
            angle = math.radians(index * 45)
            line((12 + 7 * math.cos(angle), 12 + 7 * math.sin(angle)), (12 + 9.4 * math.cos(angle), 12 + 9.4 * math.sin(angle)))
    elif name == "sort":
        line((7, 4), (7, 20))
        line((3.5, 7.5), (7, 4), (10.5, 7.5))
        line((17, 20), (17, 4))
        line((13.5, 16.5), (17, 20), (20.5, 16.5))
    elif name == "cookie":
        circle(12, 12, 8.5)
        for x, y in ((9, 8), (15, 10), (8, 14), (13, 16)):
            circle(x, y, .55)
    elif name == "egg":
        egg = QPainterPath()
        egg.moveTo(12, 3)
        egg.cubicTo(16.5, 3, 19.5, 10, 19.5, 14)
        egg.cubicTo(19.5, 18.5, 16, 21, 12, 21)
        egg.cubicTo(8, 21, 4.5, 18.5, 4.5, 14)
        egg.cubicTo(4.5, 10, 7.5, 3, 12, 3)
        p.drawPath(egg)
        p.drawLine(QPointF(5.5, 9.5), QPointF(18.5, 9.5))       # the hat's brim
        p.drawPolyline(QPolygonF([QPointF(8, 9.5), QPointF(9, 4.8), QPointF(15, 4.8), QPointF(16, 9.5)]))
        line((9, 13), (11, 13))                                  # dark glasses
        line((13, 13), (15, 13))
    elif name == "wall":
        box(3, 5, 18, 14, 1.5)
        line((3, 9.7), (21, 9.7))
        line((3, 14.3), (21, 14.3))
        line((9, 5), (9, 9.7))
        line((15, 5), (15, 9.7))
        line((12, 9.7), (12, 14.3))
        line((7, 14.3), (7, 19))
        line((17, 14.3), (17, 19))
    elif name == "plug":
        line((9, 3), (9, 8))
        line((15, 3), (15, 8))
        box(6, 8, 12, 6, 2)
        line((12, 14), (12, 17), (12, 21))
    elif name == "block":
        circle(12, 12, 8.5)
        line((6, 18), (18, 6))
    elif name == "link":
        box(3, 9, 9, 6, 3)
        box(12, 9, 9, 6, 3)
        line((9, 12), (15, 12))
    elif name == "windows":
        for x, y in ((4, 4), (12.8, 4), (4, 12.8), (12.8, 12.8)):
            box(x, y, 7.2, 7.2, 1)
    elif name == "help":
        circle(12, 12, 9)
        path = QPainterPath()
        path.moveTo(9.3, 9.6)
        path.cubicTo(9.3, 6.6, 14.7, 6.6, 14.7, 9.6)
        path.cubicTo(14.7, 11.6, 12, 11.6, 12, 14)
        p.drawPath(path)
        circle(12, 17, .35)
    elif name == "eye":
        path = QPainterPath()
        path.moveTo(2.5, 12)
        path.quadTo(12, 3, 21.5, 12)
        path.quadTo(12, 21, 2.5, 12)
        p.drawPath(path)
        circle(12, 12, 3)
    elif name == "check":
        line((5, 12.5), (10, 17.5), (19, 7))
    elif name == "download":
        line((12, 3), (12, 15))
        line((7, 10.5), (12, 15.5), (17, 10.5))
        line((4, 20), (20, 20))
    p.end()
    return QIcon(pixmap)


def spy_egg(size, coat=None, shell=None):
    """The mascot: an egg in a hat and a coat with dark glasses, the incognito sign of Yaytsegate."""
    coat = QColor(coat or "#8a6a4f")      # a trench coat
    hat_color = QColor("#3d4250")
    glasses = QColor("#22252c")
    shell = QColor(shell or "#f4e2c6")
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 100, size / 100)
    p.setPen(Qt.PenStyle.NoPen)
    egg = QPainterPath()                       # the egg
    egg.moveTo(50, 14)
    egg.cubicTo(70, 14, 82, 44, 82, 60)
    egg.cubicTo(82, 80, 68, 92, 50, 92)
    egg.cubicTo(32, 92, 18, 80, 18, 60)
    egg.cubicTo(18, 44, 30, 14, 50, 14)
    p.setBrush(shell)
    p.drawPath(egg)
    p.setBrush(QColor(255, 255, 255, 110))
    p.drawEllipse(QPointF(36, 47), 4, 6)
    collar = QPainterPath()                    # the coat with its turned-up collar
    collar.moveTo(19, 66)
    collar.cubicTo(30, 70, 40, 66, 50, 80)
    collar.cubicTo(60, 66, 70, 70, 81, 66)
    collar.cubicTo(80, 82, 67, 93, 50, 93)
    collar.cubicTo(33, 93, 20, 82, 19, 66)
    p.setBrush(coat)
    p.drawPath(collar)
    p.setBrush(QColor(255, 255, 255, 60))
    p.drawEllipse(QPointF(50, 86), 1.8, 1.8)
    p.drawEllipse(QPointF(50, 79), 1.8, 1.8)
    p.setBrush(hat_color)                      # the hat
    p.drawRoundedRect(QRectF(14, 36, 72, 7), 3.5, 3.5)
    hat = QPainterPath()
    hat.moveTo(27, 38)
    hat.cubicTo(27, 22, 32, 10, 50, 13)
    hat.cubicTo(68, 10, 73, 22, 73, 38)
    hat.closeSubpath()
    p.drawPath(hat)
    p.setBrush(QColor("#c9a46a"))
    p.drawRect(QRectF(27.5, 31, 45, 5))
    p.setBrush(glasses)                        # dark glasses
    p.drawRoundedRect(QRectF(29, 50, 17, 10), 4, 4)
    p.drawRoundedRect(QRectF(54, 50, 17, 10), 4, 4)
    p.drawRect(QRectF(45, 53, 10, 2.4))
    p.setBrush(QColor(255, 255, 255, 90))
    p.drawEllipse(QPointF(34, 53.5), 2.2, 1.6)
    p.drawEllipse(QPointF(59, 53.5), 2.2, 1.6)
    p.end()
    return pixmap


def icon_button(symbol, tooltip, text="", *, style="icon", color=None):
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


def content_box(image):
    """Bounds of the visible part of a picture (transparent margins trimmed)."""
    width, height = image.width(), image.height()
    left, top, right, bottom = width, height, -1, -1
    for y in range(height):
        for x in range(width):
            if image.pixelColor(x, y).alpha() > 24:
                left, right = min(left, x), max(right, x)
                top, bottom = min(top, y), max(bottom, y)
    if right < 0:
        return None
    return left, top, right - left + 1, bottom - top + 1


def light_content(picture):
    """True for a white logo that would vanish on a white tile."""
    image = picture.toImage().scaled(24, 24)
    seen = bright = 0
    for y in range(24):
        for x in range(24):
            color = image.pixelColor(x, y)
            if color.alpha() > 128:
                seen += 1
                bright += color.lightnessF() > .86
    return seen > 0 and bright / seen > .8


def tile(source, size):
    """Every site and app logo as the same rounded square.

    Square logos (YouTube, Discord, most apps) fill the whole tile; round or loose ones
    (Telegram, ChatGPT) sit on a white tile, so nothing ends up as a square inside a circle.
    """
    ratio = QApplication.instance().devicePixelRatio() if QApplication.instance() else 1.0
    side = round(size * ratio)
    if isinstance(source, QIcon):
        picture = source.pixmap(QSize(256, 256))
    elif isinstance(source, QPixmap):
        picture = source
    else:
        picture = QPixmap(str(source))
    if picture.isNull():
        return QPixmap()
    probe = picture.toImage().scaled(48, 48, Qt.AspectRatioMode.IgnoreAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
    box = content_box(probe)
    scale_x, scale_y = picture.width() / 48, picture.height() / 48
    full = False
    if box:
        x, y, w, h = box
        corners = [(x + w * .1, y + h * .1), (x + w * .9, y + h * .1), (x + w * .1, y + h * .9), (x + w * .9, y + h * .9)]
        full = .8 < w / h < 1.25 and all(probe.pixelColor(min(47, int(cx)), min(47, int(cy))).alpha() > 200
                                        for cx, cy in corners)
        crop = QRectF(x * scale_x, y * scale_y, w * scale_x, h * scale_y).toRect()
        picture = picture.copy(crop)
    result = QPixmap(side, side)
    result.fill(Qt.GlobalColor.transparent)
    p = QPainter(result)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    path = QPainterPath()
    radius = side * .24
    path.addRoundedRect(QRectF(0, 0, side, side), radius, radius)
    p.setClipPath(path)
    if full:
        p.drawPixmap(QRectF(0, 0, side, side).toRect(), picture)
    else:
        p.fillPath(path, QColor("#37352f" if light_content(picture) else "#ffffff"))
        inset = side * .17
        area = QRectF(inset, inset, side - 2 * inset, side - 2 * inset)
        shown = picture.size().scaled(area.size().toSize(), Qt.AspectRatioMode.KeepAspectRatio)
        target = QRectF(0, 0, shown.width(), shown.height())
        target.moveCenter(area.center())
        p.drawPixmap(target.toRect(), picture)
    p.end()
    result.setDevicePixelRatio(ratio)
    return result


circular = tile


def draw_chevron(widget):
    """The small down chevron of Notion's dropdowns, at the right edge of a button."""
    p = QPainter(widget)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor(C["text2"]), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                  Qt.PenJoinStyle.RoundJoin))
    x, y = widget.width() - px(14), widget.height() / 2
    p.drawPolyline(QPolygonF([QPointF(x - 3.5, y - 1.5), QPointF(x, y + 2), QPointF(x + 3.5, y - 1.5)]))
    p.end()


class Select(QPushButton):
    """A quiet Notion dropdown: the current value with a small chevron, choices in a rounded popover.

    Speaks the part of QComboBox the app uses, so it can replace it.
    """
    activated = Signal(int)

    def __init__(self, style="select"):
        super().__init__(objectName=style)
        self.entries = []
        self.hints = {}
        self.index = -1
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(px(16), px(16)))
        self.clicked.connect(self.popup)

    # QComboBox-like API
    def addItem(self, *args):
        if args and isinstance(args[0], QIcon):
            item_icon, text, *rest = args
        else:
            item_icon, (text, *rest) = None, args
        self.entries.append((item_icon, text, rest[0] if rest else None))
        if self.index < 0:
            self.setCurrentIndex(0)

    def addItems(self, texts):
        for text in texts:
            self.addItem(text, text)

    def clear(self):
        self.entries.clear()
        self.hints.clear()
        self.index = -1
        self.setText("")
        self.setIcon(QIcon())

    def count(self):
        return len(self.entries)

    def itemText(self, index):
        return self.entries[index][1]

    def itemData(self, index, role=None):
        if role is not None:
            return self.hints.get(index)
        return self.entries[index][2]

    def setItemData(self, index, value, _role=None):
        """A hint shown when the pointer rests on this choice."""
        self.hints[index] = value

    def findData(self, data):
        return next((i for i, entry in enumerate(self.entries) if entry[2] == data), -1)

    def currentIndex(self):
        return self.index

    def currentData(self):
        return self.entries[self.index][2] if 0 <= self.index < len(self.entries) else None

    def currentText(self):
        return self.entries[self.index][1] if 0 <= self.index < len(self.entries) else ""

    def setCurrentText(self, text):
        index = next((i for i, entry in enumerate(self.entries) if entry[1] == text), -1)
        if index >= 0:
            self.setCurrentIndex(index)

    def setCurrentIndex(self, index):
        if not 0 <= index < len(self.entries):
            return
        self.index = index
        item_icon, text, _data = self.entries[index]
        self.setText(text)
        self.setIcon(item_icon or QIcon())

    def setSizeAdjustPolicy(self, _policy):
        pass

    def sizeHint(self):
        hint = super().sizeHint()
        text = self.fontMetrics().horizontalAdvance(self.text())
        extra = self.iconSize().width() + px(8) if not self.icon().isNull() else 0
        return QSize(max(hint.width(), text + extra + px(40)), hint.height())

    def minimumSizeHint(self):
        return self.sizeHint()

    def popup(self):
        menu = Menu(self)
        menu.setMinimumWidth(max(self.width(), px(180)))
        for index, (item_icon, text, _data) in enumerate(self.entries):
            action = menu.addAction(item_icon or QIcon(), text)
            if self.hints.get(index):
                action.setToolTip(self.hints[index])
            if index == self.index:
                font = action.font()
                font.setWeight(font.Weight.DemiBold)
                action.setFont(font)
            action.triggered.connect(lambda _checked=False, index=index: self.choose(index))
        menu.setToolTipsVisible(True)
        menu.exec(self.mapToGlobal(QPoint(0, self.height() + px(4))))

    def choose(self, index):
        self.setCurrentIndex(index)
        self.activated.emit(index)

    def paintEvent(self, event):
        super().paintEvent(event)
        draw_chevron(self)


class SearchField(QLineEdit):
    """Notion's search box: soft background, magnifier on the left, blue ring on focus."""

    def __init__(self, placeholder=""):
        super().__init__(placeholderText=placeholder, objectName="search")
        self.setClearButtonEnabled(True)

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        size = px(15)
        p.drawPixmap(px(9), (self.height() - size) // 2, icon("search").pixmap(size, size))
        p.end()


class SmoothScroll(QObject):
    """Wheel scrolling that glides instead of jumping, everywhere in the app."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.motions = {}

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Wheel or not animations_enabled():
            return False
        area = watched.parent() if isinstance(watched, QWidget) else None
        if not isinstance(area, QAbstractScrollArea) or watched is not area.viewport():
            return False
        if event.modifiers() or not event.pixelDelta().isNull() or not event.angleDelta().y():
            return False
        if isinstance(area, QListView):
            area.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        bar = area.verticalScrollBar()
        if bar.maximum() <= bar.minimum():
            return False
        motion = self.motions.get(id(bar))
        if motion is None:
            motion = QPropertyAnimation(bar, b"value", bar)
            motion.setDuration(320)
            motion.setEasingCurve(QEasingCurve.Type.OutCubic)
            motion.destroyed.connect(lambda *_: self.motions.pop(id(bar), None))
            self.motions[id(bar)] = motion
        running = motion.state() == QPropertyAnimation.State.Running
        start = bar.value()
        target = (motion.endValue() if running else start) - event.angleDelta().y() / 120 * px(110)
        target = max(bar.minimum(), min(bar.maximum(), round(target)))
        motion.stop()
        motion.setStartValue(start)
        motion.setEndValue(target)
        motion.start()
        return True


class CrossFade(QWidget):
    """The old look dissolves into the new one: used when the language changes."""

    def __init__(self, host, old):
        super().__init__(host)
        self.old, self.opacity = old, 1.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setGeometry(host.rect())
        self.motion = QVariantAnimation(self)
        self.motion.setStartValue(1.0)
        self.motion.setEndValue(0.0)
        self.motion.setDuration(280)
        self.motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.motion.valueChanged.connect(self.fade)
        self.motion.finished.connect(self.deleteLater)
        self.show()
        self.raise_()

    def start(self):
        if animations_enabled():
            self.motion.start()
        else:
            self.deleteLater()

    def fade(self, value):
        self.opacity = float(value)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setOpacity(self.opacity)
        p.drawPixmap(0, 0, self.old)
        p.end()


class ThemeReveal(QWidget):
    """The old look shrinks away through a growing circle that starts at the theme button."""

    def __init__(self, host, old, origin):
        super().__init__(host)
        self.old, self.origin, self.radius = old, QPointF(origin), 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setGeometry(host.rect())
        corners = (QPointF(0, 0), QPointF(self.width(), 0), QPointF(0, self.height()),
                   QPointF(self.width(), self.height()))
        far = max(((corner.x() - self.origin.x()) ** 2 + (corner.y() - self.origin.y()) ** 2) ** .5
                  for corner in corners)
        self.motion = QVariantAnimation(self)
        self.motion.setStartValue(0.0)
        self.motion.setEndValue(far + 2)
        self.motion.setDuration(620)
        self.motion.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.motion.valueChanged.connect(self.grow)
        self.motion.finished.connect(self.deleteLater)
        self.show()
        self.raise_()

    def start(self):
        if animations_enabled():
            self.motion.start()
        else:
            self.deleteLater()

    def grow(self, value):
        self.radius = float(value)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRect(QRectF(self.rect()))
        hole = QPainterPath()
        hole.addEllipse(self.origin, self.radius, self.radius)
        brush = QBrush(self.old)
        ratio = self.old.devicePixelRatio()
        brush.setTransform(QTransform.fromScale(1 / ratio, 1 / ratio))
        p.fillPath(path.subtracted(hole), brush)
        p.end()
