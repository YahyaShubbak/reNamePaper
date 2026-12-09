"""Einstiegspunkt für RenamePaper (`python -m renamepaper`)."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from .gui.main_window import MainWindow


def main(argv: list[str] | None = None) -> int:
    args = sys.argv if argv is None else argv
    app = QApplication(args)
    app.setApplicationName("RenamePaper")
    app.setOrganizationName("RenamePaper")

    initial_files = args[1:] if len(args) > 1 else []
    window = MainWindow(initial_files=initial_files)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
