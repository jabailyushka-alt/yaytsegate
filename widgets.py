"""Small building blocks shared by the settings window and its dialogs."""
from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea,
                               QVBoxLayout)

from i18n import tr
from interface import Dialog, px


def label(text="", style=""):
    element = QLabel(text, objectName=style)
    element.setTextFormat(Qt.TextFormat.PlainText)
    return element


def wrapped(text="", style="detail"):
    element = label(text, style)
    element.setWordWrap(True)
    return element


def set_row(title, desc="", control=None):
    """A Notion settings row: name and a grey explanation on the left, the control on the right."""
    frame = QFrame(objectName="setRow")
    line = QHBoxLayout(frame)
    line.setContentsMargins(px(2), px(12), px(2), px(12))
    line.setSpacing(px(24))
    text = QVBoxLayout()
    text.setSpacing(2)
    text.addWidget(label(title, "setLabel"))
    frame.note = wrapped(desc, "desc")
    if not desc:  # showing a widget that has no parent yet would open it as a separate window
        frame.note.hide()
    text.addWidget(frame.note)
    line.addLayout(text, 1)
    if control is not None:
        line.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
    return frame


def describe(row, text):
    row.note.setText(text)
    row.note.setVisible(bool(text))


def show_dialog(parent, title, headline, details="", *, actions=None, default="close", danger=False,
                hold=0, extra=None, on_top=False):
    """A small friendly dialog. `hold` keeps the confirming button locked for a few seconds."""
    actions = actions or (("close", tr("Закрыть", "Close")),)
    dialog = Dialog(parent)
    if on_top:
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(420)
    dialog.resize(490, 0)
    body = dialog.content()
    body.setContentsMargins(26, 4, 26, 22)
    body.setSpacing(16)
    main = label(headline, "big")
    main.setWordWrap(True)
    body.addWidget(main)
    if details:
        content = wrapped(details, "muted")
        content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        if len(details) > 560:
            scroll = QScrollArea(widgetResizable=True)
            scroll.setMinimumHeight(170)
            scroll.setMaximumHeight(330)
            scroll.setWidget(content)
            body.addWidget(scroll)
        else:
            body.addWidget(content)
    if extra is not None:
        body.addWidget(extra)
    row = QHBoxLayout()
    row.addStretch()
    for index, (key, caption) in enumerate(actions, start=1):
        button = QPushButton(caption, objectName="quiet" if key in ("cancel", "close") and len(actions) > 1 else "")
        if key == "yes":
            button.setObjectName("privacy" if danger else "primary")
            if hold:
                remaining = [hold]
                button.setEnabled(False)
                button.setText(f"{caption} · {hold}")

                def tick(button=button, caption=caption, remaining=remaining):
                    remaining[0] -= 1
                    if remaining[0] <= 0:
                        button.setEnabled(True)
                        button.setText(caption)
                        timer.stop()
                    else:
                        button.setText(f"{caption} · {remaining[0]}")
                timer = QTimer(dialog, interval=1000)
                timer.timeout.connect(tick)
                timer.start()
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda _checked=False, code=index: dialog.done(code))
        row.addWidget(button)
        if key == default:
            button.setDefault(True)
            button.setFocus()
    body.addLayout(row)
    result = dialog.exec()
    return actions[result - 1][0] if 0 < result <= len(actions) else None


def alert(parent, title, details):
    import diagnostics
    diagnostics.log("shown", f"{title}: {details}")
    show_dialog(parent, title, title, details)


def confirm(parent, title, headline, details="", *, action=None, danger=False, hold=0, extra=None):
    action = action or tr("Продолжить", "Continue")
    return show_dialog(parent, title, headline, details, actions=(("cancel", tr("Отмена", "Cancel")), ("yes", action)),
                       default="cancel", danger=danger, hold=hold, extra=extra) == "yes"


def ask_text(parent, title, headline, placeholder="", *, secret=False):
    dialog = Dialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(420)
    body = dialog.content()
    body.setContentsMargins(26, 4, 26, 22)
    body.setSpacing(14)
    body.addWidget(wrapped(headline, "section"))
    field = QLineEdit(placeholderText=placeholder)
    if secret:
        field.setEchoMode(QLineEdit.EchoMode.Password)
    body.addWidget(field)
    row = QHBoxLayout()
    row.addStretch()
    cancel = QPushButton(tr("Отмена", "Cancel"), objectName="quiet")
    accept = QPushButton(tr("Сохранить", "Save"), objectName="primary")
    cancel.clicked.connect(dialog.reject)
    accept.clicked.connect(dialog.accept)
    field.returnPressed.connect(dialog.accept)
    row.addWidget(cancel)
    row.addWidget(accept)
    body.addLayout(row)
    return field.text().strip() if dialog.exec() else None


class Task(QThread):
    """Run one blocking call off the interface thread."""
    done = Signal(object, object)

    def __init__(self, parent, work):
        super().__init__(parent)
        self.work = work

    def run(self):
        try:
            self.done.emit(self.work(), None)
        except Exception as error:  # reported to the user by the caller
            self.done.emit(None, error)


TASKS = set()


def run_task(parent, work, finished):
    """Run `work` in a thread and call `finished(result, error)` on the interface thread."""
    task = Task(QApplication.instance(), work)  # outlives a window that is rebuilt or closed
    TASKS.add(task)  # keep the Python wrapper alive while the thread runs

    def done(result, error):
        try:
            finished(result, error)
        except RuntimeError:  # the window that asked is already gone
            pass
        finally:
            TASKS.discard(task)
    task.done.connect(done)
    task.finished.connect(task.deleteLater)
    task.start()
    return task
