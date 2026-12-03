"""Settings window, tray and launch entry points of Yaytsegate."""
import ctypes
import hashlib
import os
from dataclasses import replace
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser

import shiboken6

from PySide6.QtCore import QEasingCurve, QEvent, QFileInfo, QPoint, QLockFile, QPropertyAnimation, QSize, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QKeySequence, QPalette, QShortcut
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QButtonGroup, QCheckBox, QFileDialog, QPlainTextEdit, QFileIconProvider, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
    QSystemTrayIcon, QVBoxLayout, QWidget,
)

import automatic
import browser_cache
import diagnostics
import client_autostart
import clients
import global_mode
from gate import Closed, ENV
import integration
import link_router
from i18n import set_language, tr
from interface import (C, SCALE, WARM, Dialog, Dot, FadeStack, Frameless, Logo, Menu, OnlineIndicator,
                       CrossFade, SearchField, Select, SmoothScroll, draw_chevron, Switch, ThemeReveal, WindowControls, dark_frame,
                       icon, icon_button, px, tile, reveal, round_corners, set_scale, styled, use_theme)
import neighbors
import privacy_cleanup
import privacy_guard
import product
import routing_rules
import site_icons
import gate
import strict_gate
import updates
from widgets import (TASKS, alert, ask_text, confirm, describe, label, run_task, set_row, show_dialog,
                     wrapped)

DISABLED = ENV / "setup-paused"


PAGE = 50  # servers shown at once; the rest come with "Show more"


def split_flag(name):
    """'🇸🇪 Sweden' -> ('SE', 'Sweden'): Windows draws flag emoji as two loose letters."""
    text = name.lstrip()
    if len(text) >= 2 and all(0x1F1E6 <= ord(char) <= 0x1F1FF for char in text[:2]):
        return "".join(chr(ord(char) - 0x1F1E6 + 65) for char in text[:2]), text[2:].lstrip()
    return "", name


class ServerName(QLabel):
    def __init__(self, name, tooltip):
        super().__init__(objectName="serverName")
        self.name = name
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setToolTip(tooltip)
        self.setAccessibleName(name)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def resizeEvent(self, event):
        self.setText(self.fontMetrics().elidedText(self.name, Qt.TextElideMode.ElideRight, self.width()))
        super().resizeEvent(event)


def save(approved, priority):
    automatic.write_json(automatic.PREFS, {"approved": sorted(approved), "priority": priority})


def worker_status():
    try:
        data = automatic.read_json(automatic.STATUS)
        if 0 <= time.time() - data["time"] < 12:
            return data
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return {}


class PrivacyWorker(QThread):
    finished_cleanup = Signal(object, str)
    finished_cache = Signal(object, str)
    cleanup_progress = Signal(int, int, str)

    def __init__(self, parent, policy, browser=None, only=None):
        super().__init__(parent)
        self.policy = policy
        self.browser = browser
        self.only = only

    def run(self):
        lock = QLockFile(str(automatic.PURGING))
        lock.setStaleLockTime(0)
        finished = self.finished_cache if self.browser else self.finished_cleanup
        if not lock.tryLock(0):
            finished.emit([], tr("Очистка уже выполняется.", "Cleanup is already running."))
            return
        try:
            if self.browser:
                report = browser_cache.clean(*self.browser, self.cleanup_progress.emit, exceptions=self.policy)
            else:
                report = privacy_cleanup.clear_local(self.cleanup_progress.emit, exceptions=self.policy, only=self.only)
        except ValueError as error:
            finished.emit([], str(error))
        except (OSError, RuntimeError, subprocess.SubprocessError):
            finished.emit([], tr("Очистка прервалась. Запустите её повторно после закрытия приложений.",
                                 "Cleanup stopped. Close the apps and try again."))
        else:
            finished.emit(report, "")
        finally:
            lock.unlock()


class Snapshot(QThread):
    """Collects everything the window shows, so the interface never waits on Windows or a client."""
    ready = Signal(dict)

    def __init__(self, parent):
        super().__init__(parent)
        self.wake = threading.Event()
        self.alive = True
        self.firewall_checked = 0.0
        self.firewall = None
        self.active = True   # the window is in front: fresh data often; behind other windows: rarely

    def refresh(self):
        self.wake.set()

    def stop(self):
        self.alive = False
        self.wake.set()
        self.wait(3000)

    def run(self):
        forced = True
        while self.alive:
            try:
                data = self.collect(forced)
                problem = data.get("client_error")
                if problem != getattr(self, "last_problem", None):
                    self.last_problem = problem
                    if problem:
                        diagnostics.log("servers", problem)
                self.ready.emit(data)
            except Exception as error:  # keep the loop alive; show the problem in the footer
                diagnostics.log_error("snapshot", error)
                self.ready.emit({"error": str(error)})
            self.wake.wait(1.6 if self.active else 8.0)
            forced = self.wake.is_set()
            self.wake.clear()

    def collect(self, forced):
        data = {"at": time.monotonic(), "clients": clients.discover(0 if forced else 5)}
        try:
            client = clients.active(data["clients"])
        except Closed as error:
            client, data["client_error"] = None, str(error)
        data["client"] = client
        data["servers"], data["selected"], data["delays"], data["groups"], data["group"] = [], None, {}, [], None
        if client is not None:
            try:
                data["servers"] = client.servers()
                data["selected"] = client.selected() if client.running else None
                data["delays"] = client.delays()
                if isinstance(client, clients.Clash):
                    data["groups"], data["group"] = client.groups(), client.group()
            except (Closed, OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
                data["client_error"] = str(error)
        data["approved"], data["priority"] = automatic.preferences()
        exe = getattr(getattr(client, "info", None), "exe", None)
        data["client_start"] = bool(exe) and client_autostart.enabled(exe)
        data["neighbors"] = neighbors.scan()
        data["status"] = worker_status()
        try:
            record = integration.state()
        except (OSError, ValueError):
            record = None
        data["installed"] = bool(record and record.get("ready"))
        data["strict"] = strict_gate.settings()
        if data["strict"].get("enabled") and (forced or time.monotonic() - self.firewall_checked > 25):
            import firewall
            try:
                wanted = firewall.wanted()
                self.firewall = (len(wanted), firewall.in_sync(wanted))
            except (OSError, ValueError):
                self.firewall = None
            self.firewall_checked = time.monotonic()
        data["firewall"] = self.firewall
        import protection_status
        try:
            data["health"] = protection_status.collect(data)
            if forced or time.monotonic() - getattr(self, "findings_at", -999) > 60:
                self.findings_at = time.monotonic()
                servers = data.get("servers") or []
                self.findings = protection_status.vpn_findings(client, servers)
            data["findings"] = getattr(self, "findings", [])
        except Exception as error:
            diagnostics.log_error("overview", error)
        return data


class Picker(QPushButton):
    """A compact choice: shows the current value, opens a small list with a search field."""

    def __init__(self, title, search):
        super().__init__(objectName="field")
        self.title, self.search_text = title, search
        self.items = []
        self.value = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(px(16), px(16)))
        self.clicked.connect(self.open)

    def paintEvent(self, event):
        super().paintEvent(event)
        draw_chevron(self)

    def add(self, text, data, item_icon=None, hint=""):
        self.items.append((text, data, item_icon, hint))

    def has(self, data):
        return any(item[1] == data for item in self.items)

    def current(self):
        return self.value

    def set_data(self, data):
        chosen = next((item for item in self.items if item[1] == data), self.items[0] if self.items else None)
        if chosen is None:
            return
        self.value = chosen[1]
        self.setText(chosen[0])
        self.setIcon(chosen[2] or QIcon())
        self.setToolTip(f"{self.title}: {chosen[0]}")

    def open(self):
        popup = QFrame(self, Qt.WindowType.Popup)
        popup.setObjectName("popup")
        popup.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        popup.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        column = QVBoxLayout(popup)
        column.setContentsMargins(px(6), px(6), px(6), px(6))
        column.setSpacing(px(4))
        search = SearchField(self.search_text)
        column.addWidget(search)
        choices = QListWidget(objectName="pickList")
        choices.setIconSize(QSize(px(16), px(16)))
        column.addWidget(choices)

        def fill(text=""):
            choices.clear()
            key = text.strip().casefold()
            for title, data, item_icon, hint in self.items:
                if key and key not in title.casefold():
                    continue
                item = QListWidgetItem(item_icon or QIcon(), f"{title}   {hint}".rstrip())
                item.setData(Qt.ItemDataRole.UserRole, (data,))
                choices.addItem(item)
                if data == self.value:
                    choices.setCurrentItem(item)
            if choices.currentItem() is None and choices.count():
                choices.setCurrentRow(0)

        def choose(item=None):
            item = item or choices.currentItem()
            if item is not None:
                self.set_data(item.data(Qt.ItemDataRole.UserRole)[0])
            popup.close()

        search.textChanged.connect(fill)
        search.returnPressed.connect(choose)
        choices.itemClicked.connect(choose)
        fill()
        rows = min(max(len(self.items), 1), 8)
        popup.resize(max(self.width(), px(280)), px(54) + rows * px(32))
        popup.move(self.mapToGlobal(QPoint(0, self.height() + px(4))))
        popup.show()
        round_corners(popup)
        search.setFocus()


NAV = (("egg", "Обзор", "Overview"), ("server", "Серверы", "Servers"), ("rules", "Правила", "Rules"),
       ("shield", "Защита", "Protection"))
SERVERS_PAGE, RULES_PAGE, PROTECTION_PAGE = 1, 2, 3


BROWSERS = [0.0, []]


def known_browsers(max_age=30.0):
    """Installed browsers, looked up at most every half minute: the lookup touches the registry and disk."""
    if time.monotonic() - BROWSERS[0] > max_age:
        BROWSERS[:] = [time.monotonic(), link_router.browsers(max_age)]
    return list(BROWSERS[1])


def forget_site(rule, rules):
    """No traces of a deleted site: its saved logo goes too, unless another rule still shows it."""
    host = site_icons.host_of(rule.target)
    if host and not any(site_icons.host_of(item.target) == host for item in rules if item.kind == "site"):
        try:
            site_icons.icon_path(host).unlink(missing_ok=True)
        except OSError:
            pass


def browser_title(executable):
    for name, exe in known_browsers():
        if os.path.normcase(exe) == os.path.normcase(executable or ""):
            return name
    return Path(executable or "browser").stem.capitalize()


def cache_period(days):
    return {0: tr("Никогда", "Never"), 1: tr("Каждый день", "Every day"), 3: tr("Раз в 3 дня", "Every 3 days"),
            7: tr("Раз в неделю", "Every week"), 30: tr("Раз в месяц", "Every month")}.get(days, str(days))


class RuleRow(QFrame):
    """A site or app in the rules list: logo, name and its settings in one quiet line; click opens its card."""

    def __init__(self, rule, picture, details, open_card, launch, nested=False):
        super().__init__(objectName="row")
        self.open_card = open_card
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(px(44 if nested else 56))
        self.setToolTip(rule.target)
        line = QHBoxLayout(self)
        line.setContentsMargins(px(34) if nested else px(10), px(4 if nested else 6), px(6), px(4 if nested else 6))
        line.setSpacing(px(12 if nested else 14))
        if nested:   # a small "└" joins the app to its site above
            joint = QLabel("└")
            joint.setObjectName("desc")
            line.insertWidget(0, joint)
        logo = QLabel()
        logo.setFixedSize(px(24 if nested else 30), px(24 if nested else 30))
        logo.setPixmap(picture)
        line.addWidget(logo)
        text = QVBoxLayout()
        text.setSpacing(px(1))
        text.addWidget(label(rule.name, "serverName"))
        text.addWidget(label(details, "desc"))
        line.addLayout(text, 1)
        start = icon_button("open", tr("Открыть", "Open"), style="tool")
        start.clicked.connect(launch)
        line.addWidget(start)
        chevron = QLabel()
        chevron.setPixmap(icon("chevron", C["text3"]).pixmap(px(16), px(16)))
        line.addWidget(chevron)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.open_card()
        super().mouseReleaseEvent(event)


