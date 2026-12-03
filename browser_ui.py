"""The three browsers in the window: a card per job, install on any drive, fine-tuning of the private one."""
from PySide6.QtCore import QFileInfo, QSize, Qt, Signal
from PySide6.QtGui import QCursor, QIcon
from PySide6.QtWidgets import (QBoxLayout, QFileDialog, QFileIconProvider, QFrame, QHBoxLayout, QLabel, QPushButton, QToolTip,
                               QVBoxLayout, QWidget)

from pathlib import Path

import browser_roles
import privacy_guard
import product
from i18n import language, tr
from interface import Select, Switch, icon, px, spy_egg, tile
from widgets import alert, label, run_task, set_row, show_dialog, wrapped

TIER_ICONS = {"daily": "globe", "private": "egg", "stealth": None}


def browser_icon(exe, size=18):
    return QIcon(tile(QFileIconProvider().icon(QFileInfo(exe)), size)) if exe else QIcon()


def best_drive(found_drives):
    """The system drive when it has room, else the drive with the most free space."""
    if not found_drives:
        return None
    system = next((item for item in found_drives if item[0].upper().startswith(
        (__import__("os").environ.get("SystemDrive", "C:")).upper())), None)
    if system and system[1] >= 3:
        return system[0]
    return max(found_drives, key=lambda item: item[1])[0]


class Shrinkable(QWidget):
    """Asks for its full width but lets the row get narrower, so the row can decide to stack instead."""
    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())


class TierCard(QFrame):
    changed = Signal()

    def __init__(self, owner, tier, found):
        super().__init__(objectName="card")
        self.owner = owner
        self.tier = tier
        row = QHBoxLayout(self)
        row.setContentsMargins(px(14), px(12), px(12), px(12))
        row.setSpacing(px(12))
        badge = QLabel()
        badge.setFixedSize(px(34), px(34))
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if TIER_ICONS[tier.key]:
            badge.setPixmap(icon(TIER_ICONS[tier.key]).pixmap(px(24), px(24)))
        else:
            badge.setPixmap(spy_egg(px(32)))
        row.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(2)
        title, line = browser_roles.tier_text(tier.key)
        text.addWidget(label(title, "setLabel"))
        self.note = wrapped(line, "desc")
        text.addWidget(self.note)
        text.addStretch()
        self.body = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.body.setSpacing(px(10))
        self.body.addLayout(text, 1)
        self.holder = Shrinkable()
        self.controls = QVBoxLayout(self.holder)
        self.controls.setContentsMargins(0, 0, 0, 0)
        self.controls.setSpacing(px(6))
        self.body.addWidget(self.holder)
        row.addLayout(self.body, 1)
        self.stacked = False
        self.fill(found)

    def resizeEvent(self, event):
        """Buttons move under the text when the row is too narrow for both (small window, large fonts)."""
        needed = px(34) + px(36) + px(200) + self.holder.sizeHint().width()
        stacked = event.size().width() < needed
        direction = QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        self.stacked = stacked
        if self.body.direction() != direction:
            self.body.setDirection(direction)
            for index in range(self.controls.count()):
                self.controls.setAlignment(self.controls.itemAt(index).widget() or self.controls.itemAt(index).layout(),
                                           Qt.AlignmentFlag.AlignLeft if stacked else Qt.AlignmentFlag.AlignRight)
        super().resizeEvent(event)

    def clear(self):
        while self.controls.count():
            item = self.controls.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                while item.layout().count():
                    child = item.layout().takeAt(0)
                    if child.widget():
                        child.widget().deleteLater()

    def fill(self, found):
        self.clear()
        self.found = found
        chosen = privacy_guard.settings().get(f"{self.tier.key}_browser") or ""
        names = {name: exe for name, exe in found}
        usable = [name for name in self.tier.alternatives if name in names]
        if usable:
            picker = Select()
            picker.addItem(tr("Не выбран", "Not chosen"), "")
            for name in usable:
                good, reason = browser_roles.advice(self.tier.key, name)
                text = name + (tr(" · рекомендуем", " · recommended") if good and name == self.tier.browser else "")
                picker.addItem(browser_icon(names[name]), text, name)
                picker.setItemData(picker.count() - 1, reason, Qt.ItemDataRole.ToolTipRole)
            picker.setCurrentIndex(max(0, picker.findData(chosen if chosen in names else "")))
            picker.activated.connect(lambda _index, picker=picker: self.assign(picker.currentData()))
            self.controls.addWidget(picker, 0, Qt.AlignmentFlag.AlignLeft if self.stacked else Qt.AlignmentFlag.AlignRight)
            if self.tier.key == "private" and chosen and browser_roles.policy_name(chosen):
                tune = QPushButton(tr("Настроить", "Set up"), objectName="quiet")
                tune.setCursor(Qt.CursorShape.PointingHandCursor)
                tune.clicked.connect(lambda: options_dialog(self.owner))
                self.controls.addWidget(tune, 0, Qt.AlignmentFlag.AlignLeft if self.stacked else Qt.AlignmentFlag.AlignRight)
        suggested = browser_roles.offer(self.tier.browser)
        if suggested and self.tier.browser not in names:
            line = QHBoxLayout()
            line.setSpacing(px(6))
            drive_pick = None
            if suggested.any_folder:
                best = best_drive(browser_roles.drives())
                start = browser_roles.folder_for(suggested.name, best) or ""
                drive_pick = QPushButton(icon("download"), self.short(start) if start else
                                         tr("Папка по умолчанию", "Default folder"), objectName="quiet")
                drive_pick.setProperty("folder", start)
                drive_pick.setToolTip(tr("Куда установить. Нажми, чтобы выбрать папку", "Where to install. Click to pick a folder"))
                drive_pick.clicked.connect(lambda: self.pick_folder(drive_pick, suggested.name))
                line.addWidget(drive_pick)
            button = QPushButton(tr(f"Установить {suggested.name}", f"Install {suggested.name}"), objectName="primary")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(suggested.ru if language() == "ru" else suggested.en)
            button.clicked.connect(lambda: self.install(suggested, button, drive_pick))
            line.addWidget(button)
            self.controls.addLayout(line)
        if not usable and not suggested:
            self.controls.addWidget(label(tr("Нет подходящего", "None available"), "desc"))

    @staticmethod
    def short(path):
        return path if len(path) <= 28 else path[:3] + "…" + path[-22:]

    def pick_folder(self, button, name):
        folder = QFileDialog.getExistingDirectory(self.owner, tr("Куда установить", "Install to"),
                                                  button.property("folder") or str(Path.home()))
        if folder:
            folder = str(Path(folder) / name) if Path(folder).name != name else str(Path(folder))
            button.setProperty("folder", folder)
            button.setText(self.short(folder))

    def assign(self, name):
        exe = dict(self.found).get(name) if name else None
        try:
            browser_roles.assign(self.tier.key, name or "", exe)
        except OSError as error:
            alert(self.owner, product.NAME, str(error))
        self.fill(self.found)
        self.changed.emit()

    def install(self, suggested, button, drive_pick):
        button.setEnabled(False)
        button.setText(tr("Устанавливаю…", "Installing…"))
        location = (drive_pick.property("folder") or None) if drive_pick else None

        def finished(found, error):
            if error:
                button.setEnabled(True)
                button.setText(tr(f"Установить {suggested.name}", f"Install {suggested.name}"))
                alert(self.owner, suggested.name, str(error))
                return
            exe = dict(found).get(suggested.name)
            if exe:
                browser_roles.assign(self.tier.key, suggested.name, exe)
            self.fill(found)
            self.changed.emit()
        run_task(self.owner, lambda: (browser_roles.install(suggested, location), browser_roles.installed(fresh=True))[1],
                 finished)


