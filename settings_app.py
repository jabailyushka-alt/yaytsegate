"""Settings and launch rules for the Windows background profile switcher."""
import ctypes
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser

from PySide6.QtCore import QEasingCurve, QLockFile, QPropertyAnimation, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
    QSystemTrayIcon, QVBoxLayout, QWidget,
)

import automatic
import browser_cache
import catalog
import desktop
import gate
import global_mode
from gate import Closed, ENV, ROOT
import integration
from i18n import set_language, tr
from interface import ACCENT, MUTED, STYLE, TEXT, WARM, Dialog, Mascots, Menu, OnlineIndicator, icon, icon_button, reveal
import privacy_cleanup
import product
import updates
import routing_rules
import wfp

DISABLED = ENV / "setup-paused"


def label(text="", style=""):
    element = QLabel(text, objectName=style)
    element.setTextFormat(Qt.TextFormat.PlainText)
    return element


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


def show_dialog(parent, title, headline, details="", *, actions=None, default="close", danger=False):
    actions = actions or (("close", tr("Закрыть", "Close")),)
    dialog = Dialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(405)
    dialog.resize(480, 0)
    body = QVBoxLayout(dialog)
    body.setContentsMargins(25, 23, 25, 21)
    body.setSpacing(17)
    main = label(headline, "section")
    main.setWordWrap(True)
    body.addWidget(main)
    if details:
        content = label(details, "muted")
        content.setWordWrap(True)
        content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        if len(details) > 560:
            scroll = QScrollArea(widgetResizable=True)
            scroll.setMinimumHeight(170)
            scroll.setMaximumHeight(330)
            scroll.setWidget(content)
            body.addWidget(scroll)
        else:
            body.addWidget(content)
    row = QHBoxLayout()
    row.addStretch()
    for index, (key, title) in enumerate(actions, start=1):
        button = QPushButton(title)
        if danger and key == "yes":
            button.setObjectName("privacy")
        button.clicked.connect(lambda _checked=False, code=index: dialog.done(code))
        row.addWidget(button)
        if key == default:
            button.setDefault(True)
            button.setFocus()
    body.addLayout(row)
    result = dialog.exec()
    return actions[result - 1][0] if 0 < result <= len(actions) else None


def alert(parent, title, details):
    show_dialog(parent, title, title, details)


def confirm(parent, title, headline, details="", *, action=None, danger=False):
    action = action or tr("Продолжить", "Continue")
    return show_dialog(parent, title, headline, details,
                       actions=(("cancel", tr("Отмена", "Cancel")), ("yes", action)), default="cancel", danger=danger) == "yes"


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

    def __init__(self, parent, all_sites=False, exceptions=(), browser=None):
        super().__init__(parent)
        self.all_sites = all_sites
        self.exceptions = exceptions
        self.browser = browser

    def run(self):
        lock = QLockFile(str(automatic.PURGING))
        lock.setStaleLockTime(0)
        finished = self.finished_cache if self.browser else self.finished_cleanup
        if not lock.tryLock(0):
            finished.emit([], tr("Очистка уже выполняется.", "Cleanup is already running."))
            return
        try:
            if self.browser:
                report = browser_cache.clean(*self.browser, self.cleanup_progress.emit)
            else:
                report = privacy_cleanup.clear_local(self.cleanup_progress.emit, all_sites=self.all_sites,
                                                     exceptions=self.exceptions)
        except ValueError as error:
            finished.emit([], str(error))
        except (OSError, RuntimeError, subprocess.SubprocessError):
            finished.emit([], tr("Очистка прервалась. Запустите её повторно после закрытия приложений.", "Cleanup stopped. Close the apps and try again."))
        else:
            finished.emit(report, "")
        finally:
            lock.unlock()


class ConnectionWorker(QThread):
    report = Signal(str)

    def run(self):
        try:
            self.report.emit(integration.connection_report())
        except (OSError, ValueError, TypeError, KeyError):
            self.report.emit(tr("Не удалось прочитать состояние ", "Could not read the status of ") + product.NAME + ".")


