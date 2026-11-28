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

from PySide6.QtCore import QLockFile, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QFont, QFontDatabase, QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QProgressBar, QPushButton, QScrollArea, QSystemTrayIcon, QVBoxLayout, QWidget,
)

import automatic
import catalog
import desktop
import gate
import global_mode
from gate import Closed, ENV, ROOT
import integration
import privacy_cleanup
import product
import updates
import routing_rules
import wfp

STYLE = """
QWidget { background: #15181f; color: #eef1f8; font-size: 13px; }
QLabel { background: transparent; }
QLabel#title { font-size: 32px; font-weight: 700; }
QLabel#section { font-size: 16px; font-weight: 650; }
QLabel#muted { color: #b1bacd; }
QLabel#detail { color: #aab4c9; font-size: 12px; }
QLabel#active { color: #a7e2cf; font-size: 12px; font-weight: 600; }
QLabel#status { color: #bce6da; background: #203032; padding: 5px 10px; border-radius: 8px; font-size: 12px; }
QFrame#rows, QFrame#privacyCard { background: #1c212b; border: 1px solid #31394a; border-radius: 16px; }
QFrame#row { background: #1c212b; border: none; border-bottom: 1px solid #2c3443; }
QFrame#row:hover { background: #232a39; }
QWidget#list, QScrollArea { background: #1c212b; border: none; }
QWidget#options, QWidget#progressPanel { background: transparent; }
QPushButton { background: #293245; border: 1px solid #3b4861; border-radius: 8px; padding: 8px 12px; font-weight: 600; }
QPushButton:hover { background: #36425a; }
QPushButton:disabled { color: #929db1; background: #202632; border-color: #343e50; }
QPushButton:focus, QLineEdit:focus { border-color: #afc6ff; }
QPushButton#quiet { background: transparent; border-color: transparent; color: #b8c4da; padding: 5px; }
QPushButton#quiet:hover { background: #232a39; color: #eef1f8; }
QPushButton#quiet:focus { border-color: #afc6ff; }
QPushButton#priority { color: #acb5c8; background: transparent; border-color: transparent; padding: 3px; font-size: 19px; }
QPushButton#priority:hover { background: #303a4d; color: #f0d19b; }
QPushButton#priority:checked { color: #f0d19b; }
QPushButton#priority:disabled { color: #657085; }
QPushButton#privacy { color: #ffd4c9; background: #352935; border-color: #533c4c; }
QPushButton#privacy:hover { background: #453241; }
QPushButton#privacy:disabled { background: #262530; border-color: #393344; color: #ad9fab; }
QLineEdit { background: #1c212b; border: 1px solid #3a4459; border-radius: 8px; padding: 8px 11px; selection-background-color: #465c95; }
QComboBox { background: #1c212b; border: 1px solid #3a4459; border-radius: 8px; padding: 8px 11px; }
QListWidget { background: #1c212b; border: 1px solid #3a4459; border-radius: 8px; outline: none; }
QListWidget::item { padding: 8px; }
QListWidget::item:selected { background: #354765; color: #ffffff; }
QCheckBox { background: transparent; padding: 3px 2px; }
QCheckBox::indicator { width: 18px; height: 18px; border: 1px solid #74809a; border-radius: 5px; background: #222936; }
QCheckBox::indicator:checked { background: #bbccff; border-color: #bbccff; image: url("CHECK_PATH"); }
QCheckBox::indicator:disabled { background: #262c38; border-color: #50596e; }
QCheckBox:focus { border: 1px solid #afc6ff; border-radius: 6px; }
QScrollBar:vertical { width: 8px; background: #1c212b; margin: 3px; }
QScrollBar::handle:vertical { background: #596782; min-height: 30px; border-radius: 3px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QProgressBar { background: #2a3345; border: none; border-radius: 4px; min-height: 8px; max-height: 8px; }
QProgressBar::chunk { background: #a8c5ff; border-radius: 4px; }
"""
DISABLED = ENV / "setup-paused"


def label(text="", style=""):
    element = QLabel(text, objectName=style)
    element.setTextFormat(Qt.TextFormat.PlainText)
    return element


