"""Regression: a finished background task must not break the next one (rules list stayed empty)."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QWidget

import settings_app


def wait_for(condition, timeout=3000):
    loop = QEventLoop()
    timer = QTimer(interval=10)
    timer.timeout.connect(lambda: loop.quit() if condition() else None)
    timer.start()
    QTimer.singleShot(timeout, loop.quit)
    loop.exec()
    timer.stop()


class RunTaskTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_tasks_after_finished_ones_still_run(self):
        owner = QWidget()
        results = []
        settings_app.run_task(owner, lambda: 1, lambda result, error: results.append(result))
        wait_for(lambda: results)
        QCoreApplication.sendPostedEvents(None, 0)  # deleteLater of the finished task
        for _ in range(3):
            QCoreApplication.processEvents()
        settings_app.run_task(owner, lambda: 2, lambda result, error: results.append(result))
        wait_for(lambda: len(results) == 2)
        self.assertEqual(results, [1, 2])
        self.assertFalse(settings_app.TASKS)

    def test_callback_for_a_closed_window_is_ignored(self):
        owner = QWidget()
        done = []
        settings_app.run_task(owner, lambda: 1, lambda result, error: (done.append(1), owner.close()))
        owner.deleteLater()
        wait_for(lambda: done)
        self.assertEqual(done, [1])


if __name__ == "__main__":
    unittest.main()