class Window(QWidget):
    language_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(product.NAME)
        self.resize(770, 635)
        self.setMinimumSize(575, 485)
        self.catalog = []
        self.approved = set()
        self.priority = None
        self.shown = None
        self.controls = {}
        self.privacy_worker = None
        self.connection_worker = None
        self.catalog_stamp = None
        self.setting_up = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 29, 32, 19)
        layout.setSpacing(22)
        top = QHBoxLayout()
        top.setSpacing(12)
        mark = QLabel()
        mark.setPixmap(self.windowIcon().pixmap(38, 38))
        top.addWidget(mark)
        title = label(product.NAME, "title")
        title.setToolTip(f"{product.NAME} {product.VERSION}")
        top.addWidget(title)
        top.addStretch()
        top.addWidget(Mascots())
        open_web = icon_button("rules", tr("Правила", "Rules"), tr("Правила", "Rules"), style="action")
        open_web.clicked.connect(self.edit_rules)
        top.addWidget(open_web)
        self.language_button = icon_button("globe", tr("Switch to English", "Переключить на русский"),
                                           tr("EN", "RU"), color=MUTED)
        self.language_button.clicked.connect(self.switch_language)
        top.addWidget(self.language_button)
        layout.addLayout(top)

        header = QHBoxLayout()
        header.addWidget(label(tr("Серверы", "Servers"), "section"))
        self.count = label("", "muted")
        self.count.setToolTip(tr("Отмечено / всего серверов v2rayN", "Selected / total v2rayN servers"))
        header.addWidget(self.count)
        header.addStretch()
        self.search = QLineEdit(placeholderText=tr("Поиск", "Search"))
        self.search.addAction(icon("search", MUTED), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setMinimumWidth(162)
        self.search.setMaximumWidth(225)
        self.search.setClearButtonEnabled(True)
        self.search_timer = QTimer(self, interval=85, singleShot=True)
        self.search_timer.timeout.connect(self.reload)
        self.search.textChanged.connect(lambda: self.search_timer.start())
        header.addWidget(self.search)
        layout.addLayout(header)

        card = QFrame(objectName="rows")
        box = QVBoxLayout(card)
        box.setContentsMargins(6, 6, 6, 6)
        scroll = QScrollArea(widgetResizable=True)
        listing = QWidget(objectName="list")
        self.rows = QVBoxLayout(listing)
        self.rows.setContentsMargins(9, 0, 9, 0)
        self.rows.setSpacing(0)
        scroll.setWidget(listing)
        box.addWidget(scroll)
        layout.addWidget(card, 1)
        privacy = QFrame(objectName="privacyCard")
        privacy_layout = QVBoxLayout(privacy)
        privacy_layout.setContentsMargins(17, 13, 15, 13)
        privacy_layout.setSpacing(12)
        tools = QHBoxLayout()
        tools.setSpacing(10)
        privacy_icon = QLabel()
        privacy_icon.setPixmap(icon("shield", ACCENT).pixmap(20, 20))
        tools.addWidget(privacy_icon)
        tools.addWidget(label(tr("Данные", "Privacy"), "section"))
        tools.addStretch()
        self.cookies = QCheckBox(tr("Очистка cookies при запуске сайта", "Clear cookies on site launch"))
        self.cookies.setToolTip(tr("Действует при запуске из Gate, с учётом исключений.",
                                   "Applies to sites opened from Gate and respects exceptions."))
        self.cookies.clicked.connect(self.toggle_cookies)
        tools.addWidget(self.cookies)
        more = icon_button("more", tr("Управление данными", "Privacy options"), color=MUTED)
        menu = Menu(more)
        self.clear_data = menu.addAction(icon("trash"), tr("Очистить данные Claude", "Clear Claude data"),
                                         lambda: self.begin_cleanup(False))
        self.clear_all_cookies = menu.addAction(icon("cookie"), tr("Очистить все cookies", "Clear all cookies"),
                                                lambda: self.begin_cleanup(True))
        self.clear_cache = menu.addAction(icon("trash"), tr("Очистить кэш браузера", "Clear browser cache"), self.begin_cache)
        menu.addSeparator()
        self.exceptions = menu.addAction(icon("shield"), tr("Исключения", "Exceptions"), self.edit_exceptions)
        more.clicked.connect(lambda: menu.popup(more.mapToGlobal(more.rect().bottomLeft())))
        tools.addWidget(more)
        privacy_layout.addLayout(tools)
        self.progress_panel = QWidget(objectName="progressPanel")
        loading = QVBoxLayout(self.progress_panel)
        loading.setContentsMargins(0, 4, 0, 0)
        loading.setSpacing(6)
        caption = QHBoxLayout()
        self.progress_label = label("", "detail")
        self.progress_label.setWordWrap(True)
        self.progress_count = label("", "active")
        caption.addWidget(self.progress_label, 1)
        caption.addWidget(self.progress_count)
        loading.addLayout(caption)
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setAccessibleName(tr("Ход очистки", "Cleanup progress"))
        self.progress_animation = QPropertyAnimation(self.progress_bar, b"value", self)
        self.progress_animation.setDuration(170)
        self.progress_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        loading.addWidget(self.progress_bar)
        self.progress_panel.hide()
        privacy_layout.addWidget(self.progress_panel)
        layout.addWidget(privacy)
        footer = QHBoxLayout()
        self.footer = label("", "detail")
        self.footer.setWordWrap(True)
        footer.addWidget(self.footer, 1)
        self.diagnose = icon_button("activity", tr("Диагностика", "Diagnostics"), color=MUTED)
        self.diagnose.clicked.connect(self.check_connection)
        footer.addWidget(self.diagnose)
        self.undo = icon_button("power", tr("Настроить v2rayN", "Set up v2rayN"), color=MUTED)
        self.undo.clicked.connect(self.change_setup)
        footer.addWidget(self.undo)
        layout.addLayout(footer)
        self.timer = QTimer(self, interval=1300)
        self.timer.timeout.connect(self.reload)
        self.timer.start()
        self.refresh_exceptions()
        self.reload()

    def busy(self):
        return self.setting_up or any(worker and worker.isRunning()
                                      for worker in (self.privacy_worker, self.connection_worker))

    def switch_language(self):
        if self.busy():
            return
        try:
            selected = tr("en", "ru")
            set_language(selected)
        except OSError as error:
            alert(self, product.NAME, str(error))
            return
        self.language_changed.emit(selected)

    def check_connection(self):
        self.diagnose.setEnabled(False)
        self.diagnose.setToolTip(tr("Проверяю…", "Checking…"))
        self.connection_worker = ConnectionWorker(self)
        self.connection_worker.report.connect(self.show_connection_report)
        self.connection_worker.finished.connect(self.connection_check_finished)
        self.connection_worker.start()

    def edit_rules(self):
        try:
            rules = routing_rules.load()
        except (OSError, ValueError, KeyError, TypeError) as error:
            alert(self, tr("Правила", "Rules"), str(error))
            return
        dialog = Dialog(self)
        dialog.setWindowTitle(tr("Правила", "Rules"))
        dialog.resize(655, 448)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(26, 23, 26, 22)
        layout.setSpacing(15)
        summary = label(tr("Сайты с правилами открывай здесь или из трея.",
                           "Open sites with rules here or from the tray."), "detail")
        summary.setWordWrap(True)
        layout.addWidget(summary)
        items = QListWidget()
        layout.addWidget(items, 1)
        add_site = icon_button("plus", tr("Добавить сайт", "Add site"), tr("Сайт", "Site"), style="action")
        add_app = icon_button("app", tr("Добавить приложение", "Add app"), tr("Приложение", "App"), style="action")
        first = QHBoxLayout()
        first.addWidget(add_site)
        first.addWidget(add_app)
        protect = QPushButton(tr("Защита загрузок", "Protect downloads"), objectName="quiet")
        protect.clicked.connect(self.edit_protected_apps)
        first.addWidget(protect)
        first.addStretch()
        layout.addLayout(first)
        actions = QHBoxLayout()
        open_item = icon_button("open", tr("Открыть", "Open"), tr("Открыть", "Open"), style="action")
        edit = icon_button("edit", tr("Изменить", "Edit"))
        remove = icon_button("trash", tr("Удалить", "Delete"))
        for button in (open_item, edit, remove):
            actions.addWidget(button)
        actions.addStretch()
        done = QPushButton(tr("Закрыть", "Close"), objectName="quiet")
        actions.addWidget(done)
        layout.addLayout(actions)
        profile_names = {row.id: row.name for row in self.catalog if row.approval in self.approved}

        def redraw(select=None):
            items.clear()
            for rule in rules:
                route = profile_names.get(rule.profile, tr("Профиль недоступен", "Profile unavailable")) if rule.profile else tr("Общий выбор", "Default selection")
                item = QListWidgetItem(icon("globe" if rule.kind == "site" else "app", MUTED),
                                       f"{rule.name}  ·  {route}")
                item.setToolTip(rule.target if rule.kind != "package" else tr("Приложение Windows", "Windows app"))
                item.setData(Qt.ItemDataRole.UserRole, rule.id)
                items.addItem(item)
                if rule.id == select:
                    items.setCurrentItem(item)
            update_buttons()

        def selected():
            item = items.currentItem()
            return next((rule for rule in rules if item and rule.id == item.data(Qt.ItemDataRole.UserRole)), None)

        def update_buttons():
            available = selected() is not None
            for button in (open_item, edit, remove):
                button.setEnabled(available)

        def persist(candidate, chosen=None):
            try:
                routing_rules.save(candidate)
            except (ValueError, OSError) as error:
                alert(dialog, tr("Правила", "Rules"), str(error))
                return False
            rules[:] = candidate
            redraw(chosen)
            return True

        def configure(kind, existing=None):
            entry = Dialog(dialog)
            entry.setWindowTitle(tr("Настройка сайта", "Site rule") if kind == "site" else tr("Настройка приложения", "App rule"))
            entry.resize(495, 280)
            form = QVBoxLayout(entry)
            form.setContentsMargins(25, 22, 25, 22)
            form.setSpacing(13)
            name = QLineEdit(existing.name if existing else "", placeholderText=tr("Название", "Name"))
            form.addWidget(name)
            if kind != "package":
                form.addWidget(label(tr("Адрес сайта", "Website address") if kind == "site" else tr("Исполняемый файл", "Executable file"), "detail"))
                target = QLineEdit(existing.target if existing else "",
                                   placeholderText="example.com" if kind == "site" else tr("Выбери файл .exe", "Choose an .exe file"))
                path_line = QHBoxLayout()
                path_line.addWidget(target, 1)
                if kind == "app":
                    browse = QPushButton(tr("Выбрать", "Browse"))
                    def pick():
                        path, _ = QFileDialog.getOpenFileName(entry, tr("Исполняемый файл", "Executable file"), str(Path.home()),
                                                             tr("Приложения (*.exe)", "Applications (*.exe)"))
                        if path:
                            target.setText(path)
                    browse.clicked.connect(pick)
                    path_line.addWidget(browse)
                form.addLayout(path_line)
            form.addWidget(label(tr("Профиль v2rayN", "v2rayN profile"), "detail"))
            profile = QComboBox()
            profile.addItem(tr("Общий выбор", "Default selection"), None)
            for profile_id, title in profile_names.items():
                profile.addItem(title, profile_id)
            if existing and existing.profile:
                if profile.findData(existing.profile) < 0:
                    profile.addItem(tr("Профиль недоступен", "Profile unavailable"), existing.profile)
                profile.setCurrentIndex(profile.findData(existing.profile))
            form.addWidget(profile)
            buttons = QHBoxLayout()
            buttons.addStretch()
            cancel = QPushButton(tr("Отмена", "Cancel"), objectName="quiet")
            cancel.clicked.connect(entry.reject)
            accept = QPushButton(tr("Сохранить", "Save"), objectName="primary")
            buttons.addWidget(cancel)
            buttons.addWidget(accept)
            form.addLayout(buttons)
            def store_rule():
                try:
                    rule = routing_rules.make_rule(
                        kind, name.text(), existing.target if kind == "package" else target.text(),
                        profile.currentData(), existing.id if existing else None,
                    )
                except (ValueError, OSError) as error:
                    alert(entry, tr("Правило", "Rule"), str(error))
                    return
                updated = [rule if item.id == rule.id else item for item in rules] if existing else [*rules, rule]
                if persist(updated, rule.id):
                    entry.accept()
            accept.clicked.connect(store_rule)
            entry.exec()

        add_site.clicked.connect(lambda: configure("site"))
        add_app.clicked.connect(lambda: configure("app"))
        edit.clicked.connect(lambda: configure(selected().kind, selected()) if selected() else None)
        remove.clicked.connect(lambda: persist([rule for rule in rules if rule != selected()]) if selected() else None)
        open_item.clicked.connect(lambda: launch_rule(selected().id) if selected() else None)
        items.itemSelectionChanged.connect(update_buttons)
        items.itemDoubleClicked.connect(lambda item: launch_rule(item.data(Qt.ItemDataRole.UserRole)))
        done.clicked.connect(dialog.accept)
        redraw()
        dialog.exec()

    def edit_protected_apps(self):
        dialog = Dialog(self)
        dialog.setWindowTitle(tr("Защита загрузок", "Protect downloads"))
        dialog.resize(510, 310)
        layout = QVBoxLayout(dialog)
        help_text = label(tr("Gate сохраняет текущий прокси, пока работают выбранные программы. Яйцетюб из стандартной папки установок защищён автоматически.",
                             "Gate keeps the current proxy while these apps run. Yaytsatube in its default installation folder is protected automatically."), "detail")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        entries = QListWidget()
        layout.addWidget(entries)
        try:
            entries.addItems(automatic.read_json(global_mode.PROTECTED) if global_mode.PROTECTED.exists() else [])
        except (OSError, ValueError, TypeError) as error:
            alert(self, dialog.windowTitle(), str(error))
            return
        row = QHBoxLayout()
        layout.addLayout(row)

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

        def save_apps():
            try:
                automatic.write_json(global_mode.PROTECTED, [entries.item(i).text() for i in range(entries.count())])
            except OSError as error:
                alert(dialog, dialog.windowTitle(), str(error))
                return
            dialog.accept()

        for caption, handler in ((tr("Добавить", "Add"), add),
                                 (tr("Убрать", "Remove"), lambda: entries.takeItem(entries.currentRow())),
                                 (tr("Сохранить", "Save"), save_apps)):
            button = QPushButton(caption)
            button.clicked.connect(handler)
            row.addWidget(button)
        dialog.exec()

    def show_connection_report(self, report):
        if show_dialog(self, tr("Диагностика", "Diagnostics"), tr("Подключение к Claude", "Claude connection"), report,
                       actions=(("copy", tr("Скопировать отчёт", "Copy report")), ("close", tr("Закрыть", "Close")))) == "copy":
            QApplication.clipboard().setText(report)

    def connection_check_finished(self):
        self.diagnose.setEnabled(True)
        self.diagnose.setToolTip(tr("Диагностика", "Diagnostics"))

    def edit_exceptions(self):
        dialog = Dialog(self)
        dialog.setWindowTitle(tr("Исключения для cookies", "Cookie exceptions"))
        dialog.resize(430, 335)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(25, 22, 25, 22)
        layout.setSpacing(14)
        copy = label(tr("Исключения действуют при общей очистке и включают поддомены.", "Exceptions cover subdomains."), "detail")
        copy.setWordWrap(True)
        layout.addWidget(copy)
        items = QListWidget()
        layout.addWidget(items, 1)
        try:
            items.addItems(list(privacy_cleanup.cookie_exceptions()))
        except (ValueError, OSError) as error:
            alert(self, tr("Исключения", "Exceptions"), str(error))
            return
        edit = QHBoxLayout()
        domain = QLineEdit(placeholderText=tr("Например, higgsfield.ai", "example.com"))
        edit.addWidget(domain, 1)
        add = QPushButton(tr("Добавить", "Add"))
        edit.addWidget(add)
        layout.addLayout(edit)
        actions = QHBoxLayout()
        remove = icon_button("trash", tr("Удалить выбранное", "Remove selection"))
        remove.setEnabled(False)
        actions.addWidget(remove)
        actions.addStretch()
        save_button = QPushButton(tr("Сохранить", "Save"), objectName="primary")
        actions.addWidget(save_button)
        layout.addLayout(actions)

        def add_site():
            try:
                value = privacy_cleanup.normalize_exception(domain.text())
            except ValueError as error:
                alert(dialog, tr("Исключения", "Exceptions"), str(error))
                return
            if not items.findItems(value, Qt.MatchFlag.MatchExactly):
                items.addItem(value)
                items.sortItems()
            domain.clear()

        def save_sites():
            try:
                privacy_cleanup.save_exceptions(items.item(index).text() for index in range(items.count()))
            except (OSError, ValueError) as error:
                alert(dialog, tr("Исключения", "Exceptions"), str(error))
                return
            dialog.accept()

        items.itemSelectionChanged.connect(lambda: remove.setEnabled(bool(items.selectedItems())))
        remove.clicked.connect(lambda: items.takeItem(items.currentRow()) if items.currentRow() >= 0 else None)
        add.clicked.connect(add_site)
        domain.returnPressed.connect(add_site)
        save_button.clicked.connect(save_sites)
        dialog.exec()
        self.refresh_exceptions()

    def refresh_exceptions(self):
        try:
            count = len(privacy_cleanup.cookie_exceptions())
        except (OSError, ValueError):
            count = None
        caption = tr("Исключения", "Exceptions")
        self.exceptions.setText(f"{caption} · {count}" if count else caption)

    def reload(self):
        self.show_integration()
        try:
            folder = ROOT / "guiConfigs"
            stamp = (ROOT, *((path.stat().st_mtime_ns, path.stat().st_size) if path.exists() else None
                            for path in (folder / "guiNDB.db", folder / "guiNDB.db-wal")))
            if stamp != self.catalog_stamp:
                self.catalog = catalog.profiles(ROOT)
                self.catalog_stamp = stamp
            self.approved, self.priority = automatic.preferences(self.catalog)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
            self.footer.setText(tr("Список v2rayN недоступен", "v2rayN servers unavailable"))
            return
        background = worker_status()
        if self.privacy_worker and self.privacy_worker.isRunning():
            self.footer.setText(tr("Очистка данных…", "Cleaning data…"))
        elif background.get("mode") == "global" and background.get("issue"):
            self.footer.setText(tr("Проверь подключение", "Check the connection"))
        elif background.get("mode") == "global":
            self.footer.setText(tr("Системный прокси v2rayN", "v2rayN system proxy"))
        else:
            self.footer.setText(tr("Автопереключение выключено", "Auto-switching inactive"))
        self.render()
        delay = background.get("delay", {})
        issues = background.get("issues", {})
        active = background.get("active")
        for id, meta in self.controls.items():
            item_delay = delay.get(id)
            issue = automatic.failure(issues.get(id))
            online = id == active
            meta.set_online(online)
            if online:
                meta.setText("")
                issue = tr("Активный профиль", "Active profile")
            elif item_delay is not None:
                meta.setText(f"{item_delay} {tr('мс', 'ms')}")
            elif issue:
                meta.setText(tr("Проверка…", "Checking…") if issues[id] == "pending" else tr("Ошибка проверки", "Check failed"))
            else:
                meta.setText("")
            meta.setToolTip(issue)
            meta.setAccessibleName(issue)

    def show_integration(self):
        try:
            record = integration.state()
        except (OSError, ValueError):
            record = None
        enabled = bool(record and record.get("ready") and record.get("mode") == "global")
        self.cookies.setEnabled(enabled and not (self.privacy_worker and self.privacy_worker.isRunning()))
        try:
            checked = bool(global_mode.clean_before_web())
        except (OSError, ValueError, AttributeError):
            checked = False
        self.cookies.setChecked(checked)
        setup_label = tr("Отключить интеграцию", "Disconnect v2rayN") if record else tr("Настроить v2rayN", "Set up v2rayN")
        self.undo.setToolTip(setup_label)
        self.undo.setAccessibleName(setup_label)
        self.undo.setIcon(icon("power", ACCENT if enabled else MUTED))
        self.language_button.setEnabled(not self.busy())

    def toggle_cookies(self, checked):
        try:
            if checked and not confirm(self, tr("Автоматическая очистка", "Automatic cleanup"), tr("Очищать cookies перед запуском сайта?", "Clear cookies before opening a site?"),
                                       product.NAME + tr(" закроет браузер по умолчанию и удалит cookies всех сайтов, кроме исключений. На остальных сайтах может понадобиться войти снова.", " will close the default browser and delete cookies for sites outside your exceptions. You may need to sign in again."),
                                       action=tr("Включить", "Enable")):
                self.reload()
                return
            automatic.write_json(global_mode.OPTIONS, {"clear_before_web": checked})
        except (OSError, ValueError, RuntimeError) as error:
            alert(self, "Cookies", str(error))
        self.reload()

    def begin_cleanup(self, all_sites):
        if self.privacy_worker and self.privacy_worker.isRunning():
            return
        try:
            exceptions = privacy_cleanup.cookie_exceptions() if all_sites else ()
        except (OSError, ValueError) as error:
            alert(self, tr("Исключения", "Exceptions"), str(error))
            return
        title = tr("Очистить все cookies", "Clear all cookies") if all_sites else tr("Очистить данные Claude", "Clear Claude data")
        headline = tr("Удалить cookies всех сайтов в найденных профилях?", "Delete cookies from the detected browser profiles?") if all_sites else tr("Удалить локальные данные Claude?", "Clear local Claude data?")
        detail = (tr("Браузеры закроются. После очистки придётся заново войти на сайты.", "Your browsers will close. You may need to sign in to sites again.")
                  if all_sites else tr("Браузеры закроются, а локальный профиль Claude Desktop будет сброшен.", "Your browsers will close and the local Claude Desktop profile will be reset."))
        if exceptions:
            detail += tr(" Cookies сайтов из списка исключений сохранятся.", " Cookies for sites in your exceptions will be kept.")
        if not confirm(self, title, headline, detail + tr(" Сохрани незавершённую работу перед очисткой.", " Save your work before clearing this data."),
                       action=tr("Очистить", "Clear"), danger=True):
            return
        self.start_cleanup(PrivacyWorker(self, all_sites, exceptions))

    def begin_cache(self):
        if self.busy():
            return
        title = tr("Очистить кэш браузера", "Clear browser cache")
        try:
            browsers = browser_cache.browsers()
        except OSError as error:
            alert(self, title, str(error))
            return
        if not browsers:
            alert(self, title, tr("Браузеры не найдены.", "No browsers were found."))
            return
        dialog = Dialog(self)
        dialog.setWindowTitle(title)
        dialog.setMinimumWidth(420)
        layout = QVBoxLayout(dialog)
        copy = label(tr("Выбери браузер и закрой его окна после окончания загрузок. Gate очистит HTTP-кэш и сохранит исключения Claude. История, cookies и пароли сохранятся.",
                        "Choose a browser and close its windows after downloads finish. Gate clears the HTTP cache and keeps Claude exceptions. History, cookies and passwords are kept."), "detail")
        copy.setWordWrap(True)
        layout.addWidget(copy)
        selection = QComboBox()
        for browser, executable in browsers:
            selection.addItem(browser.name, (browser, executable))
        layout.addWidget(selection)
        button = QPushButton(tr("Очистить", "Clear"), objectName="privacy")
        button.clicked.connect(dialog.accept)
        layout.addWidget(button)
        if dialog.exec():
            self.start_cleanup(PrivacyWorker(self, browser=selection.currentData()))

    def start_cleanup(self, worker):
        self.clear_data.setEnabled(False)
        self.clear_all_cookies.setEnabled(False)
        self.clear_cache.setEnabled(False)
        self.exceptions.setEnabled(False)
        self.undo.setEnabled(False)
        self.progress_panel.show()
        self.show_progress(0, 0, tr("Подготавливаю очистку…", "Preparing cleanup…"))
        self.privacy_worker = worker
        self.privacy_worker.cleanup_progress.connect(self.show_progress)
        self.privacy_worker.finished_cleanup.connect(self.cleanup_result)
        self.privacy_worker.finished_cache.connect(self.cache_result)
        self.privacy_worker.finished.connect(self.after_cleanup)
        self.privacy_worker.start()
        self.reload()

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
        self.clear_data.setEnabled(True)
        self.clear_all_cookies.setEnabled(True)
        self.clear_cache.setEnabled(True)
        self.exceptions.setEnabled(True)
        self.undo.setEnabled(True)
        self.reload()

    def cache_result(self, result, error):
        title = tr("Кэш браузера", "Browser cache")
        if error:
            self.show_progress(0, 1, tr("Очистка не завершилась", "Cleanup failed"))
            alert(self, title, error)
            return
        completed, total, removed, skipped = result
        detail = tr(f"Профилей обработано {completed} из {total}.", f"Processed {completed} of {total} profiles.")
        if removed:
            detail += tr(f" Удалено записей HTTP-кэша {removed}.", f" Removed {removed} HTTP cache entries.")
        if skipped:
            detail += tr(f" Пропущено недоступных или неизвестных записей {skipped}.",
                         f" Skipped {skipped} unavailable or unrecognized entries.")
        if completed < total:
            detail += tr(" В оставшихся профилях выборочную очистку подтвердить не удалось.",
                         " Selective cleanup could not be confirmed for the remaining profiles.")
        self.show_progress(completed, total, detail)
        alert(self, title, detail)

    def cleanup_result(self, results, error):
        if error:
            self.show_progress(0, 1, tr("Очистка не завершилась", "Cleanup failed"))
        detail = []
        for row in results:
            heading = row.name
            if row.profiles:
                heading += tr(f" · профилей {row.profiles}", f" · {row.profiles} profiles")
            if row.cookies:
                heading += tr(f" · удалено cookies {row.cookies}", f" · {row.cookies} cookies cleared")
            detail.append(heading + ("\n" + row.note if row.note else tr("\nОчистка завершена.", "\nCleanup complete.")))
        message = error or (tr("Очистка завершилась с замечаниями.", "Cleanup finished with issues.") if any(not row.complete for row in results)
                            else tr("Очистка завершена.", "Cleanup complete."))
        actions = (("close", tr("Закрыть", "Close")),)
        if any(not row.complete and row.name not in {"Claude Desktop", "Internet Explorer"} for row in results):
            actions = (("site", tr("Очистка данных сайта в браузере", "Clear site data in your browser")), *actions)
        if show_dialog(self, tr("Данные Claude", "Claude data"), message, "\n\n".join(detail), actions=actions) == "site":
            webbrowser.open(privacy_cleanup.SITE_HELP)

    def closeEvent(self, event):
        if self.busy():
            event.ignore()
            return
        super().closeEvent(event)

    def change_setup(self):
        if not integration.state():
            self.first_run()
            return
        if not confirm(self, tr("Интеграция v2rayN", "v2rayN integration"), tr("Отключить автоматическое переключение?", "Turn off automatic switching?"),
                       action=tr("Отключить", "Turn off"), danger=True):
            return
        try:
            DISABLED.touch()
            integration.rollback()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            alert(self, tr("Правила Windows", "Windows rules"), str(error))
        self.reload()

    def first_run(self):
        global ROOT
        if not gate.valid_v2ray(ROOT):
            chosen, _ = QFileDialog.getOpenFileName(
                self, tr("Где находится v2rayN.exe?", "Locate v2rayN.exe"), str(Path.home()), "v2rayN (v2rayN.exe)")
            root = Path(chosen).parent if chosen else None
            if not root or not gate.valid_v2ray(root):
                self.footer.setText(tr("Укажи папку установленного v2rayN, чтобы завершить настройку.", "Choose the v2rayN installation folder to finish setup."))
                return
            gate.V2RAY_PATH.write_text(str(root), encoding="utf-8")
            ROOT = root
        env = QApplication.instance()
        self.setting_up = True
        self.language_button.setEnabled(False)
        self.footer.setText(tr("Windows настраивает переключение профилей…", "Setting up profile switching…"))
        env.processEvents()
        try:
            exe = Path(sys.executable).resolve()
            integration.prepare_global(ROOT, exe)
            DISABLED.unlink(missing_ok=True)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            report = integration.setup_report(error)
            choice = show_dialog(self, tr("Настройка ", "Set up ") + product.NAME, tr("Настройка не завершилась", "Setup failed"), str(error),
                                 actions=(("copy", tr("Скопировать отчёт", "Copy report")), ("close", tr("Закрыть", "Close"))))
            if choice == "copy":
                QApplication.clipboard().setText(report)
        finally:
            self.setting_up = False
        self.reload()

    def update_profile(self, row, selected, *, priority=False):
        approved = self.approved.copy()
        first = self.priority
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
            self.shown = None
        self.reload()

    def render(self):
        query = self.search.text().strip().casefold()
        signature = (tuple(self.catalog), frozenset(self.approved), self.priority, query)
        if signature == self.shown:
            return
        self.shown = signature
        while self.rows.count():
            item = self.rows.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self.controls.clear()
        self.count.setText(f"{sum(row.approval in self.approved for row in self.catalog)} / {len(self.catalog)}")
        displayed = 0
        for row in sorted(self.catalog, key=lambda row: (row.approval != self.priority, row.approval not in self.approved)):
            if query and query not in f"{row.name} {row.address} {row.port} {row.group}".casefold():
                continue
            displayed += 1
            frame = QFrame(objectName="row")
            line = QHBoxLayout(frame)
            frame.setMinimumHeight(56)
            line.setContentsMargins(10, 9, 10, 9)
            line.setSpacing(11)
            checked = row.approval in self.approved
            check = QCheckBox()
            check.setAccessibleName(tr(f"Использовать сервер {row.name}", f"Use server {row.name}"))
            check.setToolTip(tr("Использовать сервер", "Use server"))
            check.setChecked(checked)
            check.setEnabled(bool(row.id))
            check.toggled.connect(lambda state, item=row: self.update_profile(item, state))
            line.addWidget(check)
            address = f"{row.address}:{row.port}" if row.port else row.address
            line.addWidget(ServerName(row.name, f"{row.name}\n{address}".strip()), 1)
            transport = f"{row.port} · {row.transport}" if row.port else tr("Группа", "Group")
            endpoint = label(transport, "muted")
            endpoint.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            line.addWidget(endpoint)
            if not row.id:
                line.addWidget(label(tr("Не поддерживается", "Unsupported"), "detail"))
            else:
                self.controls[row.id] = OnlineIndicator()
                self.controls[row.id].setMinimumWidth(30)
                self.controls[row.id].setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                line.addWidget(self.controls[row.id])
                first = row.approval == self.priority
                tip = tr("Убрать приоритет", "Remove priority") if first else tr("Сделать приоритетным", "Set as priority")
                star = icon_button("star", tip, style="priority", color=MUTED)
                if first:
                    star.setIcon(icon("star", WARM, filled=True))
                star.setAccessibleName(tr(f"Приоритет для {row.name}", f"Priority for {row.name}"))
                star.setCheckable(True)
                star.setChecked(first)
                star.setEnabled(checked)
                star.toggled.connect(lambda state, item=row: self.update_profile(item, state, priority=True))
                line.addWidget(star)
            self.rows.addWidget(frame)
        if not displayed:
            self.rows.addWidget(label(tr("Серверы не найдены.", "No servers found"), "muted"))
        self.rows.addStretch()


def open_rule(rule_id):
    try:
        record = integration.state()
        if not record or not record.get("ready") or record.get("mode") != "global":
            raise Closed(tr("Сперва заверши настройку ", "Finish setting up ") + product.NAME + ".")
        rule = routing_rules.find(rule_id)
        selected = global_mode.prepare(ROOT, rule.profile)
        if rule.kind == "site":
            if global_mode.clean_before_web():
                lock = QLockFile(str(automatic.PURGING))
                lock.setStaleLockTime(0)
                if not lock.tryLock(0):
                    raise Closed(tr("Дождись окончания другой очистки.", "Wait for the current cleanup to finish."))
                try:
                    global_mode.clean_browser_before_web()
                finally:
                    lock.unlock()
            if catalog.selected(ROOT) != selected:
                raise Closed(tr("Активный профиль v2rayN изменился. Открой сайт ещё раз.", "The active v2rayN profile changed. Open the site again."))
            global_mode.system_proxy(ROOT)
            os.startfile(rule.target)
        elif rule.kind == "package":
            desktop.activate("")
        else:
            executable = routing_rules.executable(rule.target)
            subprocess.Popen([executable], cwd=Path(executable).parent)
    except (OSError, Closed, ValueError, KeyError, sqlite3.Error) as error:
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
    return "ClaudeGate.Settings." + hashlib.blake2s(user_directory, digest_size=8).hexdigest()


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
                tr(f"Перезапустить Gate и установить {pending.tag[1:]}?",
                   f"Restart Gate and install {pending.tag[1:]}?"),
                action=tr("Перезапустить и обновить", "Restart and update")):
            return
        try:
            updates.schedule(pending)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            alert(None, product.NAME, str(error))

    update_action = menu.addAction("", restart_for_update)
    update_action.setVisible(False)

    def available(pending):
        nonlocal update
        update = pending
        update_action.setVisible(pending is not None)
        if pending:
            translate_menu()
            tray.showMessage(product.NAME,
                             tr(f"Доступна версия {pending.tag[1:]}. Нажми, чтобы перезапустить и обновить Gate.",
                                f"Version {pending.tag[1:]} is ready. Click to restart and update Gate."))

    def translate_menu():
        settings.setText(tr("Открыть настройки", "Open settings"))
        rules.setTitle(tr("Правила", "Rules"))
        if update:
            update_action.setText(tr(f"Перезапустить и обновить до {update.tag[1:]}",
                                     f"Restart and update to {update.tag[1:]}"))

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
    assets = Path(__file__).parent
    font = QFontDatabase.addApplicationFont(str(assets / "assets" / "Inter.ttf"))
    families = QFontDatabase.applicationFontFamilies(font) if font >= 0 else []
    app.setFont(QFont(families[0] if families else "Segoe UI", 10))
    palette = app.palette()
    for role, color in ((QPalette.ColorRole.Window, "#191918"), (QPalette.ColorRole.WindowText, TEXT),
                        (QPalette.ColorRole.Base, "#212120"), (QPalette.ColorRole.Text, TEXT),
                        (QPalette.ColorRole.Button, "#272725"), (QPalette.ColorRole.ButtonText, TEXT),
                        (QPalette.ColorRole.Highlight, "#455846"), (QPalette.ColorRole.HighlightedText, TEXT)):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setWindowIcon(icon("brand"))
    app.setStyleSheet(STYLE.replace("CHECK_PATH", (assets / "checked.png").as_posix()))
    return app


