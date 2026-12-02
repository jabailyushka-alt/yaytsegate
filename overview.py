"""The overview page: at a glance, where the user is protected and where not, with one-click fixes.

Tiles are built once and then only repainted, so the live refresh every couple of seconds costs
nothing and never moves anything under the mouse.
"""
from urllib.parse import quote

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

import protection_status
from i18n import tr
from interface import C, icon, px, spy_egg
from widgets import label, wrapped

STATE_COLORS = {"on": "green", "off": "text3", "warn": "orange", "info": "blue"}


def state_word(state):
    return {"on": tr("Вкл", "On"), "off": tr("Выкл", "Off"), "warn": tr("Внимание", "Check"),
            "info": tr("Инфо", "Info")}[state]


class Dot(QWidget):
    def __init__(self):
        super().__init__()
        self.color = C["text3"]
        self.setFixedSize(px(10), px(10))

    def set_color(self, color):
        if color != self.color:
            self.color = color
            self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.color))
        painter.drawEllipse(self.rect().adjusted(1, 1, -1, -1))
        painter.end()


class Tile(QFrame):
    fix = Signal(str)

    def __init__(self, item):
        super().__init__(objectName="tile")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.key = item.key
        row = QHBoxLayout(self)
        row.setContentsMargins(px(12), px(10), px(10), px(10))
        row.setSpacing(px(10))
        self.badge = QLabel()
        self.badge.setFixedSize(px(22), px(22))
        row.addWidget(self.badge)
        text = QVBoxLayout()
        text.setSpacing(0)
        self.title = label(item.title, "setLabel")
        self.state = label("", "desc")
        text.addWidget(self.title)
        text.addWidget(self.state)
        row.addLayout(text, 1)
        self.dot = Dot()
        row.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.button = QPushButton(tr("Включить", "Turn on"), objectName="quiet")
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.clicked.connect(lambda: self.fix.emit(self.action))
        row.addWidget(self.button)
        self.action = None
        self.shown = None
        self.update_item(item)

    def update_item(self, item):
        signature = (item.state, item.note, item.fix, item.title)
        if signature == self.shown:
            return
        self.shown = signature
        color = C[STATE_COLORS[item.state]]
        self.badge.setPixmap(icon(item.icon, color if item.state != "off" else C["text2"]).pixmap(px(22), px(22)))
        self.title.setText(item.title)
        self.state.setText(item.note or state_word(item.state))
        self.dot.set_color(color)
        self.action = item.fix
        wants = bool(item.fix) and item.state != "on"
        self.button.setText({"launch_vpn": tr("Запустить", "Start"), "find_vpn": tr("Найти", "Find"),
                             "browsers": tr("Выбрать", "Choose"), "firewall": tr("Обновить", "Update"),
                             "setup": tr("Настроить", "Set up")}.get(item.fix, tr("Включить", "Turn on")))
        self.button.setVisible(wants)


