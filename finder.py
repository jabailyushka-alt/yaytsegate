"""Settings search in the style of Notion's quick find.

The results are a card inside the main window (never a separate window, so nothing can stay behind on
the screen when the window hides): the setting's name, the page it lives on in grey, ↑ ↓ to move,
Enter to open, Esc to close.
"""
from PySide6.QtCore import QEvent, QObject, QPoint, QTimer, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from i18n import tr
from interface import px
from widgets import label

LIMIT = 8


class Finder(QFrame):
    def __init__(self, window, field, pages, page_names, jump):
        super().__init__(window, objectName="finderPanel")
        self.window_, self.field, self.pages, self.page_names, self.jump = window, field, pages, page_names, jump
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(px(6), px(6), px(6), px(6))
        self.column.setSpacing(px(2))
        self.rows, self.found, self.current = [], [], 0
        self.hide()
        field.installEventFilter(self)
        self.keys = _Keys(self)
        field.installEventFilter(self.keys)

    def index(self):
        """Every setting and section title on the pages right now (built fresh: pages are rebuilt sometimes)."""
        found = {}
        for page_index in range(self.pages.count()):
            for item in self.pages.widget(page_index).findChildren(QLabel):
                text = " ".join(item.text().split())
                if text and item.objectName() in ("setLabel", "section") and len(text) < 70 and "<" not in text:
                    found.setdefault(text, (page_index, item))
        return found

    def search(self, text):
        query = text.strip().casefold()
        if not query:
            self.hide()
            return
        items = self.index()
        starts = [key for key in items if key.casefold().startswith(query)]
        contains = [key for key in items if query in key.casefold() and key not in starts]
        self.found = [(key, *items[key]) for key in (sorted(starts) + sorted(contains))[:LIMIT]]
        self.current = 0
        self.fill()

    def fill(self):
        for row in self.rows:
            row.hide()
            row.deleteLater()
        self.rows = []
        if not self.found:
            empty = label(tr("Ничего не нашлось", "Nothing found"), "desc")
            empty.setContentsMargins(px(10), px(8), px(10), px(8))
            self.rows.append(empty)
            self.column.addWidget(empty)
        for number, (title, page_index, _item) in enumerate(self.found):
            row = QPushButton(objectName="finderRow")
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            row.setFixedHeight(px(34))
            line = QHBoxLayout(row)
            line.setContentsMargins(px(10), 0, px(10), 0)
            name = label(title, "setLabel")
            place = label(self.page_names[page_index] if page_index < len(self.page_names) else "", "desc")
            for part in (name, place):
                part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            line.addWidget(name, 1)
            line.addWidget(place)
            row.clicked.connect(lambda _checked=False, number=number: self.choose(number))
            self.rows.append(row)
            self.column.addWidget(row)
        self.mark()
        self.place()
        self.show()
        self.raise_()

    def place(self):
        corner = self.field.mapTo(self.window_, QPoint(0, self.field.height() + px(4)))
        width = max(px(320), self.field.width())
        self.setFixedWidth(width)
        self.adjustSize()
        self.move(corner)

    def mark(self):
        for number, row in enumerate(self.rows):
            if isinstance(row, QPushButton):
                row.setProperty("current", number == self.current)
                row.style().unpolish(row)
                row.style().polish(row)

    def step(self, delta):
        if self.found:
            self.current = (self.current + delta) % len(self.found)
            self.mark()

    def choose(self, number=None):
        number = self.current if number is None else number
        if not 0 <= number < len(self.found):
            return
        title, page_index, item = self.found[number]
        self.hide()
        self.field.clear()
        self.field.clearFocus()
        self.jump(page_index, item)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.FocusOut:
            QTimer.singleShot(150, lambda: None if self.field.hasFocus() else self.hide())
        elif event.type() == QEvent.Type.FocusIn and self.field.text().strip():
            self.search(self.field.text())
        return False


class _Keys(QObject):
    def __init__(self, finder):
        super().__init__(finder)
        self.finder = finder

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.KeyPress or not self.finder.isVisible():
            return False
        key = event.key()
        if key == Qt.Key.Key_Down:
            self.finder.step(1)
        elif key == Qt.Key.Key_Up:
            self.finder.step(-1)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.finder.choose()
        elif key == Qt.Key.Key_Escape:
            self.finder.hide()
        else:
            return False
        return True
