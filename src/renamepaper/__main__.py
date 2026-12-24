"""Einstiegspunkt für ReNamePaper (`python -m renamepaper`)."""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import sys
import time

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from .applog import setup_logging
from .config import get_config_dir
from .gui.main_window import MainWindow
from .gui.styles import load_app_icon
from .i18n import norm_lang, tr
from .models import AppSettings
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

    def take_queued_open_paths(self, wait_sec: float) -> list[str]:
        """Dateien, die macOS erst nach dem Start als Ereignis nachliefert (Öffnen im Finder)."""
        end = time.monotonic() + wait_sec
        while not self._queued_open_paths and time.monotonic() < end:
            self.processEvents()
            time.sleep(0.01)
        queued, self._queued_open_paths = self._queued_open_paths, []
        return queued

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


def _report_no_answer() -> None:
    # Nur lesen, nicht über ConfigStore: Der würde eine beschädigte Datei des laufenden Fensters verschieben
    lang = AppSettings().language
    try:
        lang = json.loads((get_config_dir() / "settings.json").read_text(encoding="utf-8"))["language"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if sys.stderr is not None:
        print(tr("en", "instance_no_answer_body"), file=sys.stderr, flush=True)
    QMessageBox.warning(None, "ReNamePaper", tr(norm_lang(lang), "instance_no_answer_body"))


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
    # Absolute Pfade: Eine vorgemerkte Umbenennung muss auch nach einem Start aus einem anderen Ordner gelten
    initial_files = [os.path.abspath(a) for a in args[1:] if a and not a.startswith("-psn_")]
    instance = SingleInstance(get_config_dir())
    if not instance.acquire():
        if sys.platform == "darwin" and not initial_files:
            initial_files = app.take_queued_open_paths(1.0)
        result = instance.acquire_or_hand_over(initial_files)
        if result == "handed_over":
            return 0
        if result == "no_answer":
            _report_no_answer()
            return 1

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
