"""Einstiegspunkt für ReNamePaper (`python -m renamepaper`)."""

from __future__ import annotations

import ctypes
from pathlib import Path
import sys

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from .applog import setup_logging
from .config import get_config_dir
from .gui.main_window import MainWindow
from .gui.styles import load_app_icon
from .single_instance import SingleInstance


class _ReNamePaperApp(QApplication):
    """QApplication-Unterklasse mit Unterstützung für macOS-FileOpen-Events (Finder / Dock-Drag-&-Drop)."""

    def __init__(self, argv: list[str]) -> None:
        super().__init__(argv)
        self._main_window: MainWindow | None = None
        self._queued_open_paths: list[str] = []

    def attach_window(self, window: MainWindow) -> None:
        self._main_window = window
        if self._queued_open_paths:
            queued = list(self._queued_open_paths)
            self._queued_open_paths.clear()
            window.add_pdf_files([Path(p) for p in queued])

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.FileOpen:
            file_path = event.file()  # type: ignore[attr-defined]
            if file_path:
                if self._main_window is not None:
                    self._main_window.add_pdf_files([Path(file_path)])
                else:
                    self._queued_open_paths.append(file_path)
            return True
        return super().event(event)


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ReNamePaper.Desktop.App")
        except Exception:
            pass

    args = sys.argv if argv is None else argv
    app = _ReNamePaperApp(args)
    app.setApplicationName("ReNamePaper")
    app.setOrganizationName("ReNamePaper")
    app.setWindowIcon(load_app_icon())

    # macOS LaunchServices übergibt gelegentlich "-psn_..." als Argument -> herausfiltern
    initial_files = [a for a in args[1:] if a and not a.startswith("-psn_")] if len(args) > 1 else []
    instance = SingleInstance(get_config_dir())
    if not instance.acquire():
        if instance.send_files(initial_files):
            return 0
        # Das andere Fenster antwortet nicht (z. B. abgestürzt oder beim Beenden): normal starten
        instance.acquire()

    # Erst jetzt: ein zweiter Start, der nur Dateien übergibt, soll das Protokoll des ersten nicht anfassen
    setup_logging(get_config_dir())
    window = MainWindow(initial_files=initial_files)
    instance.files_received.connect(window.open_from_other_instance)
    window.closing.connect(instance.release)
    app.attach_window(window)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