class RelayWorker(QThread):
    update_available = Signal(object)

    def run(self):
        global_mode.run()


def run_background():
    app = create_application()
    app.setQuitOnLastWindowClosed(False)
    worker = RelayWorker()
    tray, menu = system_tray(app, worker)
    worker.finished.connect(lambda: app.exit(1), Qt.ConnectionType.QueuedConnection)
    worker.start()
    threading.Thread(target=updates.watch, args=(Path(sys.executable).resolve(), worker.update_available.emit),
                     daemon=True).start()
    return app.exec()


def apply_update(*, relocating=False):
    lock = QLockFile(str(ENV / "settings.lock"))
    lock.setStaleLockTime(0)
    if automatic.PURGING.exists() or not lock.tryLock(0):
        return 2
    try:
        record = integration.state()
        if not record or not record.get("ready") or (record.get("mode") != "global" and not relocating):
            return 2
        installed = updates.version(record.get("version", "0.0.0"))
        incoming = updates.version(product.VERSION)
        if installed > incoming or (installed == incoming and not relocating):
            return 2
        integration.prepare_global(ROOT, Path(sys.executable).resolve())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        integration.setup_report(error)
        return 1
    finally:
        lock.unlock()
    return 0


def main():
    app = create_application()
    args = sys.argv[1:]
    ENV.mkdir(parents=True, exist_ok=True)
    if args == ["--apply-update"]:
        return apply_update()
    if args == ["--apply-install-location"]:
        return apply_update(relocating=True)
    if len(args) == 2 and args[0] == "--open-rule":
        return open_rule(args[1])
    if args in (["--open-web"], ["--open-desktop"]):
        return open_rule("claude-web" if args[0] == "--open-web" else "claude-desktop")
    if args in (["--desktop-apply"], ["--desktop-undo"]):
        wfp.update(args[0] == "--desktop-apply")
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
        dark = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(widget.winId())), 20,
                                                  ctypes.byref(dark), ctypes.sizeof(dark))
        reveal(widget)

    def refresh_language(_selected):
        nonlocal window
        previous = window
        window = Window()
        window.language_changed.connect(refresh_language)
        window.setGeometry(previous.geometry())
        window.search.setText(previous.search.text())
        show_window(window)
        previous.timer.stop()
        previous.close()
        previous.deleteLater()

    if not verify:
        settings_listener = listen_for_settings(app, lambda: window)
        window.language_changed.connect(refresh_language)
    show_window(window)
    if verify:
        QTimer.singleShot(100, lambda: app.exit(0 if window.catalog and window.grab().save(args[1]) else 1))
    elif args == ["--first-run"] or (getattr(sys, "frozen", False) and not integration.state() and not DISABLED.exists()):
        QTimer.singleShot(0, window.first_run)
    return app.exec()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--browser-policy-plan":
        try:
            integration.run_browser_plan(sys.argv[2])
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            raise SystemExit(1)
    elif sys.argv[1:] == ["--remove-legacy-desktop"]:
        try:
            integration.ps(integration.legacy_firewall_rules() + "$rules | Disable-NetFirewallRule",
                           tr("Отключение старых правил Claude Desktop", "Removing legacy Claude Desktop rules"))
        except OSError:
            raise SystemExit(1)
    elif sys.argv[1:] in (["--network-rule-on"], ["--network-rule-off"]):
        try:
            wfp.update(sys.argv[1] == "--network-rule-on")
        except (OSError, Closed):
            raise SystemExit(1)
    elif sys.argv[1:] == ["--background"]:
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        mutex = kernel.CreateMutexW
        mutex.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        mutex.restype = wintypes.HANDLE
        handle = mutex(None, False, r"Local\ClaudeGate.Background")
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