class Overview(QWidget):
    fix = Signal(str)
    check = Signal()

    def __init__(self):
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(px(10))
        head = QHBoxLayout()
        head.setSpacing(px(16))
        self.egg = QLabel()
        self.egg.setPixmap(spy_egg(px(74)))
        head.addWidget(self.egg, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(px(4))
        self.headline = label("", "big")
        self.headline.setWordWrap(True)
        self.sub = wrapped("", "desc")
        words.addWidget(self.headline)
        words.addWidget(self.sub)
        self.meter = Meter()
        words.addWidget(self.meter)
        head.addLayout(words, 1)
        check = QPushButton(icon("eye", "#ffffff"), "  " + tr("Проверить утечки", "Check for leaks"), objectName="primary")
        check.setCursor(Qt.CursorShape.PointingHandCursor)
        check.clicked.connect(self.check.emit)
        self.check_button = check
        head.addWidget(check, 0, Qt.AlignmentFlag.AlignTop)
        column.addLayout(head)
        column.addSpacing(px(8))
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(px(8))
        self.grid.setVerticalSpacing(px(8))
        column.addLayout(self.grid)
        column.addSpacing(px(14))
        column.addWidget(label(tr("Твой VPN", "Your VPN"), "section"))
        self.findings = QVBoxLayout()
        self.findings.setSpacing(px(4))
        column.addLayout(self.findings)
        self.search = QPushButton(icon("search"), "  " + tr("Подобрать VPN надёжнее", "Find a more reliable VPN"),
                                  objectName="quiet")
        self.search.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search.clicked.connect(self.search_vpn)
        self.search.hide()
        column.addWidget(self.search, 0, Qt.AlignmentFlag.AlignLeft)
        column.addStretch()
        self.tiles = {}
        self.columns = 2
        self.finding_signature = None

    def search_vpn(self):
        import webbrowser
        webbrowser.open("https://duckduckgo.com/?q=" + quote(protection_status.search_hint()))

    def set_columns(self, count):
        if count == self.columns:
            return
        self.columns = count
        for index, tile_widget in enumerate(self.tiles.values()):
            self.grid.addWidget(tile_widget, index // count, index % count)

    def show_items(self, items):
        keys = [item.key for item in items]
        if keys != list(self.tiles):
            for tile_widget in self.tiles.values():
                tile_widget.hide()
                tile_widget.deleteLater()
            self.tiles = {}
            for index, item in enumerate(items):
                tile_widget = Tile(item)
                tile_widget.fix.connect(self.fix.emit)
                self.grid.addWidget(tile_widget, index // self.columns, index % self.columns)
                self.tiles[item.key] = tile_widget
        for item in items:
            self.tiles[item.key].update_item(item)
        good, total = protection_status.score(items)
        self.meter.set_value(good, total)
        if total and good == total:
            self.headline.setText(tr("Ты под защитой", "You're protected"))
            self.sub.setText(tr("Всё важное включено. Можно спокойно пользоваться интернетом.",
                                "Everything important is on. Enjoy the internet."))
        elif good >= total - 2:
            self.headline.setText(tr("Почти под защитой", "Almost protected"))
            self.sub.setText(tr(f"Осталось включить: {total - good}. Нажми «Включить» у серых плиток.",
                                f"Left to turn on: {total - good}. Press “Turn on” on the grey tiles."))
        else:
            self.headline.setText(tr("Защиту стоит включить", "Protection is mostly off"))
            self.sub.setText(tr(f"Включено {good} из {total}. Каждая плитка включается одной кнопкой.",
                                f"{good} of {total} on. Each tile turns on with one button."))

    def show_findings(self, findings, kinds):
        changing = sum(1 for kind in kinds.values() if kind == "changing")
        fixed = sum(1 for kind in kinds.values() if kind == "fixed")
        if kinds:
            findings = list(findings) + [("info", tr(f"IP серверов: {fixed} постоянных, {changing} меняющихся",
                                                     f"Server IPs: {fixed} fixed, {changing} changing"),
                                          tr("С постоянным IP сайт видит одного и того же «тебя»; с меняющимся — "
                                             "каждый раз нового. Для аккаунтов лучше постоянный, для анонимности — "
                                             "меняющийся.",
                                             "With a fixed IP a site sees the same “you”; with a changing one, a new "
                                             "one each time. Fixed suits accounts, changing suits anonymity."))]
        signature = tuple(findings)
        if signature == self.finding_signature:
            return
        self.finding_signature = signature
        while self.findings.count():
            item = self.findings.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for state, title, note in findings:
            frame = QFrame(objectName="finding")
            row = QHBoxLayout(frame)
            row.setContentsMargins(px(2), px(6), px(2), px(6))
            row.setSpacing(px(10))
            mark = QLabel()
            mark.setPixmap(icon({"on": "check", "warn": "activity", "info": "eye", "off": "block"}[state],
                                C[STATE_COLORS[state]]).pixmap(px(18), px(18)))
            row.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
            text = QVBoxLayout()
            text.setSpacing(0)
            text.addWidget(label(title, "setLabel"))
            if note:
                text.addWidget(wrapped(note, "desc"))
            row.addLayout(text, 1)
            self.findings.addWidget(frame)
        self.search.setVisible(any(state == "warn" and tr("Слабые", "Weak") in title for state, title, _ in findings))


class Meter(QWidget):
    """A row of small segments, one per important protection: filled when it is on."""

    def __init__(self):
        super().__init__()
        self.good, self.total = 0, 0
        self.setFixedHeight(px(8))

    def set_value(self, good, total):
        if (good, total) != (self.good, self.total):
            self.good, self.total = good, total
            self.update()

    def paintEvent(self, _event):
        if not self.total:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        gap = px(4)
        width = min(px(34), (self.width() - gap * (self.total - 1)) / self.total)
        for index in range(self.total):
            painter.setBrush(QColor(C["green"] if index < self.good else C["track"]))
            painter.drawRoundedRect(index * (width + gap), 0, width, self.height(), 3, 3)
        painter.end()


def offer_dialog(window, items, snoozed):
    """At start: the important protections that are off, each with a switch, turned on in one go."""
    from interface import Switch
    from widgets import set_row, show_dialog
    reasons = {
        "vpn_start": tr("VPN сам включится после перезагрузки — не забудешь.",
                        "The VPN starts by itself after a restart, so you won't forget."),
        "setup": tr("Яйцегейт будет следить за защитой в фоне. Windows один раз спросит разрешение администратора: "
                    "оно нужно для брандмауэра.",
                    "Yaytsegate watches over protection in the background. Windows asks for administrator "
                    "permission once: the firewall needs it."),
        "strict": tr("Если VPN отключится, сайты из правил не откроются с настоящего адреса.",
                     "If the VPN drops, rule sites won't open from your real address."),
        "firewall": tr("Программы из правил не смогут обойти VPN.", "Rule apps can't bypass the VPN."),
        "guard": tr("Браузеры не выдадут настоящий адрес и место.", "Browsers won't give away your real address and place."),
        "private": tr("Отдельный браузер для того, что не должно связываться с тобой.",
                      "A separate browser for what mustn't be tied to you."),
        "trackers": tr("Реклама и счётчики не узнают, где ты бываешь.", "Ads and counters won't learn where you go."),
        "windows": tr("Windows перестанет выдавать рекламный ID и список языков.",
                      "Windows stops giving out its advertising ID and language list."),
    }
    wanted = [item for item in items if item.important and item.state != "on" and item.fix
              and item.key in reasons and item.key not in snoozed]
    if not wanted:
        return None
    holder = QWidget()
    column = QVBoxLayout(holder)
    column.setContentsMargins(0, 0, 0, 0)
    column.setSpacing(0)
    switches = {}
    for item in wanted:
        switch = Switch()
        switch.setChecked(True)
        switches[item.key] = (switch, item.fix)
        column.addWidget(set_row(item.title, reasons[item.key], switch))
    picture = QLabel()
    picture.setPixmap(spy_egg(px(56)))
    column.insertWidget(0, picture, 0, Qt.AlignmentFlag.AlignLeft)
    choice = show_dialog(window, tr("Защита", "Protection"), tr("Давай защитим тебя лучше", "Let's protect you better"),
                         tr("Отмеченное включится сразу. Всё можно выключить на вкладке «Обзор».",
                            "Ticked items turn on now. Anything can be turned off on the Overview tab."),
                         extra=holder, actions=(("cancel", tr("Позже", "Later")), ("yes", tr("Включить", "Turn on"))),
                         default="yes")
    if choice != "yes":
        return {"later": [item.key for item in wanted]}
    return {"fix": [fix for switch, fix in switches.values() if switch.isChecked()],
            "later": [key for key, (switch, _fix) in switches.items() if not switch.isChecked()]}


def queue(window, fixes):
    """Apply fixes one after another, so dialogs from different fixes don't stack up."""
    pending = list(fixes)

    def step():
        if pending:
            window.apply_fix(pending.pop(0))
            QTimer.singleShot(250, step)
    step()
