"""Einstiegspunkt für RenamePaper (`python -m renamepaper`)."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtWidgets import QApplication

from .gui.main_window import MainWindow
from .gui.styles import load_app_icon


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("RenamePaper.Desktop.App")
        except Exception:
            pass

    args = sys.argv if argv is None else argv
    app = QApplication(args)
    app.setApplicationName("RenamePaper")
    app.setOrganizationName("RenamePaper")
    app.setWindowIcon(load_app_icon())

    initial_files = args[1:] if len(args) > 1 else []
    window = MainWindow(initial_files=initial_files)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