def show_dialog(parent, title, headline, details="", *, actions=(("close", "Закрыть"),),
                default="close", danger=False):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(405)
    dialog.resize(480, 0)
    body = QVBoxLayout(dialog)
    body.setContentsMargins(20, 18, 20, 17)
    body.setSpacing(13)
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


def confirm(parent, title, headline, details="", *, action="Продолжить", danger=False):
    return show_dialog(parent, title, headline, details,
                       actions=(("cancel", "Отмена"), ("yes", action)), default="cancel", danger=danger) == "yes"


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
    cleanup_progress = Signal(int, int, str)

    def __init__(self, parent, all_sites, exceptions):
        super().__init__(parent)
        self.all_sites = all_sites
        self.exceptions = exceptions

    def run(self):
        lock = QLockFile(str(automatic.PURGING))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            self.finished_cleanup.emit([], "Очистка уже выполняется.")
            return
        try:
            report = privacy_cleanup.clear_local(self.cleanup_progress.emit, all_sites=self.all_sites,
                                                 exceptions=self.exceptions)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            self.finished_cleanup.emit([], "Очистка прервалась. Запустите её повторно после закрытия приложений.")
        else:
            self.finished_cleanup.emit(report, "")
        finally:
            lock.unlock()


class ConnectionWorker(QThread):
    report = Signal(str)

    def run(self):
        try:
            self.report.emit(integration.connection_report())
        except (OSError, ValueError, TypeError, KeyError):
            self.report.emit("Не удалось прочитать состояние " + product.NAME + ".")


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(product.NAME)
        self.resize(766, 671)
        self.setMinimumSize(590, 545)
        self.catalog = []
        self.approved = set()
        self.priority = None
        self.shown = None
        self.controls = {}
        self.privacy_worker = None
        self.connection_worker = None
        self.catalog_stamp = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 23, 28, 17)
        layout.setSpacing(14)
        top = QHBoxLayout()
        top.setSpacing(12)
        icon = QLabel()
        icon.setPixmap(self.windowIcon().pixmap(38, 38))
        top.addWidget(icon)
        top.addWidget(label(product.NAME, "title"))
        top.addStretch()
        open_web = QPushButton("Правила")
        open_web.clicked.connect(self.edit_rules)
        top.addWidget(open_web)
        self.indicator = label("Системный прокси", "status")
        self.indicator.setToolTip("Правила выбирают профиль общего системного прокси v2rayN.")
        top.addWidget(self.indicator)
        layout.addLayout(top)

        header = QHBoxLayout()
        header.addWidget(label("Серверы v2rayN", "section"))
        self.count = label("", "muted")
        header.addWidget(self.count)
        header.addStretch()
        self.search = QLineEdit(placeholderText="Найти сервер")
        self.search.setMinimumWidth(162)
        self.search.setMaximumWidth(250)
        self.search.setClearButtonEnabled(True)
        self.search_timer = QTimer(self, interval=85, singleShot=True)
        self.search_timer.timeout.connect(self.render)
        self.search.textChanged.connect(lambda: self.search_timer.start())
        header.addWidget(self.search)
        layout.addLayout(header)
        layout.addWidget(label("Галочка разрешает сервер. Звезда задаёт приоритет.", "detail"))

        card = QFrame(objectName="rows")
        box = QVBoxLayout(card)
        box.setContentsMargins(1, 4, 1, 4)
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
        privacy_layout.setContentsMargins(15, 13, 15, 13)
        privacy_layout.setSpacing(9)
        privacy_layout.addWidget(label("Локальные данные", "section"))
        self.cookies = QCheckBox("Очищать cookies перед открытием сайта")
        self.cookies.setToolTip("Работает при запуске сайта из программы. Действуют сохранённые исключения.")
        self.cookies.clicked.connect(self.toggle_cookies)
        privacy_layout.addWidget(self.cookies)
        self.cookie_hint = label("При запуске сайта из правил браузер закроется для очистки cookies. Исключения сохранятся.", "detail")
        self.cookie_hint.setWordWrap(True)
        privacy_layout.addWidget(self.cookie_hint)
        tools = QHBoxLayout()
        tools.setSpacing(8)
        self.clear_data = QPushButton("Очистить данные Claude", objectName="privacy")
        self.clear_data.clicked.connect(lambda: self.begin_cleanup(False))
        tools.addWidget(self.clear_data)
        self.clear_all_cookies = QPushButton("Очистить все cookies браузеров")
        self.clear_all_cookies.clicked.connect(lambda: self.begin_cleanup(True))
        tools.addWidget(self.clear_all_cookies)
        tools.addStretch()
        self.exceptions = QPushButton("Исключения", objectName="quiet")
        self.exceptions.clicked.connect(self.edit_exceptions)
        tools.addWidget(self.exceptions)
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
        self.progress_bar.setAccessibleName("Ход очистки")
        loading.addWidget(self.progress_bar)
        self.progress_panel.hide()
        privacy_layout.addWidget(self.progress_panel)
        layout.addWidget(privacy)
        footer = QHBoxLayout()
        self.footer = label("", "detail")
        self.footer.setWordWrap(True)
        footer.addWidget(self.footer, 1)
        self.diagnose = QPushButton("Диагностика", objectName="quiet")
        self.diagnose.clicked.connect(self.check_connection)
        footer.addWidget(self.diagnose)
        self.undo = QPushButton("Отключить интеграцию", objectName="quiet")
        self.undo.clicked.connect(self.change_setup)
        footer.addWidget(self.undo)
        layout.addLayout(footer)
        self.browser_info = label("", "detail")
        self.browser_info.setWordWrap(True)
        layout.addWidget(self.browser_info)

        self.timer = QTimer(self, interval=1300)
        self.timer.timeout.connect(self.reload)
        self.timer.start()
        self.refresh_exceptions()
        self.reload()

    def check_connection(self):
        self.diagnose.setEnabled(False)
        self.diagnose.setText("Проверяю…")
        self.connection_worker = ConnectionWorker(self)
        self.connection_worker.report.connect(self.show_connection_report)
        self.connection_worker.finished.connect(self.connection_check_finished)
        self.connection_worker.start()

    def edit_rules(self):
        try:
            rules = routing_rules.load()
        except (OSError, ValueError, KeyError, TypeError) as error:
            alert(self, "Правила", str(error))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Правила сайтов и приложений")
        dialog.resize(625, 415)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(21, 19, 21, 17)
        layout.setSpacing(10)
        layout.addWidget(label("Правила сайтов и приложений", "section"))
        summary = label("Сайты открывай отсюда или из трея. Приложения отслеживаются и при обычном запуске.", "detail")
        summary.setWordWrap(True)
        layout.addWidget(summary)
        items = QListWidget()
        layout.addWidget(items, 1)
        add_site = QPushButton("Добавить сайт")
        add_app = QPushButton("Добавить приложение")
        first = QHBoxLayout()
        first.addWidget(add_site)
        first.addWidget(add_app)
        first.addStretch()
        layout.addLayout(first)
        actions = QHBoxLayout()
        open_item = QPushButton("Открыть")
        edit = QPushButton("Изменить", objectName="quiet")
        remove = QPushButton("Удалить", objectName="quiet")
        for button in (open_item, edit, remove):
            actions.addWidget(button)
        actions.addStretch()
        done = QPushButton("Закрыть", objectName="quiet")
        actions.addWidget(done)
        layout.addLayout(actions)
        profile_names = {row.id: row.name for row in self.catalog if row.approval in self.approved}

        def redraw(select=None):
            items.clear()
            for rule in rules:
                kind = "Сайт" if rule.kind == "site" else "Приложение"
                route = profile_names.get(rule.profile, "Профиль недоступен") if rule.profile else "Общий выбор"
                item = QListWidgetItem(f"{rule.name}  ·  {kind}  ·  {route}\n{rule.target if rule.kind != 'package' else 'Приложение Windows'}")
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
                alert(dialog, "Правила", str(error))
                return False
            rules[:] = candidate
            redraw(chosen)
            return True

        def configure(kind, existing=None):
            entry = QDialog(dialog)
            entry.setWindowTitle("Настройка сайта" if kind == "site" else "Настройка приложения")
            entry.resize(495, 280)
            form = QVBoxLayout(entry)
            form.setContentsMargins(19, 17, 19, 17)
            name = QLineEdit(existing.name if existing else "", placeholderText="Название")
            form.addWidget(name)
            if kind != "package":
                form.addWidget(label("Адрес сайта" if kind == "site" else "Исполняемый файл", "detail"))
                target = QLineEdit(existing.target if existing else "",
                                   placeholderText="example.com" if kind == "site" else "Выбери файл .exe")
                path_line = QHBoxLayout()
                path_line.addWidget(target, 1)
                if kind == "app":
                    browse = QPushButton("Выбрать")
                    def pick():
                        path, _ = QFileDialog.getOpenFileName(entry, "Исполняемый файл", str(Path.home()),
                                                             "Приложения (*.exe)")
                        if path:
                            target.setText(path)
                    browse.clicked.connect(pick)
                    path_line.addWidget(browse)
                form.addLayout(path_line)
            form.addWidget(label("Профиль v2rayN", "detail"))
            profile = QComboBox()
            profile.addItem("Общий выбор", None)
            for profile_id, title in profile_names.items():
                profile.addItem(title, profile_id)
            if existing and existing.profile:
                if profile.findData(existing.profile) < 0:
                    profile.addItem("Профиль недоступен", existing.profile)
                profile.setCurrentIndex(profile.findData(existing.profile))
            form.addWidget(profile)
            buttons = QHBoxLayout()
            buttons.addStretch()
            cancel = QPushButton("Отмена", objectName="quiet")
            cancel.clicked.connect(entry.reject)
            accept = QPushButton("Сохранить")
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
                    alert(entry, "Правило", str(error))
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

    def show_connection_report(self, report):
        if show_dialog(self, "Диагностика", "Подключение к Claude", report,
                       actions=(("copy", "Скопировать отчёт"), ("close", "Закрыть"))) == "copy":
            QApplication.clipboard().setText(report)

    def connection_check_finished(self):
        self.diagnose.setEnabled(True)
        self.diagnose.setText("Диагностика")

    def edit_exceptions(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Исключения для cookies")
        dialog.resize(430, 335)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        layout.addWidget(label("Сохранить cookies этих сайтов", "section"))
        copy = label("Исключения действуют при общей очистке и включают поддомены.", "detail")
        copy.setWordWrap(True)
        layout.addWidget(copy)
        items = QListWidget()
        layout.addWidget(items, 1)
        try:
            items.addItems(list(privacy_cleanup.cookie_exceptions()))
        except (ValueError, OSError) as error:
            alert(self, "Исключения", str(error))
            return
        edit = QHBoxLayout()
        domain = QLineEdit(placeholderText="Например, higgsfield.ai")
        edit.addWidget(domain, 1)
        add = QPushButton("Добавить")
        edit.addWidget(add)
        layout.addLayout(edit)
        actions = QHBoxLayout()
        remove = QPushButton("Удалить выбранное", objectName="quiet")
        remove.setEnabled(False)
        actions.addWidget(remove)
        actions.addStretch()
        save_button = QPushButton("Сохранить")
        actions.addWidget(save_button)
        layout.addLayout(actions)

        def add_site():
            try:
                value = privacy_cleanup.normalize_exception(domain.text())
            except ValueError as error:
                alert(dialog, "Исключения", str(error))
                return
            if not items.findItems(value, Qt.MatchFlag.MatchExactly):
                items.addItem(value)
                items.sortItems()
            domain.clear()

        def save_sites():
            try:
                privacy_cleanup.save_exceptions(items.item(index).text() for index in range(items.count()))
            except (OSError, ValueError) as error:
                alert(dialog, "Исключения", str(error))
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
        self.exceptions.setText(f"Исключения · {count}" if count else "Исключения")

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
            self.footer.setText("Список v2rayN временно недоступен.")
            return
        background = worker_status()
        self.indicator.setText("v2rayN · общий маршрут" if background.get("mode") == "global" else "v2rayN")
        if self.privacy_worker and self.privacy_worker.isRunning():
            self.footer.setText("Windows очищает локальные данные Claude…")
        elif background.get("mode") == "global" and background.get("issue"):
            self.footer.setText("Последнее переключение не подтверждено. Подробности в диагностике.")
        elif background.get("mode") == "global":
            self.footer.setText("Действует общий системный прокси v2rayN.")
        else:
            self.footer.setText("Автопереключение сейчас недоступно.")
        self.render()
        delay = background.get("delay", {})
        issues = background.get("issues", {})
        active = background.get("active")
        for id, meta in self.controls.items():
            item_delay = delay.get(id)
            issue = automatic.FAILURES.get(issues.get(id), "")
            if id == active:
                meta.setText("В работе")
            elif item_delay is not None:
                meta.setText(f"{item_delay} мс")
            elif issue:
                meta.setText("Проверка…" if issues[id] == "pending" else "Ошибка проверки")
            else:
                meta.setText("")
            meta.setToolTip(issue)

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
        self.cookie_hint.setVisible(self.cookies.isChecked())
        self.undo.setText("Отключить интеграцию" if record else "Настроить v2rayN")
        if enabled:
            self.browser_info.setText("Чтобы запустить сайт с правилом, открой его из списка правил или трея.")
            return
        if not record:
            self.browser_info.setText("")
            return
        configured = ", ".join(item["name"] for item in record["browsers"])
        skipped = ", ".join(record["unavailable"])
        cookies_skipped = ", ".join(record.get("cookie_skipped", []))
        parts = []
        if configured:
            parts.append(f"Настроены {configured}")
        if skipped:
            parts.append(f"Требуют ручной настройки {skipped}")
        if cookies_skipped and record["cookies"]:
            parts.append(f"Блокировка cookies недоступна для {cookies_skipped}")
        self.browser_info.setText(". ".join(parts))

    def toggle_cookies(self, checked):
        try:
            if checked and not confirm(self, "Автоматическая очистка", "Очищать cookies перед запуском сайта?",
                                       product.NAME + " закроет браузер по умолчанию и удалит cookies всех сайтов, "
                                       "кроме исключений. На остальных сайтах может понадобиться войти снова.",
                                       action="Включить"):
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
            alert(self, "Исключения", str(error))
            return
        title = "Очистить все cookies" if all_sites else "Очистить данные Claude"
        headline = "Удалить cookies всех сайтов в найденных профилях?" if all_sites else "Удалить локальные данные Claude?"
        detail = ("Браузеры закроются. После очистки придётся заново войти на сайты."
                  if all_sites else "Браузеры закроются, а локальный профиль Claude Desktop будет сброшен.")
        if exceptions:
            detail += " Cookies сайтов из списка исключений сохранятся."
        if not confirm(self, title, headline, detail + " Сохрани незавершённую работу перед очисткой.",
                       action="Очистить", danger=True):
            return
        self.clear_data.setEnabled(False)
        self.clear_all_cookies.setEnabled(False)
        self.exceptions.setEnabled(False)
        self.undo.setEnabled(False)
        self.progress_panel.show()
        self.show_progress(0, 0, "Подготавливаю очистку…")
        self.privacy_worker = PrivacyWorker(self, all_sites, exceptions)
        self.privacy_worker.cleanup_progress.connect(self.show_progress)
        self.privacy_worker.finished_cleanup.connect(self.cleanup_result)
        self.privacy_worker.finished.connect(self.after_cleanup)
        self.privacy_worker.start()
        self.reload()

    def show_progress(self, completed, total, text):
        self.progress_bar.setRange(0, total)
        self.progress_bar.setValue(completed)
        self.progress_label.setText(text)
        self.progress_count.setText(f"{round(completed * 100 / total)}%" if total else "")

    def after_cleanup(self):
        self.clear_data.setEnabled(True)
        self.clear_all_cookies.setEnabled(True)
        self.exceptions.setEnabled(True)
        self.undo.setEnabled(True)
        self.reload()

    def cleanup_result(self, results, error):
        if error:
            self.show_progress(0, 1, "Очистка не завершилась")
        detail = []
        for row in results:
            heading = row.name
            if row.profiles:
                heading += f" · профилей: {row.profiles}"
            if row.cookies:
                heading += f" · удалено cookies: {row.cookies}"
            detail.append(heading + ("\n" + row.note if row.note else "\nОчистка завершена."))
        message = error or ("Очистка завершилась с замечаниями." if any(not row.complete for row in results)
                            else "Очистка завершена.")
        actions = (("close", "Закрыть"),)
        if any(not row.complete and row.name not in {"Claude Desktop", "Internet Explorer"} for row in results):
            actions = (("site", "Очистка данных сайта в браузере"), *actions)
        if show_dialog(self, "Данные Claude", message, "\n\n".join(detail), actions=actions) == "site":
            webbrowser.open(privacy_cleanup.SITE_HELP)

    def closeEvent(self, event):
        if ((self.privacy_worker and self.privacy_worker.isRunning()) or
                (self.connection_worker and self.connection_worker.isRunning())):
            event.ignore()
            return
        super().closeEvent(event)

    def change_setup(self):
        if not integration.state():
            self.first_run()
            return
        if not confirm(self, "Интеграция v2rayN", "Отключить автоматическое переключение?",
                       action="Отключить", danger=True):
            return
        try:
            DISABLED.touch()
            integration.rollback()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            alert(self, "Правила Windows", str(error))
        self.reload()

    def first_run(self):
        global ROOT
        if not gate.valid_v2ray(ROOT):
            chosen, _ = QFileDialog.getOpenFileName(
                self, "Где находится v2rayN.exe?", str(Path.home()), "v2rayN (v2rayN.exe)")
            root = Path(chosen).parent if chosen else None
            if not root or not gate.valid_v2ray(root):
                self.footer.setText("Укажи папку установленного v2rayN, чтобы завершить настройку.")
                return
            gate.V2RAY_PATH.write_text(str(root), encoding="utf-8")
            ROOT = root
        env = QApplication.instance()
        self.footer.setText("Windows настраивает переключение профилей…")
        env.processEvents()
        try:
            exe = Path(sys.executable).resolve()
            integration.prepare_global(ROOT, exe)
            DISABLED.unlink(missing_ok=True)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            report = integration.setup_report(error)
            choice = show_dialog(self, "Настройка " + product.NAME, "Настройка не завершилась", str(error),
                                 actions=(("copy", "Скопировать отчёт"), ("close", "Закрыть")))
            if choice == "copy":
                QApplication.clipboard().setText(report)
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
            alert(self, product.NAME, "Не удалось сохранить выбор.")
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
        self.count.setText(f"{sum(row.approval in self.approved for row in self.catalog)} отмечено")
        displayed = 0
        for row in sorted(self.catalog, key=lambda row: (row.approval != self.priority, row.approval not in self.approved)):
            if query and query not in f"{row.name} {row.address} {row.port} {row.group}".casefold():
                continue
            displayed += 1
            frame = QFrame(objectName="row")
            line = QHBoxLayout(frame)
            line.setContentsMargins(8, 7, 8, 7)
            line.setSpacing(11)
            checked = row.approval in self.approved
            check = QCheckBox()
            check.setAccessibleName(f"Использовать сервер {row.name}")
            check.setChecked(checked)
            check.setEnabled(bool(row.id))
            check.toggled.connect(lambda state, item=row: self.update_profile(item, state))
            line.addWidget(check)
            details = QVBoxLayout()
            details.setSpacing(1)
            name = label(row.name)
            name.setToolTip(row.name)
            details.addWidget(name)
            description = (f"{row.address}:{row.port}  ·  {row.transport}" if row.port else "Составной профиль")
            details.addWidget(label(description, "detail"))
            line.addLayout(details, 1)
            if not row.id:
                line.addWidget(label("Не поддерживается", "detail"))
            else:
                self.controls[row.id] = label("", "active")
                line.addWidget(self.controls[row.id])
                first = row.approval == self.priority
                star = QPushButton("★" if first else "☆", objectName="priority")
                star.setAccessibleName(f"Приоритет для {row.name}")
                star.setToolTip("Убрать приоритет" if first else "Проверять этот сервер первым")
                star.setFixedWidth(35)
                star.setCheckable(True)
                star.setChecked(first)
                star.setEnabled(checked)
                star.toggled.connect(lambda state, item=row: self.update_profile(item, state, priority=True))
                line.addWidget(star)
            self.rows.addWidget(frame)
        if not displayed:
            self.rows.addWidget(label("Серверы не найдены.", "muted"))
        self.rows.addStretch()


def open_rule(rule_id):
    try:
        record = integration.state()
        if not record or not record.get("ready") or record.get("mode") != "global":
            raise Closed("Сперва заверши настройку " + product.NAME + ".")
        rule = routing_rules.find(rule_id)
        selected = global_mode.prepare(ROOT, rule.profile)
        if rule.kind == "site":
            if global_mode.clean_before_web():
                lock = QLockFile(str(automatic.PURGING))
                lock.setStaleLockTime(0)
                if not lock.tryLock(0):
                    raise Closed("Дождись окончания другой очистки.")
                try:
                    global_mode.clean_browser_before_web()
                finally:
                    lock.unlock()
            if catalog.selected(ROOT) != selected:
                raise Closed("Активный профиль v2rayN изменился. Открой сайт ещё раз.")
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


def listen_for_settings(window):
    server = QLocalServer(window)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if server.listen(settings_channel()):
        def show_settings():
            while server.hasPendingConnections():
                connection = server.nextPendingConnection()
                connection.close()
                connection.deleteLater()
            if window.isMinimized():
                window.showNormal()
            else:
                window.show()
            window.raise_()
            window.activateWindow()

        server.newConnection.connect(show_settings)
    return server


def system_tray(app):
    tray = QSystemTrayIcon(app.windowIcon(), app)
    tray.setToolTip(product.NAME)
    menu = QMenu()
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

    menu.addAction("Открыть настройки", open_settings)
    rules = menu.addMenu("Правила")
    def populate_rules():
        rules.clear()
        try:
            entries = routing_rules.load()
        except (OSError, ValueError, KeyError, TypeError):
            entries = []
        for rule in entries:
            rules.addAction(rule.name, lambda _checked=False, id=rule.id: launch_rule(id))
        if not rules.actions():
            rules.addAction("Нет правил").setEnabled(False)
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
    available = QFontDatabase.families()
    family = next((name for name in ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI")
                   if name in available), "Segoe UI")
    app.setFont(QFont(family, 10))
    assets = Path(__file__).parent
    app.setWindowIcon(QIcon(str(assets / "gate.ico")))
    app.setStyleSheet(STYLE.replace("CHECK_PATH", (assets / "checked.png").as_posix()))
    return app


class RelayWorker(QThread):
    def run(self):
        global_mode.run()


def run_background():
    app = create_application()
    app.setQuitOnLastWindowClosed(False)
    tray, menu = system_tray(app)
    worker = RelayWorker()
    worker.finished.connect(lambda: app.exit(1), Qt.ConnectionType.QueuedConnection)
    worker.start()
    threading.Thread(target=updates.watch, args=(Path(sys.executable).resolve(),), daemon=True).start()
    return app.exec()


def apply_update():
    lock = QLockFile(str(ENV / "settings.lock"))
    lock.setStaleLockTime(0)
    if automatic.PURGING.exists() or not lock.tryLock(0):
        return 2
    try:
        record = integration.state()
        if (not record or not record.get("ready") or record.get("mode") != "global" or
                updates.version(record.get("version", "0.0.0")) >= updates.version(product.VERSION)):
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
    if not verify:
        settings_listener = listen_for_settings(window)
    window.show()
    value = ctypes.c_int(1)
    ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(window.winId())), 20,
                                              ctypes.byref(value), ctypes.sizeof(value))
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
                           "Отключение старых правил Claude Desktop")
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
