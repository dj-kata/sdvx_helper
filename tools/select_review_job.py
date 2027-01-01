"""One modal job per reviewer. No Qt calls from the worker or its callbacks."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from time import monotonic

from tools.select_progress import Cancelled, scope, status


class Job:
    def __init__(self, stage):
        self.cancel = Event()
        self._lock = Lock()
        self._sample = (stage, None, None, monotonic())

    def record(self, stage, done=None, total=None):
        with self._lock:
            start = self._sample[3] if self._sample[0] == stage else monotonic()
            self._sample = (stage, done, total, start)
        if self.cancel.is_set():
            raise Cancelled()

    def display(self):
        with self._lock:
            stage, done, total, start = self._sample
        if self.cancel.is_set():
            stage += "（安全な区切りで中止予定）"
        return status(stage, done, total, monotonic() - start), "中断不可" in stage

    def execute(self, action):
        with scope(self.record):
            self.record(self._sample[0])
            # Do not check cancellation after atomic publication.
            return action()


class Jobs:
    running = False

    def run(self, title, action):
        if self.running:
            raise ValueError("処理中です。完了後に操作してください")
        self.running = True
        try:
            return self._modal(title, action)
        except Cancelled as exc:
            raise ValueError("処理を中止しました。確定済みの出力は保持されます。") from exc
        finally:
            self.running = False

    def _modal(self, title, action):
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QVBoxLayout

        job = Job(title)

        class Dialog(QDialog):
            def reject(self):
                job.cancel.set()
                cancel.setEnabled(False)

            def closeEvent(self, event):
                self.reject()
                event.ignore()

        dialog = Dialog(QApplication.activeModalWidget())
        dialog.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        dialog.setWindowTitle(title)
        dialog.setMinimumWidth(480)
        layout = QVBoxLayout(dialog)
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(label)
        cancel = QPushButton("キャンセル")
        cancel.clicked.connect(dialog.reject)
        layout.addWidget(cancel)
        clock = QTimer(dialog)
        future = None

        def poll():
            if future is not None and future.done():
                dialog.accept()
                return
            message, locked = job.display()
            label.setText(message)
            cancel.setEnabled(not locked and not job.cancel.is_set())

        def start():
            nonlocal future
            future = pool.submit(job.execute, action)

        with ThreadPoolExecutor(max_workers=1) as pool:
            poll()
            clock.timeout.connect(poll)
            clock.start(250)
            # The dialog event loop must be running even for initial analysis.
            QTimer.singleShot(0, start)
            dialog.exec()
            clock.stop()
            dialog.deleteLater()
            if future is None:
                raise Cancelled()
            return future.result()
