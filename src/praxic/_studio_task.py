"""Keep file checks and offline exports off the GUI thread."""

from PySide6.QtCore import QThread, Qt
from PySide6.QtWidgets import QDialog, QProgressBar

from ._studio_widgets import layout, text


class _Worker(QThread):
    def __init__(self, work):
        super().__init__()
        self.work = work
        self.error = None
        self.value = None

    def run(self):
        try:
            self.value = self.work()
        except Exception as exc:
            self.error = exc


class _Wait(QDialog):
    def reject(self):
        # A file operation already committing its output cannot be dismissed.
        pass


def perform(parent, message, work):
    """Wait for a filesystem operation while the Qt event loop keeps painting."""
    dialog = _Wait(parent)
    dialog.setWindowTitle("Praxic Studio")
    dialog.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
    dialog.setMinimumWidth(365)
    outer = layout(dialog, gap=18, margins=(22, 23, 22, 20))
    outer.addWidget(text(message, "label", wrap=True))
    progress = QProgressBar()
    progress.setRange(0, 0)
    progress.setAccessibleName(message)
    outer.addWidget(progress)
    worker = _Worker(work)
    worker.start()
    # Avoid a flash for small documents. All Qt updates stay on this thread.
    if not worker.wait(75):
        worker.finished.connect(dialog.accept)
        if not worker.isFinished():
            dialog.exec()
        worker.wait()
    dialog.deleteLater()
    if worker.error is not None:
        raise worker.error
    return worker.value
