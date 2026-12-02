"""The first-run guide, the tour of the window, the two browsers and the privacy tools.

The guide explains in plain words what Yaytsegate does and asks only what matters: which VPN app,
which browser stays private and which one is for every day, and which protections to turn on.
The tour then dims the window and points at each place where these things live.
"""
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QApplication, QFileDialog, QFrame, QHBoxLayout, QLabel, QPlainTextEdit,
                               QProgressBar, QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

import browser_roles
import browser_ui
import integration
import privacy_guard
import privacy_tools
import product
import strict_gate
from i18n import language, tr
from interface import C, Dialog, Select, Switch, px, spy_egg
from widgets import alert, label, run_task, set_row, show_dialog, wrapped

def russian():
    return language() == "ru"


# ------------------------------------------------------------------ the guide

class Guide(Dialog):
    def __init__(self, window):
        super().__init__(window)
        self.app_window = window
        self.setWindowTitle(tr("Знакомство", "Getting started"))
        self.setMinimumWidth(px(560))
        self.resize(px(600), px(620))
        guarded = privacy_guard.settings()
        body = self.content()
        body.setContentsMargins(px(28), 0, px(28), px(22))
        body.setSpacing(px(14))
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        self.pages = [self.welcome(), self.vpn(), self.browsers(guarded), self.protection(guarded), self.finish()]
        for page in self.pages:
            self.stack.addWidget(page)
        row = QHBoxLayout()
        self.counter = label("", "desc")
        row.addWidget(self.counter)
        row.addStretch()
        self.skip = QPushButton(tr("Пропустить", "Skip"), objectName="quiet")
        self.skip.clicked.connect(self.reject)
        self.back = QPushButton(tr("Назад", "Back"), objectName="quiet")
        self.back.clicked.connect(lambda: self.go(-1))
        self.next = QPushButton("", objectName="primary")
        self.next.clicked.connect(lambda: self.go(1))
        for button in (self.skip, self.back, self.next):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(button)
        body.addLayout(row)
        self.tour_after = False
        self.go(0)

    # pages
    def page(self, title, text):
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(px(10))
        headline = label(title, "big")
        headline.setWordWrap(True)
        column.addWidget(headline)
        if text:
            column.addWidget(wrapped(text, "muted"))
        return page, column

    def scrolled(self, inner):
        area = QScrollArea(widgetResizable=True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget(objectName="list")
        holder.setLayout(inner)
        area.setWidget(holder)
        return area

    def welcome(self):
        picture = QLabel()
        picture.setPixmap(spy_egg(px(96)))
        page, column = self.page(tr("Привет! Это Яйцегейт", "Hi! This is Yaytsegate"), tr(
            "Он сам решает, через какой сервер VPN открывать каждый сайт и программу: YouTube через одну страну, "
            "ChatGPT через другую. И следит, чтобы настоящий адрес не утёк мимо VPN.\n\n"
            "За минуту настроим главное: программу VPN, два браузера и защиту. Всё можно поменять потом "
            "на вкладке «Защита».",
            "It decides which VPN server opens each site and app: YouTube through one country, ChatGPT through "
            "another. And it makes sure your real address doesn't leak past the VPN.\n\n"
            "In a minute we'll set up the essentials: your VPN app, two browsers and protection. You can change "
            "everything later on the Protection tab."))
        column.insertWidget(0, picture, 0, Qt.AlignmentFlag.AlignLeft)
        column.addStretch()
        return page

    def vpn(self):
        data = self.app_window.data or {}
        found = data.get("clients") or []
        current = data.get("client")
        if current is not None:
            state = tr(f"Нашёл: {current.name} — {current.status()}.", f"Found: {current.name}, {current.status()}.")
        elif found:
            state = tr("Нашёл: ", "Found: ") + ", ".join(item.name for item in found)
        else:
            state = tr("Пока не нашёл программу VPN. Установи v2rayN, Hiddify или Clash Verge, добавь туда свои "
                       "серверы и запусти — Яйцегейт найдёт её сам.",
                       "No VPN app found yet. Install v2rayN, Hiddify or Clash Verge, add your servers and start "
                       "it: Yaytsegate will find it.")
        page, column = self.page(tr("Шаг 1. Программа VPN", "Step 1. Your VPN app"), tr(
            "Яйцегейт не заменяет VPN, а управляет твоей программой VPN. Серверы берутся из неё.\n\n"
            "Что сделать:\n"
            "1. Запусти программу VPN (v2rayN, Hiddify или Clash).\n"
            "2. На вкладке «Серверы» отметь галочками серверы, которым доверяешь.\n"
            "3. На вкладке «Правила» добавь сайты и программы и выбери для них страну.",
            "Yaytsegate doesn't replace your VPN, it drives your VPN app and takes servers from it.\n\n"
            "What to do:\n"
            "1. Start your VPN app (v2rayN, Hiddify or Clash).\n"
            "2. On the Servers tab, tick the servers you trust.\n"
            "3. On the Rules tab, add sites and apps and pick a country for them."))
        note = QFrame(objectName="card")
        line = QVBoxLayout(note)
        line.setContentsMargins(px(12), px(10), px(12), px(10))
        line.addWidget(wrapped(state, "bannerText"))
        column.addWidget(note)
        column.addStretch()
        return page

    def browsers(self, guarded):
        page, column = self.page(tr("Шаг 2. Три браузера", "Step 2. Three browsers"), tr(
            "Сайты узнают человека по cookies, аккаунтам и истории. Поэтому у каждого браузера своя задача — "
            "и тогда приватное не смешается с личным. Яйцегейт сам настроит каждый.",
            "Sites recognise people by cookies, accounts and history. So each browser gets one job, and the private "
            "never mixes with the personal. Yaytsegate sets each one up."))
        inner = QVBoxLayout()
        inner.setContentsMargins(0, 0, px(6), 0)
        inner.setSpacing(px(6))
        self.tiers = browser_ui.TierPanel(self)
        self.tiers.changed.connect(lambda: self.app_window.refresh_browsers())
        inner.addWidget(self.tiers)
        inner.addStretch()
        column.addWidget(self.scrolled(inner), 1)
        return page

    def protection(self, guarded):
        page, column = self.page(tr("Шаг 3. Защита", "Step 3. Protection"), tr(
            "Включено то, что советуем всем. Каждый пункт можно выключить сейчас или позже.",
            "What we suggest for everyone is on. Turn anything off now or later."))
        inner = QVBoxLayout()
        inner.setContentsMargins(0, 0, px(6), 0)
        inner.setSpacing(0)
        self.choices = {}
        settings = privacy_guard.settings()
        for key, title, text, value in (
                ("light", tr("Экономный режим", "Economy mode"), tr(
                    "Меньше места и памяти: без большого списка трекеров (остаётся короткий встроенный), "
                    "фоновая часть отдаёт память Windows. Защита от утечек та же.",
                    "Less disk and memory: no big tracker list (a short built-in one stays), the background part "
                    "hands memory back to Windows. Leak protection is the same."), settings["light"]),
                ("local_ai", tr("Локальная нейросеть", "Local AI"), tr(
                    "Меняет стиль письма прямо на компьютере. Занимает около 3 ГБ на диске и 3 ГБ памяти, "
                    "пока работает. Можно поставить и позже.",
                    "Changes your writing style right on the computer. Takes about 3 GB of disk and 3 GB of "
                    "memory while working. You can add it later."), settings["local_ai"]),
                ("strict", tr("Строгий режим", "Strict mode"), tr(
                    "Сайты из правил открываются только через VPN. Отвалился VPN — они просто не грузятся, "
                    "а не открываются с настоящего адреса.",
                    "Rule sites open only through the VPN. If it drops, they stop loading instead of opening "
                    "from your real address."), True),
                ("guard", tr("Защита браузеров", "Browser protection"), tr(
                    "Звонки и видео в браузере (WebRTC) и HTTP/3 не обходят VPN, геолокация закрыта.",
                    "Browser calls and video (WebRTC) and HTTP/3 don't bypass the VPN; location is closed."), True),
                ("windows", tr("Приватность Windows", "Windows privacy"), tr(
                    "Рекламный ID выключен, сайты не видят список языков, программы — местоположение.",
                    "Advertising ID off, sites don't see your language list, apps don't see your location."), True),
                ("trackers", tr("Блокировать трекеры", "Block trackers"), tr(
                    "Около 80 000 рекламных и следящих адресов (список HaGeZi) не загрузятся.",
                    "About 80,000 ad and tracking hosts (HaGeZi's list) won't load."), True),
                ("links", tr("Чистые ссылки", "Clean links"), tr(
                    "Из ссылок убираются метки слежки: utm, fbclid, si у YouTube и ещё 200 сайтов (ClearURLs).",
                    "Tracking tags leave links: utm, fbclid, YouTube's si and 200 more sites (ClearURLs)."),
                 True)):
            switch = Switch()
            switch.setChecked(bool(value))
            self.choices[key] = switch
            inner.addWidget(set_row(title, text, switch))
        inner.addStretch()
        column.addWidget(self.scrolled(inner), 1)
        return page

    def finish(self):
        admin = "" if integration.state() else tr(
            "\n\nПотом Windows один раз спросит разрешение администратора — для брандмауэра. Нажми «Да».",
            "\n\nThen Windows asks once for administrator permission, for the firewall. Press “Yes”.")
        page, column = self.page(tr("Готово!", "All set!"), tr(
            "Показать, где что находится? Подсвечу каждое место в окне и коротко объясню.\n\n"
            "Гайд всегда можно открыть снова кнопкой «?» внизу слева.",
            "Shall I show you around? I'll highlight each place in the window with a short note.\n\n"
            "Open this guide again any time with the “?” button at the bottom left.") + admin)
        column.addStretch()
        return page

    # navigation
    def go(self, step):
        index = self.stack.currentIndex()
        if step > 0 and index == 3:
            self.apply()
        if step > 0 and index == len(self.pages) - 1:
            self.tour_after = True
            self.accept()
            return
        index = max(0, min(len(self.pages) - 1, index + step))
        self.stack.setCurrentIndex(index)
        self.counter.setText(tr(f"{index + 1} из {len(self.pages)}", f"{index + 1} of {len(self.pages)}"))
        self.back.setVisible(index > 0)
        self.skip.setVisible(index < len(self.pages) - 1)
        self.next.setText(tr("Начать", "Start") if index == 0 else tr("Применить", "Apply") if index == 3 else
                          tr("Показать", "Show me") if index == len(self.pages) - 1 else tr("Далее", "Next"))
        if index == len(self.pages) - 1:
            self.skip.setVisible(False)
            self.back.setText(tr("Закрыть", "Close"))
            self.back.clicked.disconnect()
            self.back.clicked.connect(self.reject)

    def apply(self):
        window = self.app_window
        on = {key: switch.isChecked() for key, switch in self.choices.items()}
        current = privacy_guard.settings()
        if on["guard"] != current["browser_guard"]:
            window.guard_toggle.setChecked(on["guard"])
            window.toggle_guard(on["guard"])
        if on["windows"] != current["windows_privacy"]:
            window.windows_toggle.setChecked(on["windows"])
            window.toggle_windows_privacy(on["windows"])
        if on["light"] != current["light"] or on["local_ai"] != current["local_ai"]:
            window.store_privacy(light=on["light"], local_ai=on["local_ai"])
        self.want_ai = on["local_ai"] and not privacy_tools.models_ready()
        if on["light"]:
            import filter_lists
            filter_lists.drop()
        window.tracker_toggle.setChecked(on["trackers"])
        window.links_toggle.setChecked(on["links"])
        window.store_privacy(block_trackers=on["trackers"], clean_links=on["links"])
        if on["trackers"] or on["links"]:
            window.refresh_lists(force=False)
        window.guide_strict = on["strict"]
        if integration.state() and on["strict"] and not strict_gate.settings().get("enabled"):
            window.store_strict(enabled=True)
            window.sync_firewall(prompt=True)
        window.refresh_browsers()


def run(window):
    """Show the guide; afterwards the tour, then the one-time Windows setup when it hasn't been done."""
    guide = Guide(window)
    guide.exec()
    try:
        privacy_guard.update(guide_done=True)
    except OSError:
        pass

    def setup():
        if not integration.state() and not getattr(window, "setting_up", False):
            window.first_run(strict_default=getattr(window, "guide_strict", True))
        if getattr(guide, "want_ai", False):
            QTimer.singleShot(600, lambda: text_tool(window))
    if guide.tour_after:
        Tour(window, finished=setup).start()
    else:
        QTimer.singleShot(0, setup)


# ------------------------------------------------------------------ the tour

class Tour(QWidget):
    """Dims the window except one place and explains it in a small card next to it."""

    def __init__(self, window, finished=None):
        super().__init__(window)
        self.app_window = window
        self.finished = finished
        self.index = 0
        self.target = QRect()
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.steps = self.make_steps()
        self.bubble = QFrame(self, objectName="tourBubble")
        self.bubble.setFixedWidth(px(320))
        column = QVBoxLayout(self.bubble)
        column.setContentsMargins(px(16), px(14), px(16), px(12))
        column.setSpacing(px(8))
        self.title = label("", "setLabel")
        self.title.setWordWrap(True)
        self.text = wrapped("", "desc")
        column.addWidget(self.title)
        column.addWidget(self.text)
        row = QHBoxLayout()
        self.counter = label("", "desc")
        row.addWidget(self.counter)
        row.addStretch()
        self.close_button = QPushButton(tr("Хватит", "Done"), objectName="quiet")
        self.close_button.clicked.connect(self.stop)
        self.back = QPushButton(tr("Назад", "Back"), objectName="quiet")
        self.back.clicked.connect(lambda: self.show_step(self.index - 1))
        self.next = QPushButton(tr("Далее", "Next"), objectName="primary")
        self.next.clicked.connect(lambda: self.show_step(self.index + 1))
        for button in (self.close_button, self.back, self.next):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(button)
        column.addLayout(row)
        window.installEventFilter(self)

    def make_steps(self):
        w = self.app_window
        steps = [
            (lambda: w.nav[0], 0, tr("Обзор", "Overview"), tr(
                "Здесь видно, где ты под защитой, а где нет. Серые плитки включаются одной кнопкой.",
                "See where you're protected and where not. Grey tiles turn on with one button.")),
            (lambda: w.nav[1], 1, tr("Серверы", "Servers"), tr(
                "Серверы из твоей программы VPN. Отметь галочками те, которым доверяешь: только через них "
                "Яйцегейт будет пускать сайты.",
                "Servers from your VPN app. Tick the ones you trust: Yaytsegate sends sites only through them.")),
            (lambda: w.nav[2], 2, tr("Правила", "Rules"), tr(
                "Добавь сайт или программу и выбери страну. Дальше Яйцегейт сам переключит VPN, когда ты их "
                "откроешь.",
                "Add a site or app and pick a country. Yaytsegate switches the VPN when you open it.")),
            (lambda: w.nav[3], 3, tr("Защита", "Protection"), tr(
                "Всё про приватность: строгий режим, браузеры, трекеры и проверка утечек.",
                "Everything about privacy: strict mode, browsers, trackers and the leak check.")),
            (lambda: w.strict_toggle, 3, tr("Строгий режим", "Strict mode"), tr(
                "Главный выключатель защиты: сайты из правил ходят только через VPN.",
                "The main protection switch: rule sites go only through the VPN.")),
            (lambda: w.browser_panel, 3, tr("Три браузера", "Three browsers"), tr(
                "Каждый день, приватно и максимально скрытно: здесь их можно поменять, установить и настроить.",
                "Every day, private and maximum stealth: change, install and set them up here.")),
            (lambda: w.leak_button, 3, tr("Проверка утечек", "Leak check"), tr(
                "Нажми, когда VPN включён: покажу, что видят сайты, и предложу исправить проблемы.",
                "Press it with the VPN on: you'll see what sites see and get fixes for problems.")),
            (lambda: w.photo_button, 3, tr("Фото и текст", "Photos and text"), tr(
                "Перед отправкой убери из фото место съёмки и камеру, а из текста — телефоны, почту и манеру "
                "письма (локальной нейросетью).",
                "Before sharing, strip the place and camera from photos, and phones, e-mail and writing style "
                "from text (with a local AI).")),
            (lambda: w.help_button, None, tr("Гайд", "Guide"), tr(
                "Этот гайд можно открыть снова в любой момент.", "Open this guide again any time.")),
        ]
        return steps

    def start(self):
        self.setGeometry(self.app_window.rect())
        self.show()
        self.raise_()
        self.show_step(0)

    def stop(self):
        self.app_window.removeEventFilter(self)
        self.hide()
        self.deleteLater()
        if self.finished:
            QTimer.singleShot(0, self.finished)

    def eventFilter(self, watched, event):
        if watched is self.app_window and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            QTimer.singleShot(0, self.place)
        return False

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.stop()
        elif event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.show_step(self.index + 1)
        elif event.key() == Qt.Key.Key_Left:
            self.show_step(self.index - 1)

    def mousePressEvent(self, event):
        event.accept()   # the dimmed window doesn't take clicks while the tour runs

    def show_step(self, index):
        if index >= len(self.steps):
            self.stop()
            return
        self.index = max(0, index)
        getter, page, title, text = self.steps[self.index]
        if page is not None and self.app_window.page_index != page:
            self.app_window.select_page(page)
        self.title.setText(title)
        self.text.setText(text)
        self.counter.setText(f"{self.index + 1}/{len(self.steps)}")
        self.back.setVisible(self.index > 0)
        self.next.setText(tr("Готово", "Finish") if self.index == len(self.steps) - 1 else tr("Далее", "Next"))
        try:
            target = getter()
        except (AttributeError, IndexError):
            target = None
        if target is not None:
            parent = target.parentWidget()
            while parent is not None and not isinstance(parent, QScrollArea):
                parent = parent.parentWidget()
            if parent is not None:
                parent.ensureWidgetVisible(target, px(40), px(120))
        self.current = target
        self.setFocus()
        QTimer.singleShot(260, self.place)   # after the page fade and scrolling

    def place(self):
        if not self.isVisible():
            return
        self.setGeometry(self.app_window.rect())
        target = getattr(self, "current", None)
        try:
            if target is not None and target.isVisible():
                top_left = target.mapTo(self.app_window, QPoint(0, 0))
                self.target = QRect(top_left, target.size()).adjusted(-px(6), -px(6), px(6), px(6))
            else:
                self.target = QRect()
        except RuntimeError:
            self.target = QRect()
        self.bubble.adjustSize()
        size = self.bubble.sizeHint()
        width, height = self.bubble.width(), size.height()
        area = self.rect().adjusted(px(12), px(12), -px(12), -px(12))
        if self.target.isNull():
            x, y = area.center().x() - width // 2, area.center().y() - height // 2
        elif self.target.right() + px(16) + width <= area.right():
            x, y = self.target.right() + px(16), self.target.center().y() - height // 2
        elif self.target.bottom() + px(12) + height <= area.bottom():
            x, y = self.target.left(), self.target.bottom() + px(12)
        else:
            x, y = self.target.left(), self.target.top() - px(12) - height
        x = max(area.left(), min(x, area.right() - width))
        y = max(area.top(), min(y, area.bottom() - height))
        self.bubble.setGeometry(x, y, width, height)
        self.raise_()
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        shade = QPainterPath()
        shade.addRect(QRectF(self.rect()))
        if not self.target.isNull():
            hole = QPainterPath()
            hole.addRoundedRect(QRectF(self.target), px(8), px(8))
            shade = shade.subtracted(hole)
        painter.fillPath(shade, QColor(0, 0, 0, 150))
        if not self.target.isNull():
            painter.setPen(QPen(QColor(C["blue"]), 2))
            painter.drawRoundedRect(QRectF(self.target), px(8), px(8))
        painter.end()


# ------------------------------------------------------------------ privacy tools

def clean_photos(window):
    files, _filter = QFileDialog.getOpenFileNames(window, tr("Фото без скрытых данных", "Photos without hidden data"),
                                                  str(Path.home() / "Pictures"),
                                                  tr("Изображения", "Images") + f" ({' '.join(privacy_tools.PHOTO_TYPES)})")
    if not files:
        return

    def work():
        done, failed = [], []
        for item in files:
            try:
                done.append(privacy_tools.clean_photo(item))
            except OSError as error:
                failed.append(f"{Path(item).name}: {error}")
        return done, failed

    def finished(result, error):
        if error:
            alert(window, product.NAME, str(error))
            return
        done, failed = result
        text = tr(f"Сохранено копий без скрытых данных: {len(done)}. Рядом с оригиналами, с пометкой «(clean)». "
                  "Убраны место съёмки (GPS), модель и серийный номер камеры, дата и программа.",
                  f"Copies without hidden data saved: {len(done)}. Next to the originals, marked “(clean)”. "
                  "Removed: GPS place, camera model and serial, date and software.")
        if failed:
            text += "\n\n" + tr("Не получилось: ", "Failed: ") + "\n".join(failed)
        if show_dialog(window, tr("Фото", "Photos"), tr("Готово", "Done"), text,
                       actions=(("close", tr("Закрыть", "Close")), ("open", tr("Открыть папку", "Open folder"))),
                       default="close") == "open" and done:
            import os
            os.startfile(str(Path(done[0]).parent))
    run_task(window, work, finished)


class Relay(QObject):
    moved = Signal(int)


class TextTool(Dialog):
    def __init__(self, window):
        super().__init__(window)
        self.app_window = window
        self.setWindowTitle(tr("Текст без личного", "Text without personal details"))
        self.setMinimumWidth(px(600))
        self.resize(px(680), px(640))
        body = self.content()
        body.setContentsMargins(px(26), 0, px(26), px(22))
        body.setSpacing(px(10))
        headline = label(tr("Текст без личного", "Text without personal details"), "big")
        body.addWidget(headline)
        body.addWidget(wrapped(tr(
            "Вставь текст перед публикацией. «Убрать личное» заменит почту, телефоны, карты, IP и ники. "
            "«Переписать» перескажет текст локальной нейросетью, чтобы автора нельзя было узнать по стилю. "
            "Текст не уходит из компьютера.",
            "Paste text before posting. “Remove personal” replaces e-mail, phones, cards, IPs and handles. "
            "“Rewrite” retells it with a local AI so the author can't be recognised by style. "
            "The text never leaves the computer."), "muted"))
        self.source = QPlainTextEdit()
        self.source.setPlaceholderText(tr("Твой текст", "Your text"))
        body.addWidget(self.source, 1)
        row = QHBoxLayout()
        scrub = QPushButton(tr("Убрать личное", "Remove personal"), objectName="primary")
        scrub.clicked.connect(self.scrub)
        row.addWidget(scrub)
        self.model = Select()
        row.addWidget(self.model)
        self.rewrite_button = QPushButton(tr("Переписать", "Rewrite"), objectName="quiet")
        self.rewrite_button.clicked.connect(self.rewrite)
        row.addWidget(self.rewrite_button)
        row.addStretch()
        body.addLayout(row)
        self.status = wrapped("", "desc")
        body.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.hide()
        body.addWidget(self.progress)
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.result.setPlaceholderText(tr("Результат", "Result"))
        body.addWidget(self.result, 1)
        bottom = QHBoxLayout()
        bottom.addStretch()
        copy = QPushButton(tr("Скопировать", "Copy"), objectName="quiet")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.result.toPlainText()))
        bottom.addWidget(copy)
        body.addLayout(bottom)
        self.models = None
        QTimer.singleShot(0, self.look_for_ai)

    def look_for_ai(self):
        def finished(models, _error):
            self.models = models
            self.model.clear()
            if models is None:
                self.model.addItem(tr("Нейросеть не найдена", "No local AI"), None)
                self.rewrite_button.setText(tr("Установить нейросеть", "Install local AI"))
            elif not models:
                self.model.addItem(privacy_tools.SUGGESTED_MODEL, None)
                self.rewrite_button.setText(tr("Скачать модель (~2 ГБ)", "Download model (~2 GB)"))
            else:
                for name in models:
                    self.model.addItem(name, name)
                self.rewrite_button.setText(tr("Переписать", "Rewrite"))
        run_task(self, privacy_tools.models, finished)

    def scrub(self):
        text, found = privacy_tools.scrub(self.source.toPlainText(), russian())
        self.result.setPlainText(text)
        total = sum(found.values())
        self.status.setText(tr(f"Заменено: {total}.", f"Replaced: {total}.") if total else
                            tr("Ничего личного не нашёл. Имена и места ищет только нейросеть.",
                               "Nothing personal found. Only the AI finds names and places."))

    def rewrite(self):
        if self.models is None:
            self.install_ollama()
            return
        if not self.models:
            self.pull()
            return
        text = self.source.toPlainText().strip()
        if not text:
            return
        model = self.model.currentData()
        first, _found = privacy_tools.scrub(text, russian())
        self.rewrite_button.setEnabled(False)
        self.status.setText(tr("Нейросеть переписывает текст… это может занять минуту.",
                               "The AI is rewriting the text… this may take a minute."))

        def finished(result, error):
            self.rewrite_button.setEnabled(True)
            if error:
                self.status.setText(str(error))
                return
            self.result.setPlainText(result)
            self.status.setText(tr("Готово. Перечитай: нейросеть может ошибаться.",
                                   "Done. Read it through: the AI can make mistakes."))
        run_task(self, lambda: privacy_tools.rewrite(first, model, russian()), finished)

    def install_ollama(self):
        if show_dialog(self, tr("Нейросеть", "Local AI"), tr("Установить Ollama?", "Install Ollama?"), tr(
                "Ollama — бесплатная программа, которая запускает нейросети прямо на компьютере, без интернета "
                "и без отправки текста куда-либо. Ставится через winget (около 1 ГБ), потом понадобится скачать "
                "модель (около 2 ГБ).",
                "Ollama is a free app that runs AI models right on your computer, offline, without sending text "
                "anywhere. Installed with winget (about 1 GB); then a model is downloaded (about 2 GB)."),
                actions=(("cancel", tr("Отмена", "Cancel")), ("yes", tr("Установить", "Install"))),
                default="yes") != "yes":
            return
        offer = browser_roles.Offer("Ollama", "Ollama.Ollama", "tool", "", "", "https://ollama.com")
        self.rewrite_button.setEnabled(False)
        self.status.setText(tr("Устанавливаю Ollama…", "Installing Ollama…"))

        def finished(_result, error):
            self.rewrite_button.setEnabled(True)
            self.status.setText(str(error) if error else tr("Ollama установлена.", "Ollama is installed."))
            QTimer.singleShot(4000, self.look_for_ai)
        run_task(self, lambda: browser_roles.install(offer), finished)

    def pull(self):
        model = privacy_tools.SUGGESTED_MODEL
        self.rewrite_button.setEnabled(False)
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.show()
        self.status.setText(tr(f"Скачиваю модель {model}…", f"Downloading {model}…"))
        relay = Relay(self)
        relay.moved.connect(lambda value: self.progress.setValue(value))

        def report(fraction, _status):
            if fraction is not None:
                relay.moved.emit(int(fraction * 1000))

        def finished(_result, error):
            self.rewrite_button.setEnabled(True)
            self.progress.hide()
            self.status.setText(str(error) if error else tr("Модель скачана.", "The model is ready."))
            self.look_for_ai()
        run_task(self, lambda: privacy_tools.pull(model, report), finished)


def text_tool(window):
    TextTool(window).exec()