class Window(Frameless, QWidget):
    language_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("window")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.make_frameless()
        self.setWindowTitle(product.NAME)
        self.resize(px(960), px(700))
        self.setMinimumSize(560, 460)
        self.data = {}
        self.privacy_worker = None
        self.setting_up = False
        self.updating = False
        self.page_index = 0
        self.content = None
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        for keys, step in ((("Ctrl+=", "Ctrl++", "Ctrl+Shift+="), 1), (("Ctrl+-",), -1), (("Ctrl+0",), 0)):
            for key in keys:
                QShortcut(QKeySequence(key), self, activated=lambda step=step: self.zoom(step))
        self.build()
        self.snapshot = Snapshot(self)
        self.snapshot.ready.connect(self.apply_snapshot)
        self.snapshot.start()
        QTimer.singleShot(3000, lambda: run_task(self, site_icons.installed_programs, lambda *_: None))

    # ------------------------------------------------------------ building

    def build(self):
        """Create the whole interface; called again in place for a new theme, language or scale."""
        old = self.content
        self.shown = None
        self.controls = {}
        self.client_keys = None
        self.neighbor_signature = None
        self.rule_names = None
        self.page_boxes = []
        self.tags = []
        self.shown_ids = []
        self.server_widgets = {}
        self.held_order = None
        self.server_limit = PAGE
        self.more_button = None
        self.content = QWidget()
        root = QHBoxLayout(self.content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.sidebar = QWidget(objectName="sidebar")
        self.sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(px(14), px(20), px(14), px(16))
        side.setSpacing(px(4))
        header = QWidget()
        head = QHBoxLayout(header)
        head.setContentsMargins(px(8), px(2), px(6), px(26))
        head.setSpacing(px(12))
        head.addWidget(Logo(px(34)))
        self.names = QWidget()
        names = QVBoxLayout(self.names)
        names.setContentsMargins(0, 0, 0, 0)
        names.setSpacing(px(2))
        title = label(product.NAME, "appName")
        title.setToolTip(f"{product.NAME} {product.VERSION}")
        names.addWidget(title)
        self.pill = Dot()
        names.addWidget(self.pill)
        head.addWidget(self.names, 1)
        side.addWidget(header)
        self.nav = []
        group = QButtonGroup(self.content)
        self.finder = SearchField(tr("Найти настройку", "Find a setting"))
        self.finder.setMinimumHeight(px(30))
        self.finder_panel = None
        self.finder.textEdited.connect(self.find_setting)
        side.addWidget(self.finder)
        side.addSpacing(px(6))
        for index, (symbol, ru, en) in enumerate(NAV):
            button = self.nav_button(symbol, tr(ru, en))
            button.setCheckable(True)
            group.addButton(button)
            button.clicked.connect(lambda _checked=False, index=index: self.select_page(index))
            side.addWidget(button)
            self.nav.append(button)
        side.addStretch()
        self.tools = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.tools.setSpacing(px(2))
        self.language_button = QPushButton(tr("RU", "EN"), objectName="lang")
        self.language_button.setToolTip(tr("Switch to English", "Переключить на русский"))
        self.language_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.language_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.language_button.clicked.connect(self.switch_language)
        self.theme_button = self.tool_button("sun" if C["name"] == "dark" else "moon",
                                             tr("Светлая тема", "Light theme") if C["name"] == "dark"
                                             else tr("Тёмная тема", "Dark theme"))
        self.theme_button.clicked.connect(self.switch_theme)
        self.diagnose = self.tool_button("activity", tr("Диагностика", "Diagnostics"))
        self.diagnose.clicked.connect(self.check_connection)
        self.help_button = self.tool_button("help", tr("Гайд", "Guide"))
        self.help_button.clicked.connect(self.start_guide)
        for button in (self.language_button, self.theme_button, self.diagnose, self.help_button):
            self.tools.addWidget(button)
        self.tools.addStretch()
        side.addLayout(self.tools)
        root.addWidget(self.sidebar)

        main = QWidget()
        column = QVBoxLayout(main)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        topbar = QWidget()
        topbar.setFixedHeight(px(40))
        top = QHBoxLayout(topbar)
        top.setContentsMargins(px(18), 0, 0, 0)
        top.addStretch()
        self.window_controls = WindowControls(self, height=px(40))
        self.window_controls.sync()
        top.addWidget(self.window_controls, 0, Qt.AlignmentFlag.AlignTop)
        column.addWidget(topbar)

        # A Notion callout in the same column as the page below it, so both edges line up.
        self.banner = QWidget()
        holder = QHBoxLayout(self.banner)
        holder.setContentsMargins(0, 0, 0, 0)
        lane = QWidget()
        lane.setMaximumWidth(px(980))
        holder.addWidget(lane)
        self.banner_holder = QHBoxLayout(lane)
        callout = QFrame(objectName="callout")
        banner_row = QHBoxLayout(callout)
        banner_row.setContentsMargins(px(14), px(10), px(6), px(10))
        banner_row.setSpacing(px(12))
        mark = QLabel()
        mark.setPixmap(icon("network", C["text2"]).pixmap(px(20), px(20)))
        banner_row.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
        self.banner_text = wrapped("", "bannerText")
        banner_row.addWidget(self.banner_text, 1)
        banner_open = QPushButton(tr("Посмотреть", "Review"), objectName="quiet")
        banner_open.setCursor(Qt.CursorShape.PointingHandCursor)
        banner_open.clicked.connect(self.review_neighbors)
        banner_row.addWidget(banner_open, 0, Qt.AlignmentFlag.AlignVCenter)
        banner_close = icon_button("close", tr("Скрыть", "Dismiss"))
        banner_close.clicked.connect(self.dismiss_neighbors)
        banner_row.addWidget(banner_close, 0, Qt.AlignmentFlag.AlignVCenter)
        self.banner_holder.addWidget(callout)
        self.banner.hide()
        column.addWidget(self.banner)

        self.pages = FadeStack()
        for builder in (self.overview_page, self.servers_page, self.rules_page, self.protection_page):
            page = QWidget(objectName="page")
            builder(page)
            self.pages.addWidget(page)
        column.addWidget(self.pages, 1)
        self.footer = wrapped("", "desc")
        self.footer.setMaximumWidth(px(960))
        self.footer_holder = QHBoxLayout()
        self.footer_holder.addStretch(1)
        self.footer_holder.addWidget(self.footer, 100)
        self.footer_holder.addStretch(1)
        column.addLayout(self.footer_holder)
        root.addWidget(main, 1)
        self.drag_areas = [topbar, header]
        self.layout().addWidget(self.content)
        if old is not None:
            old.hide()
            old.deleteLater()
        self.pages.setCurrentIndex(self.page_index)
        self.select_page(self.page_index)
        self.refresh_rules()
        self.refresh_cleanup()
        if self.data:
            self.apply_snapshot(self.data)
        self.adapt()

    def nav_button(self, symbol, text):
        button = QPushButton(icon(symbol), "  " + text, objectName="nav")
        button.label = text
        button.setIconSize(QSize(px(20), px(20)))
        button.setFixedHeight(px(40))
        button.setToolTip(text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    def tool_button(self, symbol, tooltip):
        button = QPushButton(icon(symbol), "", objectName="tool")
        button.setIconSize(QSize(px(19), px(19)))
        button.setFixedSize(px(36), px(36))
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    def adapt(self):
        """Fit the layout to the window: a slim icon sidebar and tighter margins when it is narrow."""
        if self.content is None:
            return
        width = self.width()
        compact, narrow = width < px(880), width < px(700)
        self.sidebar.setFixedWidth(px(72) if compact else px(250))
        self.names.setVisible(not compact)
        for button in self.nav:
            button.setText("" if compact else "  " + button.label)
        self.tools.setDirection(QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight)
        margin = px(20) if narrow else px(36) if compact else px(56)
        for box in self.page_boxes:
            box.setContentsMargins(margin, px(6), margin, px(16))
        # the page below keeps room for its scroll bar on the right
        self.banner_holder.setContentsMargins(margin, px(6), margin + px(8), px(4))
        self.footer.setContentsMargins(margin, 0, margin, px(10))
        self.finder.setVisible(not narrow)
        for tag in self.tags:
            try:
                tag.setVisible(not narrow)
            except RuntimeError:
                pass
        self.overview.set_columns(1 if compact else 2)
        self.search.setMinimumWidth(px(110))
        self.search.setMaximumWidth(px(150) if narrow else px(210))
        self.count.setVisible(not narrow)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.adapt()

    def zoom(self, step):
        if self.busy():
            return
        before = SCALE[0]
        set_scale(1.0 if step == 0 else SCALE[0] + .1 * step)
        if SCALE[0] == before:
            return
        save_appearance(scale=SCALE[0])
        apply_theme(QApplication.instance())
        self.build()

    def find_setting(self, text):
        """Notion-style quick find: a card of matching settings under the search field."""
        import finder
        if self.finder_panel is None or self.finder_panel.field is not self.finder:
            if self.finder_panel is not None:
                self.finder_panel.deleteLater()
            self.finder_panel = finder.Finder(self, self.finder, self.pages,
                                              [tr(ru, en) for _symbol, ru, en in NAV], self.jump_to_setting)
        self.finder_panel.search(text)

    def jump_to_setting(self, page_index, item):
        self.select_page(page_index)
        parent = item.parentWidget()
        while parent is not None and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        if parent is not None:
            QTimer.singleShot(250, lambda: parent.ensureWidgetVisible(item, px(40), px(160)))
        old = item.styleSheet()
        item.setStyleSheet(f"color: {C['blue']};")
        QTimer.singleShot(1800, lambda: item.setStyleSheet(old))

    def select_page(self, index):
        self.page_index = index
        self.nav[index].setChecked(True)
        self.pages.show_page(index)

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_native", False):
            self._native = True
            self.native_setup()

    def nativeEvent(self, event_type, message):
        result = self.frameless_event(event_type, message)
        return result if result is not None else super().nativeEvent(event_type, message)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self.content is not None:
            self.window_controls.sync()
        if event.type() == QEvent.Type.ActivationChange and getattr(self, "snapshot", None) is not None:
            self.snapshot.active = self.isActiveWindow() and not self.isMinimized()
            if self.snapshot.active:
                self.snapshot.refresh()

    def page_frame(self, page, title, subtitle="", *, scroll=False):
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        content = QWidget(objectName="list")
        centered = QHBoxLayout(content)
        centered.setContentsMargins(0, 0, 0, 0)
        inner = QWidget(objectName="list")
        inner.setMaximumWidth(px(980))
        centered.addWidget(inner)
        box = QVBoxLayout(inner)
        box.setSpacing(px(6))
        self.page_boxes.append(box)
        box.addWidget(label(title, "pageTitle"))
        sub = wrapped(subtitle, "pageSub")
        if not subtitle:
            sub.hide()
        box.addWidget(sub)
        box.addSpacing(px(18))
        if scroll:
            area = QScrollArea(widgetResizable=True)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            area.setWidget(content)
            outer.addWidget(area)
        else:
            outer.addWidget(content)
        return box, sub

    # ------------------------------------------------------------ pages

    def overview_page(self, page):
        import overview
        box, _ = self.page_frame(page, tr("Обзор", "Overview"), scroll=True)
        self.overview = overview.Overview()
        self.overview.fix.connect(self.apply_fix)
        self.overview.check.connect(self.check_leaks)
        box.addWidget(self.overview)

    def servers_page(self, page):
        box, self.subtitle = self.page_frame(page, tr("Серверы", "Servers"), " ")
        row = QHBoxLayout()
        row.setSpacing(px(4))
        self.client_box = Select()
        self.client_box.setToolTip(tr("Программа, через которую работает VPN", "The app that runs your VPN"))
        self.client_box.activated.connect(self.choose_client)
        row.addWidget(self.client_box)
        self.group_box = Select()
        self.group_box.setToolTip(tr("Группа серверов в программе", "Server group in the client"))
        self.group_box.activated.connect(self.choose_group)
        row.addWidget(self.group_box)
        self.key_button = icon_button("key", tr("Ключ Clash API", "Clash API key"), tr("Ключ", "Key"), style="quiet")
        self.key_button.clicked.connect(self.enter_secret)
        row.addWidget(self.key_button)
        row.addStretch()
        self.count = label("", "desc")
        self.count.setToolTip(tr("Отмечено / всего серверов", "Selected / total servers"))
        row.addWidget(self.count)
        row.addSpacing(px(6))
        self.sort_box = Select()
        self.sort_box.setToolTip(tr("Сортировка", "Sort"))
        for title, key in ((tr("Отмеченные", "Ticked"), "ticked"), (tr("Задержка", "Latency"), "delay"),
                           (tr("Имя", "Name"), "name"), (tr("Как в клиенте", "Client order"), "client")):
            self.sort_box.addItem(icon("sort"), title, key)
        self.sort_box.setCurrentIndex(max(0, self.sort_box.findData(clients.preferences().get("sort", "ticked"))))
        self.sort_box.activated.connect(self.choose_sort)
        row.addWidget(self.sort_box)
        self.search = SearchField(tr("Поиск", "Search"))
        self.search_wait = QTimer(self.search, singleShot=True, interval=140)
        self.search_wait.timeout.connect(lambda: (self.reset_list(), self.render_servers()))
        self.search.textChanged.connect(self.search_wait.start)
        row.addWidget(self.search)
        box.addLayout(row)
        self.category_bar = QWidget()
        self.categories = QHBoxLayout(self.category_bar)
        self.categories.setContentsMargins(px(2), px(6), 0, 0)
        self.categories.setSpacing(px(18))
        self.category_bar.hide()
        box.addWidget(self.category_bar)
        box.addSpacing(px(6))
        scroll = QScrollArea(widgetResizable=True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.server_scroll = scroll
        listing = QWidget(objectName="list")
        self.rows = QVBoxLayout(listing)
        self.rows.setContentsMargins(0, 0, px(6), 0)
        self.rows.setSpacing(px(2))
        scroll.setWidget(listing)
        box.addWidget(scroll, 1)

    def rules_page(self, page):
        box, _ = self.page_frame(page, tr("Правила", "Rules"))
        head = QHBoxLayout()
        head.setSpacing(px(6))
        add_site = icon_button("plus", tr("Добавить сайт", "Add site"), tr("Сайт", "Site"), style="primary",
                               color="#ffffff")
        add_site.clicked.connect(lambda: self.configure_rule("site"))
        add_app = icon_button("app", tr("Добавить приложение", "Add app"), tr("Приложение", "App"), style="action")
        add_app.clicked.connect(lambda: self.configure_rule("app"))
        head.addWidget(add_site)
        head.addWidget(add_app)
        head.addStretch()
        protect = QPushButton(tr("Защита загрузок", "Protect downloads"), objectName="quiet")
        protect.setToolTip(tr("Не переключать сервер, пока работают эти программы",
                              "Keep the server while these apps run"))
        protect.clicked.connect(self.edit_protected_apps)
        head.addWidget(protect)
        box.addLayout(head)
        box.addSpacing(px(10))
        scroll = QScrollArea(widgetResizable=True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        listing = QWidget(objectName="list")
        self.rule_rows = QVBoxLayout(listing)
        self.rule_rows.setContentsMargins(0, 0, px(6), 0)
        self.rule_rows.setSpacing(px(2))
        scroll.setWidget(listing)
        box.addWidget(scroll, 1)
        router = QHBoxLayout()
        router.setContentsMargins(px(2), px(6), 0, 0)
        self.router_note = wrapped("", "desc")
        router.addWidget(self.router_note, 1)
        self.router_button = QPushButton(tr("Изменить", "Change"), objectName="quiet")
        self.router_button.clicked.connect(self.offer_link_router)
        router.addWidget(self.router_button)
        box.addLayout(router)
        self.show_router()

    def protection_page(self, page):
        box, _ = self.page_frame(page, tr("Защита", "Protection"), scroll=True)
        box.addWidget(label(tr("Строгий режим", "Strict mode"), "section"))
        self.strict_toggle = Switch()
        self.strict_toggle.clicked.connect(self.toggle_strict)
        box.addWidget(set_row(tr("Строгий режим", "Strict mode"), tr(
            "Сайты и приложения из правил работают только через свой сервер. Если VPN отвалится, они просто "
            "перестанут грузиться.",
            "Rule sites and apps only work through their server. If the VPN drops they simply stop loading."),
            self.strict_toggle))
        self.strict_state = wrapped("", "active")
        self.strict_state.setContentsMargins(2, 0, 0, 4)
        box.addWidget(self.strict_state)
        self.kill_all = Switch()
        self.kill_all.clicked.connect(lambda checked: self.store_strict(kill_all=bool(checked)))
        box.addWidget(set_row(tr("Без VPN — без интернета", "No VPN, no internet"),
                              tr("Пока VPN не на связи, интернет закрыт для всех программ",
                                 "While the VPN is down, every app is offline"), self.kill_all))
        self.firewall_button = QPushButton(tr("Применить", "Apply"), objectName="primary")
        self.firewall_button.clicked.connect(lambda: self.sync_firewall(prompt=True))
        self.firewall_button.hide()
        self.firewall_row = set_row(tr("Брандмауэр", "Firewall"), "", self.firewall_button)
        box.addWidget(self.firewall_row)
        box.addSpacing(px(22))

        box.addWidget(label(tr("Анонимность", "Privacy"), "section"))
        check = QPushButton(tr("Проверить утечки", "Check for leaks"), objectName="primary")
        check.clicked.connect(self.check_leaks)
        self.leak_button = check
        box.addWidget(set_row(tr("Что видят сайты", "What sites see"), tr(
            "Страна VPN, часовой пояс, WebRTC, QUIC, IPv6 и DNS: всё, по чему можно узнать настоящий адрес",
            "VPN country, time zone, WebRTC, QUIC, IPv6 and DNS: everything that can reveal your real address"),
            check))
        guarded = privacy_guard.settings()
        self.guard_toggle = Switch()
        self.guard_toggle.setChecked(guarded["browser_guard"])
        self.guard_toggle.clicked.connect(self.toggle_guard)
        box.addWidget(set_row(tr("Защита браузеров", "Browser protection"), tr(
            "WebRTC и HTTP/3 только через VPN, чтобы сайт не узнал настоящий адрес. Браузер напишет, что им "
            "«управляет организация», а звонки в браузере могут работать хуже. Opera не поддерживается",
            "WebRTC and HTTP/3 only through the VPN, so a site can't learn your real address. The browser will "
            "say it is “managed by your organization”, and calls in the browser may work worse. Opera is not "
            "supported"), self.guard_toggle))
        self.strict_browsers = Switch()
        self.strict_browsers.setChecked(guarded["browser_strict"])
        self.strict_browsers.clicked.connect(self.toggle_browser_strict)
        box.addWidget(set_row(tr("Меньше слежки в браузерах", "Less tracking in browsers"), tr(
            "Сторонние cookies, предзагрузка страниц, подсказки поиска, Privacy Sandbox и отправка статистики "
            "выключены. Некоторые входы через чужие сайты могут перестать работать",
            "Third-party cookies, page preloading, search suggestions, Privacy Sandbox and usage reports are off. "
            "Some sign-ins through other sites may stop working"), self.strict_browsers))
        self.windows_toggle = Switch()
        self.windows_toggle.setChecked(guarded["windows_privacy"])
        self.windows_toggle.clicked.connect(self.toggle_windows_privacy)
        box.addWidget(set_row(tr("Приватность Windows", "Windows privacy"), tr(
            "Выключает рекламный ID, скрывает от сайтов список языков системы и закрывает программам доступ к "
            "местоположению. Если выключить, всё вернётся как было",
            "Turns off the advertising ID, hides the system language list from sites and closes location to "
            "apps. Turning it off puts everything back"), self.windows_toggle))
        self.tracker_toggle = Switch()
        self.tracker_toggle.setChecked(guarded["block_trackers"])
        self.tracker_toggle.clicked.connect(lambda on: self.store_privacy(block_trackers=bool(on)))
        box.addWidget(set_row(tr("Блокировать трекеры", "Block trackers"), tr(
            "Рекламные и следящие сервисы (Google Analytics, Яндекс Метрика, пиксели соцсетей) не загрузятся. "
            "Работает в строгом режиме",
            "Ad and tracking services (Google Analytics, Yandex Metrica, social pixels) won't load. Works in "
            "strict mode"), self.tracker_toggle))
        self.links_toggle = Switch()
        self.links_toggle.setChecked(guarded["clean_links"])
        self.links_toggle.clicked.connect(lambda on: self.store_privacy(clean_links=bool(on)))
        box.addWidget(set_row(tr("Чистые ссылки", "Clean links"), tr(
            "Из ссылок, которые Яйцегейт открывает из Telegram и других программ, убираются метки слежки: "
            "utm, fbclid, gclid, si у YouTube",
            "Links Yaytsegate opens from Telegram and other apps lose their tracking tags: utm, fbclid, gclid, "
            "YouTube's si"), self.links_toggle))
        erase = QPushButton(tr("Стереть", "Erase"), objectName="quiet")
        erase.clicked.connect(self.erase_traces)
        box.addWidget(set_row(tr("Следы Яйцегейта", "Yaytsegate's traces"), tr(
            "Значки и профили удалённых сайтов, результаты проверок и отчёты. Правила и настройки останутся",
            "Logos and profiles of deleted sites, check results and reports. Rules and settings stay"), erase))
        box.addSpacing(px(22))

        box.addWidget(label(tr("Браузеры", "Browsers"), "section"))
        import browser_ui
        self.browser_panel = browser_ui.TierPanel(self, known_browsers())
        self.browser_panel.changed.connect(lambda: self.snapshot.refresh())
        self.private_pick = self.browser_panel
        box.addWidget(self.browser_panel)
        box.addSpacing(px(16))

        box.addWidget(label(tr("Перед отправкой", "Before sharing"), "section"))
        import guide
        self.photo_button = QPushButton(tr("Выбрать фото", "Pick photos"), objectName="quiet")
        self.photo_button.clicked.connect(lambda: guide.clean_photos(self))
        box.addWidget(set_row(tr("Фото без скрытых данных", "Photos without hidden data"), tr(
            "Убирает место съёмки, модель камеры и дату", "Removes the place, camera model and date"),
            self.photo_button))
        text_button = QPushButton(tr("Открыть", "Open"), objectName="quiet")
        text_button.clicked.connect(lambda: guide.text_tool(self))
        box.addWidget(set_row(tr("Текст без личного", "Text without personal details"), tr(
            "Прячет телефоны, почту и номера карт перед публикацией",
            "Hides phones, e-mail and card numbers before posting"), text_button))
        box.addSpacing(px(16))

        box.addWidget(label(tr("Очистка браузеров", "Browser cleanup"), "section"))
        self.default_cookies = self.action_box("cookies")
        self.default_cache = self.action_box("cache")
        for combo, kind in ((self.default_cookies, "cookies"), (self.default_cache, "cache")):
            combo.activated.connect(lambda _index, kind=kind: self.store_default(kind))
        box.addWidget(set_row(tr("Cookies остальных сайтов", "Cookies of other sites"),
                              tr("При очистке. У сайтов из правил — свои настройки в их карточке",
                                 "When cleaning. Rule sites have their own setting in their card"),
                              self.default_cookies))
        box.addWidget(set_row(tr("Кэш остальных сайтов", "Cache of other sites"),
                              tr("Картинки и файлы, которые браузер сохранил", "Images and files the browser stored"),
                              self.default_cache))
        self.site_rows = QVBoxLayout()
        self.site_rows.setSpacing(0)
        box.addLayout(self.site_rows)
        add = QHBoxLayout()
        add.setContentsMargins(0, px(6), 0, 0)
        self.domain = QLineEdit(placeholderText=tr("Ещё сайт со своими правилами, например mail.google.com",
                                                   "Another site with its own rule, e.g. mail.google.com"))
        self.domain.returnPressed.connect(self.add_site_rule)
        add.addWidget(self.domain, 1)
        add_button = icon_button("plus", tr("Добавить сайт", "Add site"), tr("Добавить", "Add"), style="action")
        add_button.clicked.connect(self.add_site_rule)
        add.addWidget(add_button)
        box.addLayout(add)
        actions = QHBoxLayout()
        actions.setContentsMargins(0, px(12), 0, 0)
        self.clear_cookies_button = icon_button("cookie", tr("Очистить cookies", "Clear cookies"),
                                                tr("Очистить cookies", "Clear cookies"), style="action")
        self.clear_cookies_button.clicked.connect(self.begin_cleanup)
        self.clear_cache_button = icon_button("broom", tr("Очистить кэш", "Clear cache"),
                                              tr("Очистить кэш", "Clear cache"), style="action")
        self.clear_cache_button.clicked.connect(self.begin_cache)
        actions.addWidget(self.clear_cookies_button)
        actions.addWidget(self.clear_cache_button)
        actions.addStretch()
        box.addLayout(actions)
        self.progress_panel = QWidget(objectName="progressPanel")
        loading = QVBoxLayout(self.progress_panel)
        loading.setContentsMargins(0, px(6), 0, 0)
        loading.setSpacing(px(6))
        caption = QHBoxLayout()
        self.progress_label = wrapped("", "desc")
        self.progress_count = label("", "desc")
        caption.addWidget(self.progress_label, 1)
        caption.addWidget(self.progress_count)
        loading.addLayout(caption)
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_animation = QPropertyAnimation(self.progress_bar, b"value", self)
        self.progress_animation.setDuration(220)
        self.progress_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        loading.addWidget(self.progress_bar)
        self.progress_panel.hide()
        box.addWidget(self.progress_panel)
        box.addSpacing(px(22))

        box.addWidget(label(tr("Другие сетевые программы", "Other network apps"), "section"))
        self.scan_toggle = Switch()
        self.scan_toggle.clicked.connect(lambda checked: (neighbors.save(scan=bool(checked)), self.snapshot.refresh()))
        box.addWidget(set_row(tr("Находить автоматически", "Detect automatically"), tr(
            "«Не мешать» — их трафик идёт напрямую. «Работать поверх» — правила Яйцегейта главнее.",
            "“Leave alone” lets their traffic pass directly. “Take priority” makes Yaytsegate's rules win."),
            self.scan_toggle))
        self.neighbor_rows = QVBoxLayout()
        self.neighbor_rows.setSpacing(0)
        box.addLayout(self.neighbor_rows)
        box.addSpacing(px(22))
        box.addWidget(label(tr("Фоновая работа", "Background"), "section"))
        self.setup_button = QPushButton("", objectName="quiet")
        self.setup_button.clicked.connect(self.change_setup)
        self.autostart_row = set_row(tr("Работа в фоне", "Run in background"), "", self.setup_button)
        box.addWidget(self.autostart_row)
        self.client_start = Switch()
        self.client_start.clicked.connect(self.change_client_start)
        self.client_start_row = set_row(tr("Запускать VPN вместе с Windows", "Start the VPN with Windows"), "",
                                        self.client_start)
        self.client_start_row.hide()
        box.addWidget(self.client_start_row)
        box.addStretch()

    # ------------------------------------------------------------ snapshot    # ------------------------------------------------------------ snapshot

    def busy(self):
        return self.setting_up or bool(self.privacy_worker and self.privacy_worker.isRunning())

    def apply_snapshot(self, data):
        if "error" in data:
            self.footer.setText(data["error"])
            return
        if self.data and data.get("at", 0) < getattr(self, "choice_at", 0):
            # collected before the last click: keep what the user just ticked instead of flashing the old state
            data["approved"], data["priority"] = self.data.get("approved", set()), self.data.get("priority")
        self.data = data
        self.updating = True
        try:
            self.show_header(data)
            self.show_clients(data)
            self.render_servers()
            self.show_server_meta(data)
            names = tuple((row.id, row.name) for row in data.get("servers", []))
            if names != getattr(self, "rule_names", None):
                self.rule_names = names
                self.refresh_rules()
            self.show_protection(data)
            self.show_neighbors(data)
            self.show_client_start(data)
            self.show_router()
            if data.get("health") is not None:
                self.overview.show_items(data["health"])
                self.overview.show_findings(data.get("findings") or [])
                self.offer_protection(data["health"])
        finally:
            self.updating = False

    def show_header(self, data):
        client = data.get("client")
        status = data.get("status") or {}
        strict = data.get("strict") or {}
        names = {row.id: row.name for row in data.get("servers", [])}
        if client is None:
            self.subtitle.setText(data.get("client_error") or tr("Программа для VPN не найдена", "No VPN client found"))
        elif not client.running:
            self.subtitle.setText(f"{client.name} · " + tr("не запущен", "not running"))
        else:
            current = names.get(data.get("selected"), tr("сервер не выбран", "no server selected"))
            self.subtitle.setText(f"{client.name} · {current}")
        working = bool(status.get("mode") == "global")
        if strict.get("enabled") and working:
            text, color = tr("Строгая защита", "Strict protection"), C["green"]
        elif working:
            text, color = tr("Работает", "Running"), C["green"]
        elif data.get("installed"):
            text, color = tr("Запускается…", "Starting…"), C["orange"]
        else:
            text, color = tr("Не настроен", "Not set up"), C["text3"]
        self.pill.set_state(text, color)
        issue = status.get("issue") or data.get("client_error") or ""
        if self.privacy_worker and self.privacy_worker.isRunning():
            self.footer.setText(tr("Очистка данных…", "Cleaning data…"))
        else:
            self.footer.setText(issue)
        self.language_button.setEnabled(not self.busy())

    def show_clients(self, data):
        items = data.get("clients", [])
        current = data.get("client")
        keys = tuple((item.key, clients.backend(item).status()) for item in items)
        if keys != self.client_keys:
            self.client_keys = keys
            self.client_box.clear()
            for item in items:
                self.client_box.addItem(icon("server", C["green"] if item.running else C["text2"]),
                                        item.name, item.key)
            if not items:
                self.client_box.addItem(tr("Программы для VPN не найдены", "No VPN clients found"), None)
        if current is not None:
            self.client_box.setCurrentIndex(max(0, self.client_box.findData(current.key)))
        groups = data.get("groups") or []
        if [self.group_box.itemText(i) for i in range(self.group_box.count())] != groups:
            self.group_box.clear()
            self.group_box.addItems(groups)
        self.group_box.setVisible(len(groups) > 1)
        if data.get("group"):
            self.group_box.setCurrentText(data["group"])
        self.key_button.setVisible(isinstance(current, clients.Clash) and current.running and
                                   (current.info.locked or not current.info.controller))

    def show_server_meta(self, data):
        delay = data.get("delays", {})
        active = data.get("selected")
        for id, meta in self.controls.items():
            look = (id == active, delay.get(id))
            if getattr(meta, "look", None) == look:
                continue
            meta.look = look
            online = id == active
            meta.set_online(online)
            if online:
                meta.setText("")
                tip = tr("Активный сервер", "Active server")
            elif delay.get(id):
                meta.setText(f"{delay[id]} {tr('мс', 'ms')}")
                tip = tr("Задержка по последней проверке", "Latency from the last check")
            else:
                meta.setText("")
                tip = ""
            meta.setToolTip(tip)

    def show_protection(self, data):
        strict = data.get("strict") or {}
        status = (data.get("status") or {}).get("strict") or {}
        self.strict_toggle.setChecked(bool(strict.get("enabled")))
        self.kill_all.setChecked(bool(strict.get("kill_all")))
        self.kill_all.setEnabled(bool(strict.get("enabled")))
        if not strict.get("enabled"):
            self.strict_state.setText("")
            self.strict_state.hide()
        else:
            self.strict_state.show()
            if not status.get("enabled"):
                self.strict_state.setText(tr("Запускается вместе с фоновой задачей…", "Starting with the background task…"))
            elif status.get("yielded"):
                self.strict_state.setText(tr(f"Ждёт: системный прокси занят программой {status['yielded']}",
                                             f"Waiting: {status['yielded']} holds the system proxy"))
            else:
                counts = status.get("counts") or {}
                vpn = tr("VPN на связи", "VPN connected") if status.get("upstream") else tr("VPN выключен", "VPN is off")
                trackers = counts.get("trackers", 0)
                self.strict_state.setText(f"{vpn} · " + tr(f"заблокировано {counts.get('block', 0)}",
                                                          f"blocked {counts.get('block', 0)}") +
                                          (tr(f", из них трекеров {trackers}", f", {trackers} of them trackers")
                                           if trackers else ""))
        firewall_info = data.get("firewall")
        self.firewall_row.setVisible(bool(strict.get("enabled")))
        if not strict.get("enabled") or firewall_info is None:
            describe(self.firewall_row, tr("Брандмауэр закрывает приложениям из правил выход в интернет мимо VPN.",
                                           "The firewall stops rule apps from bypassing the VPN.")
                                        if strict.get("enabled") else "")
            self.firewall_button.hide()
        else:
            count, synced = firewall_info
            if synced:
                describe(self.firewall_row, tr(f"Защищено приложений: {count}", f"{count} apps protected"))
                self.firewall_button.hide()
            else:
                describe(self.firewall_row, tr("Правила брандмауэра нужно обновить.", "Firewall rules need an update."))
                self.firewall_button.show()
        installed = data.get("installed")
        describe(self.autostart_row,
            tr("Работает в фоне и запускается вместе с Windows.", "Runs in the background and starts with Windows.")
            if installed else tr("Фоновая работа не настроена.", "Background work is not set up."))
        self.setup_button.setText(tr("Отключить", "Turn off") if installed else tr("Настроить", "Set up"))
        look = "quiet" if installed else "primary"
        if self.setup_button.objectName() != look:
            self.setup_button.setObjectName(look)
            self.setup_button.style().unpolish(self.setup_button)
            self.setup_button.style().polish(self.setup_button)

    def show_client_start(self, data):
        client = data.get("client")
        exe = getattr(getattr(client, "info", None), "exe", None)
        self.client_start_row.setVisible(bool(exe))
        if not exe:
            return
        self.client_start_row.findChild(QLabel, "setLabel").setText(
            tr(f"Запускать {client.name} вместе с Windows", f"Start {client.name} with Windows"))
        on = bool(data.get("client_start"))
        if self.client_start.isChecked() != on:
            self.client_start.setChecked(on)
        describe(self.client_start_row, tr(
            f"VPN будет работать сразу после входа в Windows, Яйцегейт подхватит его сам.",
            f"The VPN runs right after you sign in to Windows, and Yaytsegate picks it up by itself."))

    def change_client_start(self, checked):
        client = self.data.get("client")
        exe = getattr(getattr(client, "info", None), "exe", None)
        try:
            client_autostart.set_enabled(exe, bool(checked))
        except OSError as error:
            self.client_start.setChecked(not checked)
            alert(self, product.NAME, str(error))
            return
        self.data["client_start"] = bool(checked)
        self.snapshot.refresh()

    def show_neighbors(self, data):
        found = data.get("neighbors", [])
        scan = neighbors.scanning()
        self.scan_toggle.setChecked(scan)
        signature = (scan, tuple((item.key, item.running, neighbors.mode(item.key)) for item in found))
        if signature != self.neighbor_signature:
            self.neighbor_signature = signature
            while self.neighbor_rows.count():
                item = self.neighbor_rows.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            if not found:
                empty = wrapped(tr("Ничего не найдено.", "Nothing found.") if scan
                                else tr("Поиск выключен.", "Detection is off."), "desc")
                empty.setContentsMargins(2, 4, 0, 4)
                self.neighbor_rows.addWidget(empty)
            for item in found:
                row = QFrame(objectName="setRow")
                line = QHBoxLayout(row)
                line.setContentsMargins(4, 7, 4, 7)
                text = QVBoxLayout()
                text.setSpacing(1)
                text.addWidget(label(item.name, "serverName"))
                text.addWidget(label(item.describe(), "desc"))
                line.addLayout(text, 1)
                choice = Select()
                choice.addItem(tr("Не мешать", "Leave alone"), "coexist")
                choice.addItem(tr("Работать поверх", "Take priority"), "override")
                choice.setCurrentIndex(choice.findData(neighbors.mode(item.key)))
                choice.activated.connect(lambda _i, key=item.key, box=choice: (
                    neighbors.set_mode(key, box.currentData()), self.snapshot.refresh()))
                line.addWidget(choice)
                self.neighbor_rows.addWidget(row)
        fresh = neighbors.unseen(found)
        if fresh:
            names = ", ".join(item.name for item in fresh)
            self.banner_text.setText(tr(f"Найдено: {names}. Яйцегейт не будет мешать этим программам.",
                                        f"Found: {names}. Yaytsegate will leave these apps alone."))
            self.banner.show()
        else:
            self.banner.hide()

    def dismiss_neighbors(self):
        neighbors.mark_seen(self.data.get("neighbors", []))
        self.banner.hide()

    def review_neighbors(self):
        self.dismiss_neighbors()
        self.select_page(PROTECTION_PAGE)

    # ------------------------------------------------------------ servers

    def choose_client(self, index):
        key = self.client_box.itemData(index)
        if key:
            clients.save_preferences(client=key)
            self.shown = None
            self.reset_list()
            self.snapshot.refresh()

    def choose_sort(self, _index):
        try:
            clients.save_preferences(sort=self.sort_box.currentData())
        except OSError:
            pass
        self.reset_list()
        self.render_servers()

    def reset_list(self):
        """A new sort, search or tab starts from the top with the first page."""
        self.held_order = None
        self.server_limit = PAGE

    def ordered(self, rows, approved, priority):
        held = getattr(self, "held_order", None)
        if held:
            # Ticking a server keeps the list where it is; the order refreshes on the next sort or search.
            return sorted(rows, key=lambda row: held.get(row.id, len(held)))
        mode = self.sort_box.currentData()
        delays = self.data.get("delays", {})
        first = lambda row: (row.approval != priority, row.approval not in approved)
        if mode == "name":
            return sorted(rows, key=lambda row: row.name.casefold())
        if mode == "delay":
            return sorted(rows, key=lambda row: (not delays.get(row.id), delays.get(row.id) or 0, row.name.casefold()))
        if mode == "client":
            return list(rows)
        return sorted(rows, key=first)

    def choose_group(self, _index):
        client = self.data.get("client")
        if client is not None and self.group_box.currentText():
            clients.save_preferences(groups={client.key: self.group_box.currentText()})
            self.snapshot.refresh()

    def enter_secret(self):
        client = self.data.get("client")
        if client is None:
            return
        secret = ask_text(self, tr("Ключ Clash API", "Clash API key"),
                          tr(f"{client.name} защищён ключом. Его можно найти в настройках программы "
                             "(внешний контроллер, secret).",
                             f"{client.name} is protected by a key. Find it in its settings "
                             "(external controller, secret)."), "secret", secret=True)
        if secret is not None:
            clients.save_preferences(secrets={client.key: secret})
            self.snapshot.refresh()

    def update_profile(self, row, selected, *, priority=False):
        approved, first = automatic.preferences()
        approved = set(approved)
        if priority:
            first = row.approval if selected else None
        elif selected:
            approved = {item for item in approved if item[0] != row.id}
            approved.add(row.approval)
        else:
            approved.discard(row.approval)
            if first == row.approval:
                first = None
        try:
            save(approved, first)
        except OSError:
            alert(self, product.NAME, tr("Не удалось сохранить выбор.", "Could not save your selection."))
        self.data["approved"], self.data["priority"] = approved, first
        self.choice_at = time.monotonic()
        if not getattr(self, "held_order", None):
            self.held_order = {item: index for index, item in enumerate(self.shown_ids)}
        self.mark_servers()  # the background task reads the choice from disk; no heavy refresh needed

    def mark_servers(self):
        """Show the new choice on the rows already on screen: no rebuild, so a tick is instant."""
        approved = self.data.get("approved", set())
        priority = self.data.get("priority")
        catalog_rows = self.data.get("servers", [])
        for row, check, star in self.server_widgets.values():
            checked, first = row.approval in approved, row.approval == priority
            for widget, value in ((check, checked), (star, first)):
                if widget.isChecked() != value:
                    widget.blockSignals(True)
                    widget.setChecked(value)
                    widget.blockSignals(False)
            star.setEnabled(checked)
            self.paint_star(star, first)
        self.count.setText(f"{sum(row.approval in approved for row in catalog_rows)} / {len(catalog_rows)}")
        self.shown = self.server_signature(self.render_categories(catalog_rows))

    @staticmethod
    def paint_star(star, first):
        if getattr(star, "first", None) == first:
            return
        star.first = first
        star.setIcon(icon("star", C.get("yellow", WARM), filled=True) if first else icon("star"))
        tip = tr("Убрать приоритет", "Remove priority") if first else tr("Сделать сервером по умолчанию",
                                                                         "Make default")
        star.setToolTip(tip)
        star.setAccessibleName(tip)

    def server_signature(self, category):
        catalog_rows = self.data.get("servers", [])
        client = self.data.get("client")
        return (tuple(catalog_rows), frozenset(self.data.get("approved", set())), self.data.get("priority"),
                self.search.text().strip().casefold(), category, client and client.key, client and client.running,
                self.sort_box.currentData(), self.server_limit,
                tuple(sorted(self.data.get("delays", {}).items())) if self.sort_box.currentData() == "delay" else ())

    def render_servers(self):
        catalog_rows = self.data.get("servers", [])
        approved = self.data.get("approved", set())
        priority = self.data.get("priority")
        query = self.search.text().strip().casefold()
        client = self.data.get("client")
        category = self.render_categories(catalog_rows)
        signature = self.server_signature(category)
        if signature == self.shown:
            return
        if (self.shown and signature[0] == self.shown[0] and signature[3:] == self.shown[3:] and
                (self.held_order or self.sort_box.currentData() != "ticked")):
            self.mark_servers()  # only ticks or the star changed: the rows stay, so does the scroll position
            return
        self.shown = signature
        bar = self.server_scroll.verticalScrollBar()
        position = bar.value()
        while self.rows.count():
            item = self.rows.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self.controls.clear()
        self.server_widgets = {}
        self.shown_ids = []
        self.tags = []
        self.count.setText(f"{sum(row.approval in approved for row in catalog_rows)} / {len(catalog_rows)}")
        shown = [row for row in self.ordered(catalog_rows, approved, priority)
                 if (not category or row.group == category) and
                 (not query or query in f"{row.name} {row.address} {row.port} {row.group}".casefold())]
        self.shown_ids = [row.id for row in shown]
        self.render_job = getattr(self, "render_job", 0) + 1
        self.more_button = None
        self.server_all = shown
        self.flag_column = any(split_flag(row.name)[0] for row in shown)
        if not shown:
            self.server_empty(client, query)
            return
        self.server_batch(self.render_job, shown[:self.server_limit], 0, position)

    def show_more(self):
        """Add the next page under the rows already there."""
        button, self.more_button = self.more_button, None
        if button is not None:
            self.rows.removeWidget(button)
            button.deleteLater()
        start = len(self.server_widgets)
        self.server_limit = start + PAGE
        self.shown = self.server_signature(self.render_categories(self.data.get("servers", [])))
        self.server_batch(self.render_job, self.server_all[:self.server_limit], start, 0)

    def server_batch(self, job, shown, start, position):
        """Add the next rows; the first screenful at once, the rest a few at a time between other events."""
        if job != self.render_job:
            return
        try:
            self.rows.count()
        except RuntimeError:  # the window was rebuilt meanwhile
            return
        approved = self.data.get("approved", set())
        priority = self.data.get("priority")
        # the first batch reaches the saved scroll position, so the list does not jump
        first = 25 + position // max(1, px(46))
        end = min(len(shown), start + (first if start == 0 else 25))
        if start:
            self.rows.takeAt(self.rows.count() - 1)  # the stretch at the bottom
        for row in shown[start:end]:
            frame = QFrame(objectName="row")
            line = QHBoxLayout(frame)
            frame.setMinimumHeight(px(46))
            line.setContentsMargins(px(8), px(4), px(6), px(4))
            line.setSpacing(px(12))
            checked = row.approval in approved
            check = QCheckBox()
            check.setAccessibleName(tr(f"Использовать сервер {row.name}", f"Use server {row.name}"))
            check.setToolTip(tr("Использовать сервер", "Use server"))
            check.setChecked(checked)
            check.toggled.connect(lambda state, item=row: self.update_profile(item, state))
            line.addWidget(check)
            address = f"{row.address}:{row.port}" if row.port else row.address
            code, name = split_flag(row.name)
            if self.flag_column:
                flag = QLabel(code, objectName="flag")
                flag.setFixedWidth(px(22))
                line.addWidget(flag)
            line.addWidget(ServerName(name, f"{row.name}\n{address}".strip()), 1)
            endpoint = label(row.transport, "tag")
            endpoint.setToolTip(f"{row.address}:{row.port}" if row.port else row.address)
            column = QWidget()
            column.setFixedWidth(px(96))
            self.tags.append(column)
            holder = QHBoxLayout(column)
            holder.setContentsMargins(0, 0, 0, 0)
            if row.risk:
                weak = QLabel("!", objectName="risk")
                weak.setToolTip(row.risk)
                weak.setAccessibleName(row.risk)
                holder.addWidget(weak, 0, Qt.AlignmentFlag.AlignVCenter)
            holder.addWidget(endpoint, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            holder.addStretch()
            line.addWidget(column)
            meta = OnlineIndicator()
            meta.setFixedWidth(px(58))
            meta.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.controls[row.id] = meta
            line.addWidget(meta)
            first = row.approval == priority
            star = icon_button("star", tr("Убрать приоритет", "Remove priority") if first else
                               tr("Сделать сервером по умолчанию", "Make default"), style="priority")
            star.setIconSize(QSize(px(20), px(20)))
            star.setFixedSize(px(32), px(32))
            if first:
                star.setIcon(icon("star", C.get("yellow", WARM), filled=True))
            star.setCheckable(True)
            star.setChecked(first)
            star.setEnabled(checked)
            star.toggled.connect(lambda state, item=row: self.update_profile(item, state, priority=True))
            star.first = first
            line.addWidget(star)
            self.server_widgets[row.id] = (row, check, star)
            self.rows.addWidget(frame)
        rest = len(self.server_all) - len(self.server_widgets)
        if end == len(shown) and rest > 0:
            self.more_button = QPushButton(tr(f"Показать ещё {min(rest, PAGE)} из {rest}",
                                              f"Show {min(rest, PAGE)} more of {rest}"), objectName="more")
            self.more_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.more_button.clicked.connect(self.show_more)
            self.rows.addWidget(self.more_button)
        self.rows.addStretch()
        self.adapt()
        self.show_server_meta(self.data)
        if start == 0 and position:
            QTimer.singleShot(0, lambda: self.server_scroll.verticalScrollBar().setValue(position))
        if end < len(shown):
            QTimer.singleShot(0, lambda: self.server_batch(job, shown, end, position))

    def server_empty(self, client, query):
        if client is None:
            text = tr("Установи v2rayN, Hiddify или другой клиент с Clash API — Яйцегейт найдёт его сам.",
                      "Install v2rayN, Hiddify or another Clash API client — Yaytsegate will find it.")
        elif not client.running and isinstance(client, clients.Clash):
            text = tr(f"Запусти {client.name}, и здесь появятся его серверы.",
                      f"Start {client.name} and its servers will appear here.")
        elif query:
            text = tr("Ничего не найдено.", "Nothing found.")
        else:
            text = tr("Серверов пока нет.", "No servers yet.")
        empty = wrapped(text, "desc")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty.setContentsMargins(20, 40, 20, 40)
        self.rows.addWidget(empty)
        self.rows.addStretch()
        self.adapt()

    def render_categories(self, catalog_rows):
        """Subscriptions of the client as tabs; returns the selected group or "" for all."""
        groups = list(dict.fromkeys(row.group for row in catalog_rows if row.group))
        client = self.data.get("client")
        key = client.key if client else ""
        choice = (appearance().get("categories") or {}).get(key, "")
        if choice not in groups:
            choice = ""
        state = (tuple(groups), choice)
        if getattr(self, "category_state", None) != state or not self.categories.count():
            self.category_state = state
            while self.categories.count():
                item = self.categories.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            if len(groups) > 1:
                counts = {}
                for row in catalog_rows:
                    counts[row.group] = counts.get(row.group, 0) + 1
                for value, text in [("", tr("Все", "All"))] + [(group, group) for group in groups]:
                    amount = len(catalog_rows) if not value else counts.get(value, 0)
                    tab = QPushButton(f"{text}  {amount}", objectName="tab")
                    tab.setCheckable(True)
                    tab.setChecked(value == choice)
                    tab.setCursor(Qt.CursorShape.PointingHandCursor)
                    tab.clicked.connect(lambda _checked=False, value=value: self.choose_category(value))
                    self.categories.addWidget(tab)
                self.categories.addStretch()
            self.category_bar.setVisible(len(groups) > 1)
        return choice

    def choose_category(self, value):
        client = self.data.get("client")
        chosen = dict(appearance().get("categories") or {})
        chosen[client.key if client else ""] = value
        try:
            save_appearance(categories=chosen)
        except OSError:
            pass
        self.category_state = None
        self.reset_list()
        self.render_servers()

    # ------------------------------------------------------------ rules

    def refresh_rules(self, select=None):
        try:
            self.rules = routing_rules.load()
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.rules = []
            self.footer.setText(str(error))
        self.migrate_clean_before()
        names = {row.id: row.name for row in self.data.get("servers", [])}
        while self.rule_rows.count():
            item = self.rule_rows.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        sites = [rule for rule in self.rules if rule.kind == "site"]
        children, alone = {}, []
        for rule in self.rules:
            if rule.kind == "app":
                site = routing_rules.site_of(rule, sites)
                (children.setdefault(site.id, []) if site else alone).append(rule)
        ordered = []
        for site in sites:
            ordered.append((site, False))
            ordered += [(app, True) for app in children.get(site.id, [])]
        if alone:
            ordered.append((tr("Приложения", "Apps"), False))
            ordered += [(app, False) for app in alone]
        if sites:
            self.rule_rows.addWidget(label(tr("Сайты", "Sites"), "section"))
        for rule, nested in ordered:
            if isinstance(rule, str):
                heading = label(rule, "section")
                heading.setContentsMargins(0, px(14), 0, 0)
                self.rule_rows.addWidget(heading)
                continue
            route = (names.get(rule.profile, tr("сервер недоступен", "server unavailable")) if rule.profile
                     else tr("любой отмеченный сервер", "any ticked server"))
            details = [tr("приложение этого сайта", "this site's app")] if nested else []
            details.append(route)
            if rule.browser:
                details.append(browser_title(rule.browser))
            if rule.clean_before:
                details.append(tr("чистые cookies", "fresh cookies"))
            if rule.cache_days:
                details.append(cache_period(rule.cache_days).lower())
            self.rule_rows.addWidget(RuleRow(rule, self.rule_pixmap(rule, px(24 if nested else 30)), " · ".join(details),
                                             lambda rule=rule: self.configure_rule(rule.kind, rule),
                                             lambda rule=rule: launch_rule(rule.id), nested=nested))
        if not self.rules:
            hint = wrapped(tr("Пока пусто. Добавь сайт, например youtube.com, — он будет открываться через "
                              "выбранный сервер.", "Empty for now. Add a site such as youtube.com and it will "
                              "open through the server you pick."), "desc")
            hint.setContentsMargins(px(4), px(10), px(4), px(10))
            self.rule_rows.addWidget(hint)
        self.rule_rows.addStretch()

    def migrate_clean_before(self):
        """The old global "clean before opening" switch becomes a setting of every site."""
        try:
            if not global_mode.clean_before_web():
                return
            self.rules = [replace(rule, clean_before=True) if rule.kind == "site" else rule for rule in self.rules]
            routing_rules.save(self.rules)
            options = automatic.read_json(global_mode.OPTIONS)
            automatic.write_json(global_mode.OPTIONS, {**options, "clear_before_web": False})
        except (OSError, ValueError, AttributeError):
            pass

    def rule_pixmap(self, rule, size):
        if rule.kind == "app":
            if Path(rule.target).exists():
                return tile(site_icons.package_logo(rule.target) or QFileIconProvider().icon(QFileInfo(rule.target)),
                            size)
            return icon("app").pixmap(size, size)
        path = site_icons.cached(rule.target)
        if path:
            return tile(path, size)
        host = site_icons.host_of(rule.target)
        self.fetching = getattr(self, "fetching", set())
        if host and host not in self.fetching:
            self.fetching.add(host)

            def fetched(result, _error):
                if result:
                    self.refresh_rules()
                    self.refresh_cleanup()
            run_task(self, lambda: site_icons.fetch(rule.target), fetched)
        return icon("globe").pixmap(size, size)

    def show_router(self):
        active = link_router.active()
        state = (active, link_router.settings().get("fallback") if active else None)
        if state == getattr(self, "router_state", None):
            return
        self.router_state = state
        self.router_note.setVisible(active)
        self.router_button.setVisible(active)
        if active:
            self.router_note.setText(tr(f"Ссылки из любых программ открываются в браузере своего сайта, остальные — "
                                        f"в {browser_title(link_router.fallback() or '')}.",
                                        "Links from any app open in their site's browser, the rest in "
                                        f"{browser_title(link_router.fallback() or '')}."))

    def offer_link_router(self):
        found = known_browsers(0)
        if not found:
            alert(self, product.NAME, tr("Браузеры не найдены.", "No browsers were found."))
            return False
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(label(tr("Остальные сайты открывать в", "Open other sites in"), "detail"))
        picker = Select()
        for name, exe in found:
            picker.addItem(QIcon(tile(QFileIconProvider().icon(QFileInfo(exe)), 18)), name, exe)
        current = link_router.fallback() or link_router.system_default()
        if current and picker.findData(current) >= 0:
            picker.setCurrentIndex(picker.findData(current))
        column.addWidget(picker)
        if link_router.active():
            choice = show_dialog(self, tr("Браузеры", "Browsers"), tr("Браузер для остальных сайтов",
                                 "Browser for other sites"), "", extra=holder,
                                 actions=(("off", tr("Выключить", "Turn off")), ("yes", tr("Сохранить", "Save"))),
                                 default="yes")
            if choice == "off":
                link_router.unregister()
                try:
                    os.startfile("ms-settings:defaultapps")
                except OSError:
                    pass
                alert(self, tr("Браузеры", "Browsers"), tr(
                    "Выбери обычный браузер по умолчанию в открывшихся настройках Windows.",
                    "Pick your usual default browser in the Windows settings that opened."))
            elif choice == "yes":
                link_router.set_fallback(picker.currentData())
            self.show_router()
            return True
        if not confirm(self, tr("Браузеры", "Browsers"), tr("Открывать сайты в своих браузерах?",
                                                            "Open sites in their own browsers?"),
                       tr("Чтобы ссылки из Telegram, Discord и других программ открывались в браузере, который ты "
                          f"выбрал для сайта, {product.NAME} станет «браузером по умолчанию» и будет сразу "
                          "передавать каждую ссылку нужному браузеру. Windows откроет настройки — там нажми "
                          f"«Установить по умолчанию» у {product.NAME}.",
                          "So that links from Telegram, Discord and other apps open in the browser you picked for "
                          f"the site, {product.NAME} becomes the default browser and hands each link to the right "
                          f"one. Windows settings will open: press “Set default” for {product.NAME}."),
                       action=tr("Включить", "Turn on"), extra=holder):
            return False
        try:
            link_router.set_fallback(picker.currentData())
            link_router.register()
            link_router.open_default_apps()
        except OSError as error:
            alert(self, tr("Браузеры", "Browsers"), str(error))
        QTimer.singleShot(4000, self.show_router)
        return True

    def redraw_rules(self):
        QTimer.singleShot(0, self.refresh_rules)

    def persist_rules(self, candidate):
        try:
            routing_rules.save(candidate)
        except (ValueError, OSError) as error:
            diagnostics.log_error("rules", error)
            alert(self, tr("Правила", "Rules"), str(error))
            return False
        diagnostics.log("rules", f"saved: {sum(r.kind == 'site' for r in candidate)} sites, "
                                 f"{sum(r.kind == 'app' for r in candidate)} apps")
        self.refresh_rules()
        self.refresh_cleanup()
        if strict_gate.enabled():
            self.sync_firewall(prompt=False)
        return True

    def remove_rule(self, rule, parent=None):
        if not confirm(parent or self, tr("Правила", "Rules"), tr(f"Удалить «{rule.name}»?", f"Delete “{rule.name}”?"),
                       tr("Сайт снова будет открываться как обычно.", "It will open as usual again.") +
                       (tr(" Его отдельный профиль браузера тоже удалится.", " Its own browser profile is deleted too.")
                        if rule.isolated else "")
                       if rule.kind == "site" else tr("Приложение снова будет работать как обычно.",
                                                      "The app will work as usual again."),
                       action=tr("Удалить", "Delete"), danger=True):
            return False
        if not self.persist_rules([item for item in self.rules if item.id != rule.id]):
            return False
        if rule.kind == "site":
            domain = routing_rules.site_domain(rule.target)
            if not any(item.kind == "site" and routing_rules.site_domain(item.target) == domain for item in self.rules):
                self.change_site(domain, remove=True)
                forget_site(rule, self.rules)
        import site_profiles
        site_profiles.remove(rule.id)
        global_mode.forget_rules({item.id for item in self.rules})
        return True

    def configure_rule(self, kind, existing=None):
        entry = Dialog(self)
        entry.setWindowTitle(tr("Сайт", "Site") if kind == "site" else tr("Приложение", "App"))
        entry.setMinimumWidth(px(540))
        entry.resize(px(560), 0)
        form = entry.content()
        form.setContentsMargins(24, 2, 24, 20)
        form.setSpacing(8)
        form.addWidget(label(tr("Новый сайт", "New site") if kind == "site" and not existing else
                             tr("Новое приложение", "New app") if not existing else existing.name, "big"))
        form.addSpacing(4)
        target = QLineEdit(existing.target if existing else "",
                           placeholderText="youtube.com" if kind == "site" else
                           tr("Найди программу или вставь путь к .exe", "Find a program or paste an .exe path"))
        target.setClearButtonEnabled(True)
        path_line = QHBoxLayout()
        path_line.setSpacing(8)
        logo = QLabel()
        logo.setFixedSize(px(30), px(30))
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        path_line.addWidget(logo)
        path_line.addWidget(target, 1)
        form.addLayout(path_line)
        name = QLineEdit(existing.name if existing else "", placeholderText=tr("Название (необязательно)",
                                                                               "Name (optional)"))
        state = {"open": True, "asked": "", "named": bool(existing)}
        app_boxes = []
        known_apps = {os.path.normcase(rule.target) for rule in self.rules if rule.kind == "app"}

        def show_logo(source):
            if source:
                logo.setPixmap(tile(source, px(26)))
            else:
                logo.setPixmap(icon("globe" if kind == "site" else "app").pixmap(px(20), px(20)))

        def program_icon(exe):
            return QIcon(tile(site_icons.package_logo(exe) or QFileIconProvider().icon(QFileInfo(exe)), 20))

        show_logo(None)
        linked = QWidget()
        linked_box = QVBoxLayout(linked)
        linked_box.setContentsMargins(36, 2, 0, 2)
        linked_box.setSpacing(5)
        linked_title = wrapped(tr("Нашлись программы этого сайта. Отмеченные тоже пойдут через выбранный сервер:",
                                  "This site's apps were found. Ticked ones will use the same server too:"), "desc")
        linked_box.addWidget(linked_title)
        linked.hide()

        if kind == "site":
            form.addWidget(linked)

            def show_apps(text, apps):
                if not state["open"] or text != target.text().strip():
                    return
                for box in app_boxes:
                    box.deleteLater()
                app_boxes.clear()
                for app_name, exe in [(n, e) for n, e in apps if os.path.normcase(e) not in known_apps]:
                    box = QCheckBox(app_name)
                    box.setChecked(True)
                    box.setToolTip(exe)
                    box.exe = exe
                    box.setIcon(program_icon(exe))
                    linked_box.addWidget(box)
                    app_boxes.append(box)
                linked.setVisible(bool(app_boxes))
                entry.resize(entry.width(), entry.sizeHint().height())

            def look_up():
                text = target.text().strip()
                if not text or text == state["asked"]:
                    return
                state["asked"] = text
                try:
                    url = routing_rules.website(text)
                except ValueError:
                    return
                if site_icons.cached(url):
                    show_logo(site_icons.cached(url))
                else:
                    run_task(self, lambda: site_icons.quick_icon(url),
                             lambda path, _error: show_logo(path) if path and state["open"] and
                             text == target.text().strip() else None)

                def details():
                    page = site_icons.page(url)
                    return site_icons.fetch(url, page), site_icons.linked_apps(url, page), page

                def finished(result, _error):
                    if not result or not state["open"] or text != target.text().strip():
                        return
                    path, apps, page = result
                    if path:
                        show_logo(path)
                    if page and page.get("title") and len(page["title"]) <= 40:
                        state["title"] = page["title"]
                        name.setPlaceholderText(page["title"])
                    show_apps(text, apps)
                run_task(self, details, finished)

            pause = QTimer(entry, singleShot=True, interval=250)
            pause.timeout.connect(look_up)
            target.textChanged.connect(lambda _text: pause.start())
            if existing:
                show_logo(site_icons.cached(existing.target))
                state["asked"] = existing.target
        else:
            programs = QListWidget(objectName="pickList")
            programs.setIconSize(QSize(20, 20))
            programs.setFixedHeight(214)
            form.addWidget(programs)
            loading = QListWidgetItem(tr("Ищу программы на компьютере…", "Looking for programs…"))
            loading.setFlags(Qt.ItemFlag.NoItemFlags)
            programs.addItem(loading)
            browse = QPushButton(tr("Выбрать файл .exe…", "Choose an .exe file…"), objectName="quiet")

            def pick_file():
                path, _ = QFileDialog.getOpenFileName(entry, tr("Программа", "Program"), str(Path.home()),
                                                     tr("Приложения (*.exe)", "Applications (*.exe)"))
                if path:
                    target.setText(path)
            browse.clicked.connect(pick_file)

            def is_path(text):
                return "\\" in text or "/" in text or text.casefold().endswith(".exe")

            def filter_programs(text):
                key = site_icons.skeleton(text) if text and not is_path(text) else ""
                for index in range(programs.count()):
                    item = programs.item(index)
                    data = item.data(Qt.ItemDataRole.UserRole)
                    if data:
                        item.setHidden(bool(key) and key not in site_icons.skeleton(item.text()) and
                                       key not in site_icons.skeleton(Path(data).stem))
                if is_path(text) and Path(text).exists():
                    show_logo(program_icon(text))
                elif not text:
                    show_logo(None)

            def fill_programs(found, _error):
                if not state["open"]:
                    return
                programs.clear()
                for program, exe in found or []:
                    item = QListWidgetItem(program_icon(exe), program)
                    item.setToolTip(exe)
                    item.setData(Qt.ItemDataRole.UserRole, exe)
                    programs.addItem(item)
                if not programs.count():
                    empty = QListWidgetItem(tr("Программы не нашлись — выбери файл .exe.",
                                               "No programs found — choose an .exe file."))
                    empty.setFlags(Qt.ItemFlag.NoItemFlags)
                    programs.addItem(empty)
                filter_programs(target.text().strip())

            def choose_program(item):
                exe = item.data(Qt.ItemDataRole.UserRole)
                if not exe:
                    return
                target.blockSignals(True)
                target.setText(exe)
                target.blockSignals(False)
                show_logo(program_icon(exe))
                if not state["named"]:
                    name.setText(item.text())

            programs.itemClicked.connect(choose_program)
            target.textChanged.connect(lambda text: filter_programs(text.strip()))
            run_task(self, site_icons.installed_programs, fill_programs)
            if existing and Path(existing.target).exists():
                show_logo(program_icon(existing.target))
            form.addWidget(browse, 0, Qt.AlignmentFlag.AlignLeft)

        name.textEdited.connect(lambda _text: state.update(named=True))
        form.addSpacing(4)
        form.addWidget(name)

        grid = QGridLayout()
        grid.setHorizontalSpacing(px(14))
        grid.setVerticalSpacing(px(6))
        grid.setColumnStretch(1, 1)

        def prop(text, control, hint=""):
            row = grid.rowCount()
            caption = label(text, "prop")
            if hint:
                caption.setToolTip(hint)
            grid.addWidget(caption, row, 0, Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(control, row, 1)

        profile = Picker(tr("Сервер", "Server"), tr("Найти сервер", "Find a server"))
        profile.add(tr("Любой отмеченный сервер", "Any ticked server"), None, icon("server"))
        approved = self.data.get("approved", set())
        delays = self.data.get("delays", {})
        for row in sorted(self.data.get("servers", []), key=lambda row: (row.approval not in approved,
                                                                         row.name.casefold())):
            hint = f"{delays[row.id]} {tr('мс', 'ms')}" if delays.get(row.id) else ""
            profile.add(row.name, row.id, icon("server", C["green"] if row.approval in approved else None), hint)
        if existing and existing.profile and not profile.has(existing.profile):
            profile.add(tr("Сервер недоступен", "Server unavailable"), existing.profile)
        profile.set_data(existing.profile if existing else None)
        prop(tr("Сервер", "Server"), profile)
        browser = Picker(tr("Браузер", "Browser"), tr("Найти браузер", "Find a browser"))
        site_policy = None
        if kind == "site":
            browser.add(tr("Как обычно", "As usual"), None, icon("globe"))
            for browser_name, exe in known_browsers():
                browser.add(browser_name, exe, program_icon(exe))
            if existing and existing.browser and not browser.has(existing.browser):
                browser.add(Path(existing.browser).stem, existing.browser)
            browser.set_data(existing.browser if existing else None)
            prop(tr("Открывать в", "Open in"), browser,
                 tr("Ссылки на этот сайт из любых программ откроются в этом браузере",
                    "Links to this site from any app open in this browser"))
            domain = routing_rules.site_domain(existing.target) if existing else ""
            site_policy = self.policy.site(domain) if domain else None

        def switch_line(text, checked):
            switch = Switch()
            switch.setChecked(bool(checked))
            line = QHBoxLayout()
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(wrapped(text, "desc"), 1)
            line.addWidget(switch)
            holder = QWidget()
            holder.setLayout(line)
            grid.addWidget(holder, grid.rowCount(), 0, 1, 2)
            return switch

        privacy = label(tr("Анонимность", "Privacy"), "section")
        privacy.setContentsMargins(0, px(14), 0, 0)
        grid.addWidget(privacy, grid.rowCount(), 0, 1, 2)
        keep = switch_line(tr("Не менять сервер. С «любым сервером» остаётся на первом подобранном: для сайтов с "
                              "аккаунтом вход всегда из одной страны",
                              "Keep the server. With “any server” it stays on the first one picked, so an account "
                              "always signs in from one country"), existing and existing.keep_server)
        isolated = None
        if kind == "site":
            isolated = switch_line(tr("Отдельный профиль браузера: свои cookies и вход, трекеры не свяжут сайт с "
                                      "остальными. В Firefox ещё и скрывает часовой пояс и отпечаток браузера",
                                      "Own browser profile: separate cookies and sign-in, trackers can't link the "
                                      "site to the rest. In Firefox it also hides the time zone and fingerprint"),
                                   existing and existing.isolated)
            private_only = switch_line(tr("Только в приватном браузере. В обычном браузере сайт не откроется, "
                                          "чтобы его не связали с твоими аккаунтами",
                                          "Private browser only. The site won't open in an ordinary browser, so it "
                                          "can't be tied to your accounts"), existing and existing.private_only)
        cookies = cache = fresh = period = None   # cleanup fields appear once the site is saved
        if existing:
            import leak_check
            server = existing.profile or global_mode.pinned().get(existing.id) or self.data.get("selected")
            known = leak_check.known_exit(server) if server else None
            hours = leak_check.zone_mismatch(known.get("offset")) if known else 0
            if hours:
                warning = wrapped(tr(f"Часы компьютера отличаются от страны сервера ({known.get('country')}) на "
                                     f"{hours} ч. Открывай его через Яйцегейт: в Chromium-браузере сайт получит пояс страны VPN.",
                                     f"The computer's clock differs from the server's country ({known.get('country')}) "
                                     f"by {hours} h. Open it through Yaytsegate: in a Chromium browser the site gets the VPN country's zone."), "desc")
                warning.setStyleSheet(f"color: {C['orange']};")
                grid.addWidget(warning, grid.rowCount(), 0, 1, 2)
            cookies = self.action_box("cookies", "field")
            cookies.setCurrentIndex(cookies.findData(site_policy.cookies if site_policy else "keep"))
            cache = self.action_box("cache", "field")
            cache.setCurrentIndex(cache.findData(site_policy.cache if site_policy else "keep"))
            fresh = Switch()
            fresh.setChecked(bool(existing and existing.clean_before))
            period = Select("field")
            for days in routing_rules.CACHE_PERIODS:
                period.addItem(cache_period(days), days)
            period.setCurrentIndex(max(0, period.findData(existing.cache_days if existing else 0)))
            section = label(tr("Очистка", "Cleanup"), "section")
            section.setContentsMargins(0, px(14), 0, 0)
            grid.addWidget(section, grid.rowCount(), 0, 1, 2)
            prop(tr("Cookies", "Cookies"), cookies, tr("Что делать с cookies сайта, когда чистишь браузеры",
                                                      "What to do with the site's cookies when browsers are cleaned"))
            prop(tr("Кэш", "Cache"), cache, tr("Что делать с кэшем сайта, когда чистишь браузеры",
                                              "What to do with the site's cache when browsers are cleaned"))
            prop(tr("Чистить кэш", "Clear cache"), period,
                 tr("Сам удаляет кэш этого сайта, когда браузер закрыт", "Clears this site's cache while the "
                    "browser is closed"))
            fresh_line = QHBoxLayout()
            fresh_line.setContentsMargins(0, 0, 0, 0)
            fresh_line.addWidget(wrapped(tr("Удалять cookies перед открытием — сайт откроется как в первый раз",
                                            "Delete cookies before opening: the site opens as if for the first time"),
                                         "desc"), 1)
            fresh_line.addWidget(fresh)
            fresh_holder = QWidget()
            fresh_holder.setLayout(fresh_line)
            grid.addWidget(fresh_holder, grid.rowCount(), 0, 1, 2)
        form.addSpacing(px(6))
        form.addLayout(grid)
        form.addSpacing(px(16))
        buttons = QHBoxLayout()
        buttons.setSpacing(px(6))
        if existing:
            delete = icon_button("trash", tr("Удалить", "Delete"), tr("Удалить", "Delete"), style="quiet")
            delete.clicked.connect(lambda: entry.accept() if self.remove_rule(existing, entry) else None)
            buttons.addWidget(delete)
            launch = icon_button("open", tr("Открыть", "Open"), tr("Открыть", "Open"), style="quiet")
            launch.clicked.connect(lambda: launch_rule(existing.id))
            buttons.addWidget(launch)
        buttons.addStretch()
        cancel = QPushButton(tr("Отмена", "Cancel"), objectName="quiet")
        cancel.clicked.connect(entry.reject)
        accept = QPushButton(tr("Сохранить", "Save"), objectName="primary")
        accept.setDefault(True)
        buttons.addWidget(cancel)
        buttons.addWidget(accept)
        form.addLayout(buttons)

        def store_rule():
            title = name.text().strip() or state.get("title", "")
            extra = {"keep_server": keep.isChecked()}
            if kind == "app" and existing:
                extra["parent"] = existing.parent
            if kind == "site":
                extra |= {"browser": browser.current(), "clean_before": bool(fresh and fresh.isChecked()),
                          "cache_days": period.currentData() if period else 0, "isolated": isolated.isChecked(),
                          "private_only": private_only.isChecked()}
            try:
                rule = routing_rules.make_rule(kind, title, target.text(), profile.current(),
                                               existing.id if existing else None, **extra)
            except (ValueError, OSError) as error:
                alert(entry, tr("Правило", "Rule"), str(error))
                return
            updated = [rule if item.id == rule.id else item for item in self.rules] if existing else [*self.rules, rule]
            for box in app_boxes:
                if box.isChecked():
                    try:
                        updated.append(routing_rules.make_rule("app", box.text(), box.exe, profile.current(),
                                                               parent=rule.id))
                    except (ValueError, OSError):
                        continue
            if not self.persist_rules(updated):
                return
            if kind == "site" and cookies is not None:
                domain = routing_rules.site_domain(rule.target)
                old = routing_rules.site_domain(existing.target) if existing else domain
                sites = [item for item in self.policy.sites if item.domain not in (domain, old)]
                sites.append(privacy_cleanup.SiteRule(domain, cookies.currentData(), cache.currentData()))
                self.store_policy(privacy_cleanup.CleanupPolicy(self.policy.cookies, self.policy.cache,
                                                                tuple(sorted(sites, key=lambda item: item.domain))))
            entry.accept()
            if rule.kind == "site" and rule.private_only and not privacy_guard.settings()["private_browser"]:
                import browser_ui
                QTimer.singleShot(0, lambda: browser_ui.tiers_dialog(self))
            elif rule.kind == "site" and rule.browser and not link_router.active():
                QTimer.singleShot(0, self.offer_link_router)
        accept.clicked.connect(store_rule)

        def submit():
            if kind == "app" and not Path(target.text().strip()).exists():
                visible = [programs.item(i) for i in range(programs.count())
                           if not programs.item(i).isHidden() and programs.item(i).data(Qt.ItemDataRole.UserRole)]
                if visible:
                    choose_program(visible[0])
                return
            store_rule()
        target.returnPressed.connect(submit)
        target.setFocus()
        entry.exec()
        state["open"] = False
        self.redraw_rules()

    def edit_protected_apps(self):
        dialog = Dialog(self)
        dialog.setWindowTitle(tr("Защита загрузок", "Protect downloads"))
        dialog.resize(520, 330)
        layout = dialog.content()
        layout.setContentsMargins(26, 4, 26, 22)
        layout.setSpacing(12)
        guard = Switch(tr("Не переключать сервер, пока работают эти программы",
                          "Keep the server while these apps run"))
        guard.setChecked(global_mode.protecting_downloads())
        guard.clicked.connect(lambda checked: global_mode.set_protecting_downloads(checked))
        layout.addWidget(guard)
        layout.addWidget(wrapped(tr("Выключено — сайты и приложения из правил важнее: сервер переключится даже "
                                    "во время загрузки. Включено — загрузки не оборвутся, но сайт из правил "
                                    "на другом сервере будет недоступен, пока они идут.",
                                    "Off: rule sites and apps win and the server switches even during a download. "
                                    "On: downloads never break, but a rule site on another server stays "
                                    "unavailable until they finish.")))
        entries = QListWidget()
        layout.addWidget(entries, 1)
        try:
            entries.addItems(automatic.read_json(global_mode.PROTECTED) if global_mode.PROTECTED.exists() else [])
        except (OSError, ValueError, TypeError) as error:
            alert(self, dialog.windowTitle(), str(error))
            return
        row = QHBoxLayout()
        layout.addLayout(row)

        def store():
            try:
                automatic.write_json(global_mode.PROTECTED, [entries.item(i).text() for i in range(entries.count())])
            except OSError as error:
                alert(dialog, dialog.windowTitle(), str(error))

        def add():
            path, _ = QFileDialog.getOpenFileName(dialog, tr("Выбрать приложение", "Choose an app"),
                                                 str(Path.home()), tr("Приложения (*.exe)", "Applications (*.exe)"))
            if path:
                try:
                    path = routing_rules.executable(path)
                except (ValueError, OSError) as error:
                    alert(dialog, dialog.windowTitle(), str(error))
                    return
                if not entries.findItems(path, Qt.MatchFlag.MatchFixedString):
                    entries.addItem(path)
                    store()

        def remove():
            if entries.currentRow() >= 0:
                entries.takeItem(entries.currentRow())
                store()

        add_button = icon_button("plus", tr("Добавить", "Add"), tr("Добавить", "Add"), style="action")
        add_button.clicked.connect(add)
        remove_button = icon_button("trash", tr("Убрать", "Remove"))
        remove_button.clicked.connect(remove)
        done = QPushButton(tr("Готово", "Done"), objectName="primary")
        done.clicked.connect(dialog.accept)
        row.addWidget(add_button)
        row.addWidget(remove_button)
        row.addStretch()
        row.addWidget(done)
        dialog.exec()

    # ------------------------------------------------------------ cleanup

    def action_box(self, _title, style="select"):
        combo = Select(style)
        combo.addItem(tr("Удалять", "Delete"), "clear")
        combo.addItem(tr("Сохранять", "Keep"), "keep")
        return combo

    def refresh_cleanup(self):
        try:
            self.policy = privacy_cleanup.load_policy()
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.policy = privacy_cleanup.CleanupPolicy()
            self.footer.setText(str(error))
        self.default_cookies.setCurrentIndex(self.default_cookies.findData(self.policy.cookies))
        self.default_cache.setCurrentIndex(self.default_cache.findData(self.policy.cache))
        while self.site_rows.count():
            item = self.site_rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        # Sites from the rules keep these settings in their own card; only the other exceptions are listed here.
        ruled = {routing_rules.site_domain(rule.target) for rule in getattr(self, "rules", []) if rule.kind == "site"}
        for rule in self.policy.sites:
            if rule.domain in ruled:
                continue
            frame = QFrame(objectName="setRow")
            line = QHBoxLayout(frame)
            line.setContentsMargins(px(2), px(6), 0, px(6))
            line.setSpacing(px(10))
            logo = QLabel()
            logo.setFixedSize(px(24), px(24))
            logo.setPixmap(self.site_pixmap(rule.domain, px(24)))
            line.addWidget(logo)
            line.addWidget(label(rule.domain, "setLabel"), 1)
            for kind in ("cookies", "cache"):
                line.addWidget(label("Cookies" if kind == "cookies" else tr("Кэш", "Cache"), "desc"))
                combo = self.action_box(kind)
                combo.setCurrentIndex(combo.findData(getattr(rule, kind)))
                combo.activated.connect(lambda _i, domain=rule.domain, kind=kind, box=combo:
                                        self.change_site(domain, **{kind: box.currentData()}))
                line.addWidget(combo)
            trash = icon_button("trash", tr("Убрать сайт", "Remove site"))
            trash.clicked.connect(lambda _c=False, domain=rule.domain: self.change_site(domain, remove=True))
            line.addWidget(trash)
            self.site_rows.addWidget(frame)

    def site_pixmap(self, domain, size):
        path = site_icons.cached("https://" + domain)
        if path:
            return tile(path, size)
        self.fetching = getattr(self, "fetching", set())
        if domain not in self.fetching:
            self.fetching.add(domain)
            run_task(self, lambda: site_icons.fetch("https://" + domain),
                     lambda result, _error: self.refresh_cleanup() if result else None)
        return icon("globe").pixmap(size, size)

    def store_policy(self, policy):
        try:
            privacy_cleanup.save_policy(policy)
        except (OSError, ValueError) as error:
            alert(self, tr("Очистка", "Cleanup"), str(error))
        self.refresh_cleanup()

    def store_default(self, kind):
        combo = self.default_cookies if kind == "cookies" else self.default_cache
        values = {"cookies": self.policy.cookies, "cache": self.policy.cache, kind: combo.currentData()}
        self.store_policy(privacy_cleanup.CleanupPolicy(values["cookies"], values["cache"], self.policy.sites))

    def change_site(self, domain, remove=False, **changes):
        sites = []
        for rule in self.policy.sites:
            if rule.domain == domain:
                if remove:
                    continue
                rule = privacy_cleanup.SiteRule(domain, changes.get("cookies", rule.cookies),
                                                changes.get("cache", rule.cache))
            sites.append(rule)
        self.store_policy(privacy_cleanup.CleanupPolicy(self.policy.cookies, self.policy.cache, tuple(sites)))

    def add_site_rule(self):
        try:
            domain = privacy_cleanup.normalize_exception(self.domain.text())
        except ValueError as error:
            alert(self, tr("Очистка", "Cleanup"), str(error))
            return
        if any(rule.domain == domain for rule in self.policy.sites):
            self.domain.clear()
            return
        opposite = lambda value: "keep" if value == "clear" else "clear"
        rule = privacy_cleanup.SiteRule(domain, opposite(self.policy.cookies), opposite(self.policy.cache))
        self.store_policy(privacy_cleanup.CleanupPolicy(self.policy.cookies, self.policy.cache,
                                                        (*self.policy.sites, rule)))
        self.domain.clear()

    def choose_browsers(self, title, headline, details, *, single=False):
        try:
            found = browser_cache.browsers()
        except OSError as error:
            alert(self, title, str(error))
            return None
        if not found:
            alert(self, title, tr("Браузеры не найдены.", "No browsers were found."))
            return None
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        if single:
            picker = Select()
            for browser, executable in found:
                picker.addItem(browser.name, (browser, executable))
            column.addWidget(picker)
        else:
            boxes = []
            for browser, executable in found:
                box = QCheckBox(browser.name)
                box.setChecked(True)
                boxes.append((box, browser.name))
                column.addWidget(box)
        if not confirm(self, title, headline, details, action=tr("Очистить", "Clear"), danger=True, extra=holder):
            return None
        if single:
            return picker.currentData()
        chosen = {name for box, name in boxes if box.isChecked()}
        return chosen or None

    def begin_cleanup(self):
        if self.busy():
            return
        title = tr("Очистить cookies", "Clear cookies")
        chosen = self.choose_browsers(title, tr("В каких браузерах удалить cookies?", "Which browsers to clean?"),
                                      tr("Браузеры закроются. Cookies удалятся по правилам этой вкладки.",
                                         "The browsers will close. Cookies are deleted following this tab's rules."))
        if chosen:
            self.start_cleanup(PrivacyWorker(self, self.policy, only=chosen))

    def begin_cache(self):
        if self.busy():
            return
        title = tr("Очистить кэш", "Clear cache")
        chosen = self.choose_browsers(title, tr("В каком браузере очистить кэш?", "Which browser's cache?"),
                                      tr("Закрой окна браузера после окончания загрузок. История, cookies и пароли "
                                         "останутся.", "Close the browser after downloads finish. History, "
                                         "cookies and passwords stay."), single=True)
        if chosen:
            self.start_cleanup(PrivacyWorker(self, self.policy, browser=chosen))

    def start_cleanup(self, worker):
        for button in (self.clear_cookies_button, self.clear_cache_button):
            button.setEnabled(False)
        self.progress_panel.show()
        self.show_progress(0, 0, tr("Подготавливаю очистку…", "Preparing cleanup…"))
        self.privacy_worker = worker
        worker.cleanup_progress.connect(self.show_progress)
        worker.finished_cleanup.connect(self.cleanup_result)
        worker.finished_cache.connect(self.cache_result)
        worker.finished.connect(self.after_cleanup)
        worker.start()

    def show_progress(self, completed, total, text):
        self.progress_animation.stop()
        self.progress_bar.setRange(0, total)
        if total:
            self.progress_animation.setStartValue(max(self.progress_bar.value(), 0))
            self.progress_animation.setEndValue(completed)
            self.progress_animation.start()
        self.progress_label.setText(text)
        self.progress_count.setText(f"{round(completed * 100 / total)}%" if total else "")

    def after_cleanup(self):
        for button in (self.clear_cookies_button, self.clear_cache_button):
            button.setEnabled(True)
        QTimer.singleShot(2500, self.progress_panel.hide)

    def cache_result(self, result, error):
        title = tr("Кэш браузера", "Browser cache")
        if error:
            self.show_progress(0, 1, tr("Очистка не завершилась", "Cleanup failed"))
            alert(self, title, error)
            return
        completed, total, removed, skipped = result
        detail = tr(f"Профилей обработано {completed} из {total}.", f"Processed {completed} of {total} profiles.")
        if removed:
            detail += tr(f" Удалено записей кэша {removed}.", f" Removed {removed} cache entries.")
        if skipped:
            detail += tr(f" Пропущено {skipped}.", f" Skipped {skipped}.")
        if completed < total:
            detail += tr(" В остальных профилях выборочную очистку подтвердить не удалось.",
                         " Selective cleanup could not be confirmed for the remaining profiles.")
        self.show_progress(completed, total, detail)
        alert(self, title, detail)

    def cleanup_result(self, results, error):
        if error:
            self.show_progress(0, 1, tr("Очистка не завершилась", "Cleanup failed"))
        detail = []
        for row in results:
            heading = row.name
            if row.cookies:
                heading += tr(f" · удалено cookies {row.cookies}", f" · {row.cookies} cookies cleared")
            detail.append(heading + ("\n" + row.note if row.note else tr("\nГотово.", "\nDone.")))
        message = error or (tr("Очистка завершилась с замечаниями.", "Cleanup finished with issues.")
                            if any(not row.complete for row in results) else tr("Очистка завершена.", "Cleanup complete."))
        actions = (("close", tr("Закрыть", "Close")),)
        if any(not row.complete for row in results):
            actions = (("site", tr("Как очистить вручную", "Clear manually")), *actions)
        if show_dialog(self, tr("Данные браузеров", "Browser data"), message, "\n\n".join(detail), actions=actions) == "site":
            webbrowser.open(privacy_cleanup.SITE_HELP)

    # ------------------------------------------------------------ protection

    def store_strict(self, **changes):
        try:
            strict_gate.update(**changes)
        except OSError as error:
            alert(self, tr("Строгий режим", "Strict mode"), str(error))
        self.snapshot.refresh()

    def toggle_strict(self, checked):
        title = tr("Строгий режим", "Strict mode")
        if checked:
            if not integration.state():
                self.strict_toggle.setChecked(False)
                self.first_run()
                return
            if not confirm(self, title, tr("Включить строгий режим?", "Turn on strict mode?"),
                           tr("Яйцегейт возьмёт системный прокси Windows на себя и будет пропускать сайты и "
                              "приложения из правил только через их сервер. Программа VPN продолжит работать как "
                              "обычно, ничего в ней менять не нужно.",
                              "Yaytsegate takes over the Windows system proxy and lets rule sites and apps through "
                              "only via their server. Your VPN app keeps working as usual."),
                           action=tr("Включить", "Turn on")):
                self.strict_toggle.setChecked(False)
                return
            self.store_strict(enabled=True)
            self.sync_firewall(prompt=True)
        else:
            if not confirm(self, title, tr("Выключить строгий режим?", "Turn off strict mode?"),
                           tr("Сайты из правил снова смогут открываться без VPN.",
                              "Rule sites will be able to open without the VPN again."),
                           action=tr("Выключить", "Turn off"), danger=True, hold=5):
                self.strict_toggle.setChecked(True)
                return
            self.store_strict(enabled=False)

    def sync_firewall(self, *, prompt):
        import firewall

        def work():
            if not firewall.wanted() and not firewall.helper_installed():
                return None
            return firewall.sync(allow_prompt=prompt)

        def finished(count, error):
            if error and prompt:
                alert(self, tr("Брандмауэр", "Firewall"), str(error))
            elif error:
                self.footer.setText(tr("Брандмауэр: ", "Firewall: ") + str(error))
            self.snapshot.firewall_checked = 0
            self.snapshot.refresh()
        run_task(self, work, finished)

    def change_setup(self):
        if not integration.state():
            self.first_run()
            return
        if not confirm(self, product.NAME, tr("Отключить Яйцегейт?", "Turn Yaytsegate off?"),
                       tr("Фоновая работа, автозапуск и строгий режим выключатся. Правила и настройки сохранятся.",
                          "Background work, autostart and strict mode will stop. Rules and settings are kept."),
                       action=tr("Отключить", "Turn off"), danger=True, hold=5):
            return
        try:
            strict_gate.update(enabled=False)
            DISABLED.touch()
            time.sleep(1.2)  # let the worker hand the system proxy back
            integration.rollback()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            alert(self, product.NAME, str(error))
        self.snapshot.refresh()

    def first_run(self, strict_default=True):
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        strict = Switch(tr("Сразу включить строгий режим", "Turn on strict mode right away"))
        strict.setChecked(bool(strict_default))
        column.addWidget(strict)
        if not confirm(self, tr("Настройка", "Setup"), tr("Настроим всё за один раз", "Let's set everything up"),
                       tr("Яйцегейт будет работать в фоне и запускаться вместе с Windows, найдёт твою программу "
                          "для VPN и подготовит брандмауэр.\n\nСейчас Windows спросит разрешение администратора. "
                          "Оно нужно один раз: чтобы брандмауэр не выпускал программы из правил мимо VPN. Всё "
                          "остальное Яйцегейт делает с обычными правами — так безопаснее.",
                          "Yaytsegate will run in the background, start with Windows, find your VPN app and "
                          "prepare the firewall.\n\nWindows will now ask for administrator permission. It's needed "
                          "once, so the firewall keeps rule apps from going past the VPN. Everything else runs with "
                          "ordinary rights, which is safer."),
                       action=tr("Настроить", "Set up"), extra=holder):
            return
        enable_strict = strict.isChecked()
        self.setting_up = True
        self.footer.setText(tr("Настраиваю Windows…", "Setting up Windows…"))
        exe = Path(sys.executable).resolve()

        def work():
            import firewall
            integration.prepare_global(exe)
            DISABLED.unlink(missing_ok=True)
            note = ""
            try:
                firewall.install_helper()
            except OSError as error:
                note = str(error)
            if enable_strict:
                strict_gate.update(enabled=True)
            return note

        def finished(note, error):
            self.setting_up = False
            if error:
                report = integration.setup_report(error)
                if show_dialog(self, tr("Настройка", "Setup"), tr("Настройка не завершилась", "Setup failed"), str(error),
                               actions=(("copy", tr("Скопировать отчёт", "Copy report")),
                                        ("close", tr("Закрыть", "Close")))) == "copy":
                    QApplication.clipboard().setText(report)
            else:
                self.footer.setText(tr("Готово! Яйцегейт работает.", "Done! Yaytsegate is running.") +
                                    (" " + tr("Брандмауэр не настроен: ", "Firewall skipped: ") + note if note else ""))
            self.snapshot.refresh()
        run_task(self, work, finished)

    # ------------------------------------------------------------ overview actions

    def apply_fix(self, key):
        diagnostics.log("fix", key)
        client = self.data.get("client")
        if key == "launch_vpn" and client is not None:
            run_task(self, client.launch, lambda _r, error: alert(self, product.NAME, str(error)) if error else
                     self.snapshot.refresh())
        elif key == "find_vpn":
            self.find_vpn_folder()
        elif key == "vpn_autostart":
            self.client_start.setChecked(True)
            self.change_client_start(True)
        elif key == "setup":
            self.first_run()
        elif key == "strict":
            if not integration.state():
                self.first_run()
            else:
                self.strict_toggle.setChecked(True)
                self.store_strict(enabled=True)
                self.sync_firewall(prompt=True)
        elif key == "firewall":
            self.sync_firewall(prompt=True)
        elif key == "kill_all":
            if confirm(self, tr("Без VPN — без сети", "No VPN, no network"),
                       tr("Закрывать интернет, когда VPN выключен?", "Close the internet while the VPN is off?"),
                       tr("Пока VPN не на связи, ни одна программа не выйдет в интернет. Удобно, чтобы ничего не "
                          "утекло случайно, но без VPN интернета не будет.",
                          "While the VPN is down no app goes online. Nothing leaks by accident, but there's no "
                          "internet without the VPN."), action=tr("Включить", "Turn on")):
                self.kill_all.setChecked(True)
                self.store_strict(kill_all=True)
        elif key == "guard":
            self.guard_toggle.setChecked(True)
            self.toggle_guard(True)
        elif key == "browsers":
            import browser_ui
            browser_ui.tiers_dialog(self)
        elif key == "trackers":
            self.tracker_toggle.setChecked(True)
            self.store_privacy(block_trackers=True)
            self.refresh_lists()
            if not strict_gate.enabled():
                self.apply_fix("strict")
        elif key == "links":
            self.links_toggle.setChecked(True)
            self.store_privacy(clean_links=True)
            self.refresh_lists()
        elif key == "windows":
            self.windows_toggle.setChecked(True)
            self.toggle_windows_privacy(True)
        elif key == "dns":
            self.choose_dns()
        self.snapshot.refresh()

    def choose_dns(self):
        import v2rayn_dns
        client = self.data.get("client")
        exe = getattr(getattr(client, "info", None), "exe", None)
        if not exe:
            alert(self, "DNS", tr("Не нашёл v2rayN.", "v2rayN was not found."))
            return
        picker = Select()
        for value, name in v2rayn_dns.CHOICES:
            picker.addItem(name, value)
        choice = show_dialog(self, "DNS", tr("Какой DNS поставить в v2rayN?", "Which DNS should v2rayN use?"), tr(
            "Через него v2rayN узнаёт адреса сайтов, которые открываются без VPN. VPN не выключается: если v2rayN "
            "сейчас работает, DNS пропишется при следующем запуске Windows. Старые настройки сохранятся в .yg-backup.",
            "v2rayN uses it to look up sites that open without the VPN. The VPN stays on: if v2rayN is running, the "
            "DNS is written at the next Windows start. The old settings are kept in a .yg-backup file."),
            extra=picker, actions=(("cancel", tr("Отмена", "Cancel")), ("set", tr("Поставить", "Set"))),
            default="set")
        if choice != "set":
            return
        server = picker.currentData()

        def done(result, error):
            if error:
                alert(self, "DNS", str(error))
            elif result == "waiting":
                self.footer.setText(tr(f"DNS {server} пропишется в v2rayN при следующем запуске Windows. VPN не тронут.",
                                       f"DNS {server} goes into v2rayN at the next Windows start. The VPN is untouched."))
            else:
                self.footer.setText(tr(f"DNS v2rayN: {server}.", f"v2rayN DNS: {server}."))
            self.findings_at = -999
            clients.invalidate()
            self.snapshot.refresh()
        run_task(self, lambda: v2rayn_dns.set_direct(exe, server), done)

    def find_vpn_folder(self):
        folder = QFileDialog.getExistingDirectory(self, tr("Папка v2rayN", "v2rayN folder"), str(Path.home()))
        if not folder:
            return
        root = Path(folder)
        if not gate.valid_v2ray(root):
            alert(self, "v2rayN", tr("В этой папке нет v2rayN.exe с настройками. Выбери папку, где лежит v2rayN.exe.",
                                     "This folder has no v2rayN.exe with settings. Pick the folder with v2rayN.exe."))
            return
        gate.remember(root)
        clients.invalidate()
        self.snapshot.refresh()

    def offer_protection(self, items):
        """Once per start: suggest the important protections that are still off."""
        if getattr(self, "offered", False) or getattr(self, "guiding", False) or "--verify" in sys.argv:
            return
        self.offered = True
        settings = privacy_guard.settings()
        if not settings["guide_done"]:
            return
        now = time.time()
        snoozed = {key for key, until in (settings.get("snoozed") or {}).items()
                   if isinstance(until, (int, float)) and until > now}

        def ask():
            import overview
            result = overview.offer_dialog(self, items, snoozed)
            if not result:
                return
            later = dict(settings.get("snoozed") or {})
            for key in result.get("later", []):
                later[key] = now + 3 * 24 * 3600
            self.store_privacy(snoozed=later)
            overview.queue(self, result.get("fix", []))
        QTimer.singleShot(1200, ask)

    def offer_admin(self):
        """Ask once per start for the administrator helper when it is missing or outdated:
        browser settings and the firewall need it."""
        if getattr(self, "admin_offered", False) or "--verify" in sys.argv or not integration.state():
            return
        self.admin_offered = True
        import firewall

        def reconcile():
            run_task(self, privacy_guard.reconcile,
                     lambda _r, failure: diagnostics.log("policies", f"reconcile: {failure}") if failure else None)

        def checked(state, error):
            if error or not self.isVisible():
                return
            if state == "ok":
                reconcile()   # choices saved while the helper could not write them
                return
            if not confirm(self, tr("Права администратора", "Administrator rights"),
                           tr("Разрешить Яйцегейту настраивать браузеры и брандмауэр?",
                              "Let Yaytsegate set up browsers and the firewall?"),
                           tr("Windows разрешает менять настройки браузеров и брандмауэра только администратору. "
                              "Яйцегейт поставит маленького помощника — Windows спросит один раз. Нажми «Да».",
                              "Windows lets only an administrator change browser and firewall settings. Yaytsegate "
                              "installs a small helper; Windows asks once. Press “Yes”."),
                           action=tr("Разрешить", "Allow")):
                return
            def installed(_r, failure):
                if failure:
                    alert(self, product.NAME, str(failure))
                    return
                self.footer.setText(tr("Готово: помощник установлен.", "Done: the helper is installed."))
                reconcile()
            run_task(self, firewall.install_helper, installed)
        run_task(self, firewall.helper_state, checked)

    def start_guide(self, resume=False):
        import guide
        self.guiding = True
        self.offered = True   # no start-up suggestions on top of the guide and its tour
        start = 0
        settings = privacy_guard.settings()
        step = settings.get("guide_step") if isinstance(settings.get("guide_step"), int) else 0
        if resume and step > 0:
            choice = show_dialog(self, tr("Знакомство", "Getting started"),
                                 tr("Продолжить знакомство?", "Continue the guide?"),
                                 tr("Ты остановился на шаге " + str(step + 1) + " из 5.",
                                    f"You stopped at step {step + 1} of 5."),
                                 actions=(("never", tr("Больше не предлагать", "Don't offer again")),
                                          ("again", tr("Сначала", "From the start")),
                                          ("go", tr("Продолжить", "Continue"))), default="go")
            if choice == "never":
                self.guiding = False
                privacy_guard.update(guide_done=True)
                return
            if choice not in ("again", "go"):
                self.guiding = False
                return
            start = step if choice == "go" else 0
        try:
            guide.run(self, start)
        finally:
            self.guiding = False

    def refresh_browsers(self):
        BROWSERS[0] = 0.0
        if getattr(self, "browser_panel", None) is not None:
            try:
                self.browser_panel.refresh()
            except RuntimeError:
                pass
        self.snapshot.refresh()

    def refresh_lists(self, force=False):
        import filter_lists
        run_task(self, lambda: filter_lists.refresh(force=force),
                 lambda result, error: diagnostics.log("lists", str(error) if error else str(result)))

    # ------------------------------------------------------------ misc

    def switch_language(self):
        if self.busy():
            return
        try:
            set_language(tr("en", "ru"))
        except OSError as error:
            alert(self, product.NAME, str(error))
            return
        before = self.grab()
        self.setUpdatesEnabled(False)
        try:
            self.drop_content()
            self.build()
        finally:
            self.setUpdatesEnabled(True)
        CrossFade(self, before).start()

    def switch_theme(self):
        if self.busy():
            return
        try:
            save_appearance(theme="light" if C["name"] == "dark" else "dark")
        except OSError as error:
            alert(self, product.NAME, str(error))
            return
        origin = self.theme_button.mapTo(self, self.theme_button.rect().center())
        before = self.grab()
        self.setUpdatesEnabled(False)
        try:
            self.drop_content()
            apply_theme(QApplication.instance())
            self.build()
            dark_frame(self)
        finally:
            self.setUpdatesEnabled(True)
        ThemeReveal(self, before, origin).start()

    def drop_content(self):
        """Delete the current interface right away: a new style sheet would otherwise restyle it for nothing."""
        old, self.content = self.content, None
        if old is not None:
            old.hide()
            self.layout().removeWidget(old)
            shiboken6.delete(old)

    def store_privacy(self, **changes):
        try:
            privacy_guard.update(**changes)
        except OSError as error:
            alert(self, product.NAME, str(error))

    def toggle_guard(self, on):
        try:
            privacy_guard.set_guard(bool(on))
        except OSError as error:
            self.guard_toggle.setChecked(not on)
            alert(self, product.NAME, str(error))
            return
        self.footer.setText(tr("Перезапусти браузеры, чтобы защита заработала.",
                               "Restart your browsers for the protection to take effect.") if on else "")

    def toggle_browser_strict(self, on):
        try:
            privacy_guard.set_strict(bool(on))
        except OSError as error:
            self.strict_browsers.setChecked(not on)
            alert(self, product.NAME, str(error))
            return
        self.footer.setText(tr("Перезапусти браузеры, чтобы настройки заработали.",
                               "Restart your browsers for the settings to take effect.") if on else "")

    def toggle_windows_privacy(self, on):
        try:
            privacy_guard.set_windows(bool(on))
        except OSError as error:
            self.windows_toggle.setChecked(not on)
            alert(self, product.NAME, str(error))

    def erase_traces(self):
        if not confirm(self, tr("Следы", "Traces"), tr("Стереть следы Яйцегейта?", "Erase Yaytsegate's traces?"),
                       tr("Удалятся значки и профили браузера сайтов, которых больше нет в правилах, результаты "
                          "проверок и отчёты. Правила и настройки останутся.",
                          "Logos and browser profiles of sites no longer in the rules, check results and reports "
                          "will be deleted. Rules and settings stay."), action=tr("Стереть", "Erase"), danger=True):
            return
        rules = list(self.rules)
        run_task(self, lambda: privacy_guard.erase_traces(rules),
                 lambda count, error: self.footer.setText(str(error) if error else tr(
                     f"Стёрто: {count}", f"Erased: {count}")))

    def check_leaks(self):
        """Run the leak check off the interface thread and show what sites can see."""
        import leak_check
        if getattr(self, "leak_running", False):
            return
        self.leak_running = True
        self.footer.setText(tr("Проверяю, что видят сайты…", "Checking what sites see…"))
        strict = bool((self.data.get("strict") or {}).get("enabled"))
        firewall_info = self.data.get("firewall")
        firewall_on = bool(firewall_info and firewall_info[0] and firewall_info[1])
        selected = self.data.get("selected")

        def work():
            import updates
            return leak_check.run(updates.vpn_port(), selected, strict=strict, firewall=firewall_on)

        def done(items, error):
            self.leak_running = False
            self.footer.setText("")
            if error:
                alert(self, tr("Проверка утечек", "Leak check"), str(error))
                return
            self.show_leaks(items)
        run_task(self, work, done)

    def zone_choice(self, iana, dot, text):
        """Two plain ways to fix a time zone mismatch, right under it."""
        import clock
        line = QHBoxLayout()
        line.setContentsMargins(px(22), 0, 0, 0)
        line.setSpacing(px(6))
        browser = QPushButton(tr("Подменять только в браузере", "Only inside the browser"), objectName="quiet")
        system = QPushButton(tr("Поменять часы Windows", "Change the Windows clock"), objectName="quiet")
        browser.setToolTip(tr("Сайты из гейта откроются с поясом страны VPN в Chrome, Edge или Brave. "
                              "Часы на компьютере останутся твоими.",
                              "Gate sites open with the VPN country's zone in Chrome, Edge or Brave. "
                              "Your computer's clock stays yours."))
        system.setToolTip(tr("Все программы увидят пояс страны VPN. Вернуть свой — одной кнопкой здесь же.",
                             "Every app sees the VPN country's zone. One button here brings yours back."))

        def done(message):
            dot.setStyleSheet(f"color: {C['green']}; font-size: 12px;")
            note = wrapped(message, "desc")
            note.setStyleSheet(f"color: {C['green']};")
            text.addWidget(note)
            browser.hide()
            system.hide()

        def in_browser():
            privacy_guard.update(zone_mode="browser")
            done(tr("Готово: сайты из гейта получат пояс страны VPN в браузере, часы Windows не тронуты.",
                    "Done: gate sites get the VPN country's zone in the browser, the Windows clock is untouched."))

        def in_windows():
            try:
                zone = clock.match(iana)
            except (OSError, subprocess.SubprocessError) as error:
                alert(self, tr("Часовой пояс", "Time zone"), str(error))
                return
            privacy_guard.update(zone_mode="windows")
            done(tr(f"Готово: часы Windows в поясе {zone}. Твоё время видно в часах «Моё время» у часов в углу.",
                    f"Done: Windows uses {zone}. Your own time is in the “Моё время” clock by the taskbar clock."))

        browser.clicked.connect(in_browser)
        system.clicked.connect(in_windows)
        if privacy_guard.settings().get("zone_mode") == "browser":
            done(tr("Подменяется в браузере: сайты из гейта видят пояс страны VPN.",
                    "Replaced inside the browser: gate sites see the VPN country's zone."))
        line.addWidget(browser)
        line.addWidget(system)
        line.addStretch()
        return line

    def show_leaks(self, items):
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(px(10))
        colors = {"ok": C["green"], "warn": C["orange"], "bad": C["red"]}
        fixes = set()
        for state, title, detail, fix in items:
            row = QHBoxLayout()
            row.setSpacing(px(10))
            dot = QLabel("●")
            dot.setStyleSheet(f"color: {colors[state]}; font-size: 12px;")
            row.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)
            text = QVBoxLayout()
            text.setSpacing(1)
            text.addWidget(label(title, "setLabel"))
            if detail:
                text.addWidget(wrapped(detail, "desc"))
            row.addLayout(text, 1)
            column.addLayout(row)
            if fix and fix.startswith("zone:"):
                column.addLayout(self.zone_choice(fix[5:], dot, text))
            elif fix:
                fixes.add(fix)
        zone_handled = privacy_guard.settings().get("zone_mode") == "browser"
        bad = sum(state != "ok" and not (zone_handled and str(fix).startswith("zone:")) for state, _t, _d, fix in items)
        headline = (tr("Утечек не найдено", "No leaks found") if not bad else
                    tr(f"Есть что улучшить: {bad}", f"Things to improve: {bad}"))
        strict_off = not (self.data.get("strict") or {}).get("enabled")
        fixable = [fix for fix in ("guard", "windows") if fix in fixes]
        if "strict" in fixes and strict_off:
            fixable.append("strict")
        import clock
        actions = [("fix", tr("Исправить", "Fix"))] if fixable else []
        if clock.changed():
            actions.insert(0, ("zone_back", tr("Вернуть мой часовой пояс", "Restore my time zone")))
        actions.append(("close", tr("Готово", "Done")))
        choice = show_dialog(self, tr("Проверка утечек", "Leak check"), headline, "", extra=holder,
                             actions=tuple(actions), default="fix" if fixable else "close")
        if choice == "zone_back":
            try:
                clock.restore()
            except (OSError, subprocess.SubprocessError) as error:
                alert(self, tr("Часовой пояс", "Time zone"), str(error))
            return
        if choice != "fix":
            return
        for fix in fixable:
            if fix.startswith("zone:"):
                try:
                    zone = clock.match(fix[5:])
                    self.footer.setText(tr(f"Часовой пояс: {zone}. Твоё время — в часах «Моё время» (наведи на часы в углу). Вернуть пояс можно в проверке утечек.",
                                           f"Time zone: {zone}. Your own time is in the “Моё время” clock (hover the taskbar clock). Restore it from the leak check."))
                except (OSError, subprocess.SubprocessError) as error:
                    alert(self, tr("Часовой пояс", "Time zone"), str(error))
        if "guard" in fixable:
            self.guard_toggle.setChecked(True)
            self.toggle_guard(True)
        if "windows" in fixable:
            self.windows_toggle.setChecked(True)
            self.toggle_windows_privacy(True)
        if "strict" in fixable:
            self.strict_toggle.setChecked(True)
            self.toggle_strict(True)

    def offer_firewall(self):
        """Suggest the firewall helper once setup is done, instead of hiding it in Protection."""
        import firewall
        record = integration.state()
        if not record or not record.get("ready") or self.busy():
            return
        if time.time() - float(appearance().get("firewall_offer", 0) or 0) < 7 * 86400:
            return

        def finished(installed, error):
            if error or installed or not self.isVisible():
                return
            if not confirm(self, tr("Брандмауэр", "Firewall"), tr("Включить защиту брандмауэром?",
                                                                  "Turn on firewall protection?"),
                           tr("Приложения из правил не смогут выйти в интернет мимо VPN, даже если что-то пойдёт не "
                              "так. Windows один раз спросит разрешение администратора.",
                              "Rule apps won't be able to reach the internet around the VPN, even if something goes "
                              "wrong. Windows will ask for administrator permission once."),
                           action=tr("Включить", "Turn on")):
                try:
                    save_appearance(firewall_offer=time.time())
                except OSError:
                    pass
                return

            def done(_result, failure):
                if failure:
                    alert(self, tr("Брандмауэр", "Firewall"), str(failure))
                else:
                    self.footer.setText(tr("Брандмауэр настроен.", "The firewall is set up."))
                self.snapshot.firewall_checked = 0
                self.snapshot.refresh()
            run_task(self, firewall.install_helper, done)
        run_task(self, firewall.helper_installed, finished)

    def check_connection(self):
        self.diagnose.setEnabled(False)

        def work():
            try:
                connection = integration.connection_report()
            except Exception as error:
                connection = str(error)
            return connection + 2 * chr(10) + diagnostics.report()

        def finished(report, error):
            self.diagnose.setEnabled(True)
            text = report or str(error)
            preview = QPlainTextEdit(text)
            preview.setReadOnly(True)
            preview.setMinimumHeight(px(180))
            preview.setMaximumHeight(px(260))
            choice = show_dialog(self, tr("Диагностика", "Diagnostics"), tr("Отчёт для разработчика", "Report for the developer"),
                                 tr("Если что-то не работает, отправь отчёт разработчику кнопкой или скопируй текст "
                                    "сам. Имя, адреса, почта и ключи серверов в нём скрыты — ниже видно всё, что "
                                    "уйдёт.",
                                    "If something doesn't work, send the report to the developer with the button or "
                                    "copy the text yourself. Your name, addresses, e-mail and server keys are hidden; "
                                    "everything that will be sent is shown below."),
                                 extra=preview,
                                 actions=(("save", tr("Сохранить файл", "Save file")), ("copy", tr("Скопировать", "Copy")),
                                          ("send", tr("Отправить разработчику", "Send to the developer"))),
                                 default="send")
            if choice == "send":
                import report_upload

                def sent(number, failure):
                    if failure:
                        alert(self, tr("Отчёт", "Report"), tr(
                            f"Не получилось отправить: {failure}. Скопируй отчёт и пришли его любым способом.",
                            f"Could not send it: {failure}. Copy the report and send it any way you like."))
                    else:
                        show_dialog(self, tr("Отчёт", "Report"), tr("Отчёт отправлен", "The report is sent"),
                                    tr(f"Номер отчёта: {number}. Назови его, если будешь писать разработчику.",
                                       f"Report number: {number}. Mention it if you write to the developer."))
                run_task(self, lambda: report_upload.send(text), sent)
            elif choice == "copy":
                QApplication.clipboard().setText(text)
                self.footer.setText(tr("Отчёт скопирован.", "The report is copied."))
            elif choice == "save":
                try:
                    target = Path.home() / "Desktop" / f"Yaytsegate report {time.strftime('%Y-%m-%d %H-%M')}.txt"
                    if not target.parent.is_dir():
                        target = Path.home() / target.name
                    target.write_text(text, encoding="utf-8")
                    self.footer.setText(tr(f"Отчёт сохранён: {target}", f"Report saved: {target}"))
                except OSError as failure:
                    alert(self, tr("Диагностика", "Diagnostics"), str(failure))
        run_task(self, work, finished)

    def closeEvent(self, event):
        if self.busy():
            event.ignore()
            return
        self.snapshot.stop()
        super().closeEvent(event)


def open_rule(rule_id):
    try:
        record = integration.state()
        if not record or not record.get("ready") or record.get("mode") != "global":
            raise Closed(tr("Сперва заверши настройку ", "Finish setting up ") + product.NAME + ".")
        rule = routing_rules.find(rule_id)
        client = clients.active()
        selected = global_mode.prepare(global_mode.rule_profile(rule, automatic.preferences()[0]), client=client)
        global_mode.remember(rule, selected)
        if rule.kind == "site":
            if rule.clean_before:
                import site_cleanup
                lock = QLockFile(str(automatic.PURGING))
                lock.setStaleLockTime(0)
                if not lock.tryLock(0):
                    raise Closed(tr("Дождись окончания другой очистки.", "Wait for the current cleanup to finish."))
                try:
                    site_cleanup.clean_cookies_before_open(rule)
                finally:
                    lock.unlock()
            if client.selected() != selected:
                raise Closed(tr("Активный сервер изменился. Открой сайт ещё раз.",
                                "The active server changed. Open the site again."))
            link_router.open_url(rule.target)
        else:
            executable = routing_rules.executable(rule.target)
            subprocess.Popen([executable], cwd=Path(executable).parent)
    except (OSError, Closed, ValueError, KeyError, sqlite3.Error) as error:
        alert(None, product.NAME, str(error))
        return 1
    return 0


def turn_off():
    """Stop the gate from the tray: strict mode hands the proxy back, then the background task goes away."""
    try:
        strict_gate.update(enabled=False)
        DISABLED.touch()
        time.sleep(1.5)  # the worker releases the system proxy on its next tick
        integration.rollback()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        alert(None, product.NAME, str(error))
        return 1
    return 0


def launch_rule(rule_id):
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command.append(str(Path(__file__).resolve()))
    try:
        subprocess.Popen([*command, "--open-rule", rule_id])
    except OSError as error:
        alert(None, product.NAME, str(error))


def settings_channel():
    user_directory = str(ENV).casefold().encode("utf-8")
    return product.APP_ID + ".Settings." + hashlib.blake2s(user_directory, digest_size=8).hexdigest()


def raise_settings():
    request = QLocalSocket()
    request.connectToServer(settings_channel())
    if not request.waitForConnected(160):
        return False
    request.disconnectFromServer()
    return True


def listen_for_settings(app, current_window):
    server = QLocalServer(app)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if server.listen(settings_channel()):
        def show_settings():
            while server.hasPendingConnections():
                connection = server.nextPendingConnection()
                connection.close()
                connection.deleteLater()
            window = current_window()
            if window.isMinimized():
                window.showNormal()
            else:
                window.show()
            window.raise_()
            window.activateWindow()

        server.newConnection.connect(show_settings)
    return server


def system_tray(app, worker):
    tray = QSystemTrayIcon(app.windowIcon(), app)
    tray.setToolTip(product.NAME)
    menu = Menu()
    tray.setContextMenu(menu)

    def open_settings():
        if not raise_settings():
            command = [sys.executable]
            if not getattr(sys, "frozen", False):
                command.append(str(Path(__file__).resolve()))
            try:
                subprocess.Popen(command)
            except OSError as error:
                alert(None, product.NAME, str(error))

    settings = menu.addAction(icon("app"), "", open_settings)
    rules = menu.addMenu(icon("rules"), "")
    update = None

    def restart_for_update():
        pending = update
        if pending is None or not confirm(None, product.NAME,
                tr(f"Перезапустить {product.NAME} и установить {pending.tag.removeprefix(updates.TAG_PREFIX)}?",
                   f"Restart {product.NAME} and install {pending.tag.removeprefix(updates.TAG_PREFIX)}?"),
                action=tr("Перезапустить и обновить", "Restart and update")):
            return
        try:
            updates.schedule(pending)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            alert(None, product.NAME, str(error))

    update_action = menu.addAction("", restart_for_update)
    update_action.setVisible(False)
    menu.addSeparator()

    def switch_off():
        if not confirm(None, product.NAME, tr(f"Выключить {product.NAME}?", f"Turn {product.NAME} off?"),
                       tr("Сайты и приложения из правил будут работать как обычно, без своего сервера, строгий "
                          "режим выключится. Включить снова можно в окне Яйцегейта.",
                          "Rule sites and apps will work as usual without their server and strict mode turns off. "
                          "You can turn it back on in the Yaytsegate window."),
                       action=tr("Выключить", "Turn off"), danger=True):
            return
        command = [sys.executable]
        if not getattr(sys, "frozen", False):
            command.append(str(Path(__file__).resolve()))
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            # Break away from the scheduled task, which ends together with this tray.
            subprocess.Popen([*command, "--turn-off"], creationflags=flags | 0x01000000)
        except OSError:
            try:
                subprocess.Popen([*command, "--turn-off"], creationflags=flags)
            except OSError as error:
                alert(None, product.NAME, str(error))
                return
        tray.hide()

    off_action = menu.addAction(icon("power"), "", switch_off)

    retry = QTimer(app, singleShot=True)

    def install_quietly():
        """Updates install by themselves while the window is closed and no cleanup is running."""
        pending = update
        if pending is None:
            return
        lock = QLockFile(str(ENV / "settings.lock"))
        lock.setStaleLockTime(0)
        if automatic.PURGING.exists() or not lock.tryLock(0):
            retry.start(5 * 60 * 1000)  # the settings window is open: try again later
            return
        lock.unlock()
        try:
            updates.schedule(pending)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            retry.start(30 * 60 * 1000)
            return
        tray.showMessage(product.NAME, tr(f"Обновляюсь до версии {pending.tag.removeprefix(updates.TAG_PREFIX)}…",
                                          f"Updating to {pending.tag.removeprefix(updates.TAG_PREFIX)}…"))

    retry.timeout.connect(install_quietly)

    def available(pending):
        nonlocal update
        update = pending
        update_action.setVisible(pending is not None)
        if pending:
            translate_menu()
            QTimer.singleShot(3000, install_quietly)

    def translate_menu():
        settings.setText(tr("Открыть настройки", "Open settings"))
        off_action.setText(tr(f"Выключить {product.NAME}", f"Turn {product.NAME} off"))
        rules.setTitle(tr("Правила", "Rules"))
        if update:
            update_action.setText(tr(f"Перезапустить и обновить до {update.tag.removeprefix(updates.TAG_PREFIX)}",
                                     f"Restart and update to {update.tag.removeprefix(updates.TAG_PREFIX)}"))

    menu.aboutToShow.connect(translate_menu)
    tray.messageClicked.connect(restart_for_update)
    worker.update_available.connect(available, Qt.ConnectionType.QueuedConnection)


    def populate_rules():
        rules.clear()
        try:
            entries = routing_rules.load()
        except (OSError, ValueError, KeyError, TypeError):
            entries = []
        for rule in entries:
            rules.addAction(icon("globe" if rule.kind == "site" else "app"), rule.name,
                            lambda _checked=False, id=rule.id: launch_rule(id))
        if not rules.actions():
            rules.addAction(tr("Нет правил", "No rules")).setEnabled(False)
    rules.aboutToShow.connect(populate_rules)
    tray.activated.connect(lambda reason: open_settings()
                           if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
    tray.show()
    return tray, menu


def create_application():
    app = QApplication(sys.argv[:1])
    app.setApplicationName(product.NAME)
    app.setApplicationVersion(product.VERSION)
    app.setStyle("Fusion")
    families = set(QFontDatabase.families())
    family = next((name for name in ("Segoe UI Variable Text", "Segoe UI") if name in families), app.font().family())
    app.setFont(QFont(family, 10))
    app.setWindowIcon(icon("brand"))
    try:
        set_scale(float(appearance().get("scale", 1.0)))
    except (TypeError, ValueError):
        pass
    apply_theme(app)
    app.smooth_scroll = SmoothScroll(app)
    app.installEventFilter(app.smooth_scroll)
    return app


THEME = ENV / "appearance.json"


def appearance():
    try:
        data = automatic.read_json(THEME) if THEME.exists() else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_appearance(**changes):
    automatic.write_json(THEME, {**appearance(), **changes})


def theme_choice():
    """Dark unless the user picked light."""
    return "light" if appearance().get("theme") == "light" else "dark"


def apply_theme(app):
    assets = Path(__file__).parent
    use_theme(os.environ.get("YAYTSEGATE_THEME") or theme_choice())
    palette = app.palette()
    for role, color in ((QPalette.ColorRole.Window, C["bg"]), (QPalette.ColorRole.WindowText, C["text"]),
                        (QPalette.ColorRole.Base, C["bg"]), (QPalette.ColorRole.Text, C["text"]),
                        (QPalette.ColorRole.Button, C["bg"]), (QPalette.ColorRole.ButtonText, C["text"]),
                        (QPalette.ColorRole.Highlight, C["selection"]), (QPalette.ColorRole.HighlightedText, C["text"]),
                        (QPalette.ColorRole.PlaceholderText, C["text3"])):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setStyleSheet(styled().replace("CHECK_PATH", (assets / "checked.png").as_posix())
                      .replace("CHEVRON_PATH", (assets / "assets" / "chevron.png").as_posix()))
    return app


class RelayWorker(QThread):
    update_available = Signal(object)

    def run(self):
        global_mode.run()


def trim_memory():
    """Hand idle memory back to Windows: the background task should stay small in Task Manager."""
    import gc
    gc.collect()
    try:
        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.K32EmptyWorkingSet.argtypes = [ctypes.c_void_p]
        kernel.K32EmptyWorkingSet(kernel.GetCurrentProcess())
    except (AttributeError, OSError):
        pass


def run_background():
    app = create_application()
    diagnostics.install_hooks()
    diagnostics.log("start", f"{product.VERSION} background admin={diagnostics.is_admin()}")
    app.setQuitOnLastWindowClosed(False)
    booting = client_autostart.uptime() < 600   # started with Windows: everything optional waits a little
    worker = RelayWorker()
    tray, menu = system_tray(app, worker)
    worker.finished.connect(lambda: app.exit(1), Qt.ConnectionType.QueuedConnection)
    worker.start()
    threading.Thread(target=lambda: client_autostart.start_quietly(lambda text: diagnostics.log("vpn", text)),
                     daemon=True).start()
    def watch_updates():
        if client_autostart.uptime() < 600:
            time.sleep(180)   # no download while Windows is still starting
        updates.watch(Path(sys.executable).resolve(), worker.update_available.emit)
    threading.Thread(target=watch_updates, daemon=True).start()
    pending = {}

    def show_notices():
        for item in strict_gate.take_notices():
            pending.clear()
            pending.update(item)
            tray.showMessage(tr("Только в приватном браузере", "Private browser only"),
                             tr(f"«{item['name']}» не открылся в обычном браузере, чтобы его не связали с тобой. "
                                f"Нажми, чтобы открыть в {Path(item['browser']).stem}.",
                                f"“{item['name']}” didn't open in an ordinary browser so it can't be tied to you. "
                                f"Click to open it in {Path(item['browser']).stem}."),
                             QSystemTrayIcon.MessageIcon.Information, 8000)

    def open_privately():
        if pending.get("browser") and pending.get("url"):
            try:
                subprocess.Popen([pending["browser"], pending["url"]], close_fds=True)
            except OSError as error:
                diagnostics.log_error("private open", error)
    tray.messageClicked.connect(open_privately)
    import risk_check
    asking = [False]

    def check_risks():
        if not strict_gate.enabled() or not privacy_guard.settings()["warn_risks"] or not risk_check.due():
            return
        import updates
        risk_check.STATE["checked"] = time.monotonic()   # one check at a time
        threading.Thread(target=lambda: risk_check.refresh(updates.vpn_port()), daemon=True).start()

    def ask_risks():
        if asking[0]:
            return
        items = risk_check.take()
        if not items:
            return
        item = items[-1]
        asking[0] = True
        try:
            zone = risk_check.zone_name()
            actions = (("cancel", tr("Не открывать", "Don't open")), ("open", tr("Открыть всё равно", "Open anyway")))
            import zone_browser
            rule = next((r for r in routing_rules.load() if r.id == item["rule"]), None) if zone else None
            browser = getattr(rule, "browser", None) or link_router.fallback()
            if zone and zone_browser.supported(browser):
                actions += (("fix", tr("Открыть с поясом страны VPN", "Open with the VPN country's zone")),)
            else:
                zone = ""
            choice = show_dialog(None, tr("Риск утечки", "Leak risk"),
                                 tr(f"«{item['name']}» ждёт твоего ответа", f"“{item['name']}” waits for your answer"),
                                 item["risk"], actions=actions, default="fix" if zone else "cancel",
                                 on_top=True)
            if choice == "fix":
                try:
                    zone_browser.launch(browser, item["url"], rule, zone)
                except OSError as error:
                    diagnostics.log_error("zone browser", error)
                return
            elif choice == "open":
                risk_check.accept(item["rule"], item["risk"])
            else:
                return
            try:
                import link_router
                link_router.open_url(item["url"])
            except Exception as error:
                diagnostics.log_error("risk open", error)
        finally:
            asking[0] = False
    risks = QTimer(app, interval=1500)
    risks.timeout.connect(ask_risks)
    risks.start()
    risk_checks = QTimer(app, interval=20_000)
    risk_checks.timeout.connect(check_risks)
    QTimer.singleShot(120_000 if booting else 3_000, lambda: (check_risks(), risk_checks.start()))
    notices = QTimer(app, interval=1500)
    notices.timeout.connect(show_notices)
    notices.start()
    def refresh_lists():
        settings = privacy_guard.settings()
        if settings["block_trackers"] or settings["clean_links"]:
            import filter_lists

            def work():
                try:
                    diagnostics.log("lists", str(filter_lists.refresh()))
                except Exception as error:
                    diagnostics.log("lists", f"{type(error).__name__}: {error}")
            threading.Thread(target=work, daemon=True).start()
    def forget_old():
        try:
            privacy_guard.forget_old()
        except Exception as error:
            diagnostics.log_error("forget_old", error)
    QTimer.singleShot(240_000 if booting else 20_000, lambda: threading.Thread(target=forget_old, daemon=True).start())
    lists = QTimer(app, interval=6 * 3600 * 1000)
    lists.timeout.connect(refresh_lists)
    lists.start()
    QTimer.singleShot(300_000 if booting else 90_000, refresh_lists)
    trimmer = QTimer(app, interval=600_000)   # emptying the working set often costs page faults (CPU)
    trimmer.timeout.connect(lambda: None if menu.isVisible() else trim_memory())
    trimmer.start()
    QTimer.singleShot(10_000, trim_memory)
    return app.exec()


def apply_install_location(*, allow_same=False):
    lock = QLockFile(str(ENV / "settings.lock"))
    lock.setStaleLockTime(0)
    if automatic.PURGING.exists() or not lock.tryLock(0):
        return 2
    try:
        record = integration.state()
        if not record or not record.get("ready") or record.get("mode") != "global":
            return 2
        installed = updates.version(record.get("version", "0.0.0"))
        incoming = updates.version(product.VERSION)
        if installed > incoming or (installed == incoming and not allow_same):
            return 2
        integration.prepare_global(Path(sys.executable).resolve())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        integration.setup_report(error)
        return 1
    finally:
        lock.unlock()
    return 0


def main():
    app = create_application()
    diagnostics.install_hooks()
    diagnostics.log("start", f"{product.VERSION} window {sys.argv[1:]} admin={diagnostics.is_admin()}")
    args = sys.argv[1:]
    ENV.mkdir(parents=True, exist_ok=True)
    if args == ["--apply-update"]:
        return apply_install_location()
    if args == ["--apply-install-location"]:
        return apply_install_location(allow_same=True)
    if len(args) == 2 and args[0] == "--open-rule":
        return open_rule(args[1])
    if args == ["--turn-off"]:
        return turn_off()
    if args == ["--updated"]:
        diagnostics.log("update", f"now {product.VERSION}")
        return 0
    verify = len(args) == 2 and args[0] == "--verify"
    if not verify:
        lock = QLockFile(str(ENV / "settings.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            raise_settings()
            return 0
    window = Window()

    def show_window(widget):
        widget.show()
        dark_frame(widget)
        reveal(widget)

    def refresh_language(_selected):
        nonlocal window
        previous = window
        window = Window()
        window.language_changed.connect(refresh_language)
        window.setGeometry(previous.geometry())
        window.select_page(previous.page_index)
        if previous.isMaximized():
            window.showMaximized()
        show_window(window)
        previous.snapshot.stop()
        previous.close()
        previous.deleteLater()

    if not verify:
        settings_listener = listen_for_settings(app, lambda: window)
        window.language_changed.connect(refresh_language)
    show_window(window)
    if verify:
        QTimer.singleShot(2500, lambda: app.exit(0 if window.grab().save(args[1]) else 1))
    elif args == ["--first-run"] or not privacy_guard.settings()["guide_done"]:
        QTimer.singleShot(400, lambda: window.start_guide(resume=True))
    elif getattr(sys, "frozen", False) and not integration.state() and not DISABLED.exists():
        QTimer.singleShot(0, window.first_run)
    else:
        QTimer.singleShot(1500, window.offer_admin)
    code = app.exec()
    window.snapshot.stop()
    for task in list(TASKS):
        task.wait(3000)
    return code


def core_answer(text, which=-11):
    """Write to the pipe the Rust core gave us (a windowed exe has no sys.stdout)."""
    data = (text + "\n").encode("utf-8")
    kernel = ctypes.WinDLL("kernel32")
    kernel.GetStdHandle.restype = ctypes.c_void_p
    handle = kernel.GetStdHandle(which)
    if handle and handle != ctypes.c_void_p(-1).value:
        written = ctypes.c_ulong(0)
        kernel.WriteFile(ctypes.c_void_p(handle), data, len(data), ctypes.byref(written), None)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--zone-browser":
        import zone_browser
        zone_browser.control(sys.argv[2])
        raise SystemExit(0)
    if len(sys.argv) == 3 and sys.argv[1] == "--switch":
        # For the Rust core: make the VPN client use this server ("-" = any approved one).
        import global_mode
        try:
            core_answer(global_mode.prepare(None if sys.argv[2] == "-" else sys.argv[2]) or "")
        except Exception as error:
            core_answer(str(error), -12)
            raise SystemExit(1)
        raise SystemExit(0)
    if len(sys.argv) == 3 and sys.argv[1] == "--private-exe":
        # For the Rust core: the private browser's executable for its name in privacy.json.
        import browser_roles
        core_answer(browser_roles.private_exe() or "")
        raise SystemExit(0)
    if len(sys.argv) == 3 and sys.argv[1] == "--url":
        try:
            link_router.open_url(sys.argv[2])
        except OSError:
            raise SystemExit(1)
        raise SystemExit(0)
    if sys.argv[1:] == ["--background"]:
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        mutex = kernel.CreateMutexW
        mutex.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        mutex.restype = wintypes.HANDLE
        handle = mutex(None, False, fr"Local\{product.APP_ID}.Background")
        exists = ctypes.get_last_error() == 183
        if not handle or exists:
            raise SystemExit(1)
        try:
            ENV.mkdir(parents=True, exist_ok=True)
            raise SystemExit(run_background())
        finally:
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle(handle)
    else:
        raise SystemExit(main())