class TierPanel(QWidget):
    changed = Signal()

    def __init__(self, owner, found=None):
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(px(8))
        found = browser_roles.installed() if found is None else found
        self.cards = []
        for tier in browser_roles.TIERS:
            card = TierCard(owner, tier, found)
            card.changed.connect(self.refresh)
            column.addWidget(card)
            self.cards.append(card)

    def refresh(self):
        found = browser_roles.installed()
        for card in self.cards:
            card.fill(found)
        self.changed.emit()


def tiers_dialog(window):
    holder = QWidget()
    column = QVBoxLayout(holder)
    column.setContentsMargins(0, 0, 0, 0)
    panel = TierPanel(window)
    panel.changed.connect(lambda: getattr(window, "refresh_browsers", lambda: None)())
    column.addWidget(panel)
    show_dialog(window, tr("Браузеры", "Browsers"), tr("Три браузера — три задачи", "Three browsers, three jobs"),
                tr("Яйцегейт сам настроит каждый под его задачу. Ставится через winget с сайта разработчика.",
                   "Yaytsegate sets each one up for its job. Installed with winget from the developer's site."),
                extra=holder)


def options_dialog(window):
    data = privacy_guard.settings()
    name = data["private_browser"]
    if not name or not browser_roles.policy_name(name):
        alert(window, tr("Приватный браузер", "Private browser"),
              tr(f"{name} приватный сам по себе." if name else "Сначала выбери приватный браузер.",
                 f"{name} is private by design." if name else "Pick a private browser first."))
        return
    chosen = browser_roles.DEFAULT_OPTIONS | (data["private_options"] or {})
    holder = QWidget()
    column = QVBoxLayout(holder)
    column.setContentsMargins(0, 0, 0, 0)
    column.setSpacing(0)
    switches = {}
    for key, title, description in browser_roles.options():
        if not browser_roles.supports(name, key):
            continue
        switch = Switch()
        switch.setChecked(bool(chosen.get(key)))
        switches[key] = switch
        column.addWidget(set_row(title, description, switch))
    choice = show_dialog(window, name, tr("Приватный браузер", "Private browser"),
                         tr("Перезапусти браузер, чтобы изменения заработали.",
                            "Restart the browser for the changes to apply."), extra=holder,
                         actions=(("cancel", tr("Отмена", "Cancel")), ("yes", tr("Сохранить", "Save"))),
                         default="yes")
    if choice != "yes":
        return
    options = dict(chosen) | {key: switch.isChecked() for key, switch in switches.items()}
    try:
        privacy_guard.set_roles(private_options=options)
    except OSError as error:
        alert(window, name, str(error))
