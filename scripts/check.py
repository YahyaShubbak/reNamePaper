"""Tests after installing and updating whether the packages really work together.

Importing them is not enough: problems between packages often show up only when they are used.
Called by scripts/launcher.py, see [tool.launcher] in pyproject.toml. Settings and models of the user are not touched.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import os
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))


def read_a_paper(folder: Path) -> None:
    import pymupdf

    from renamepaper.extractor import extract_paper_metadata
    from renamepaper.formatter import build_filename
    from renamepaper.models import AppSettings

    pdf = folder / "download.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((130, 40), "Journal of Magnetism and Magnetic Materials 381 (2015) 292-296", fontsize=9)
        page.insert_text((50, 170), "Stray fields above magnetic domains", fontsize=17)
        page.insert_text((50, 200), "A. Muster, B. Beispiel", fontsize=11)
        doc.save(pdf)
    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=False)
    name = build_filename(extract_paper_metadata(pdf, settings), settings)
    assert name == "2015-Muster-J. Magn. Magn. Mater.-381-292-296-Stray fields above magnetic domains.pdf", name


def ask_a_server(_folder: Path) -> None:
    import requests

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"title": "Test"}')

        def log_message(self, *_args: object) -> None:
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server, requests.Session() as session:
        threading.Thread(target=server.handle_request, daemon=True).start()
        session.trust_env = False  # no proxy
        assert session.get(f"http://127.0.0.1:{server.server_port}", timeout=10).json() == {"title": "Test"}


def draw_the_window(folder: Path) -> None:
    from PySide6.QtWidgets import QApplication

    from renamepaper.config import ConfigStore
    from renamepaper.gui.main_window import MainWindow
    from renamepaper.gui.styles import load_app_icon

    app = QApplication([])
    assert not load_app_icon().isNull(), "no icon"
    window = MainWindow(config_store=ConfigStore(folder / "settings"))
    window.show()
    app.processEvents()
    colors = window.grab().toImage()
    assert len({colors.pixel(x, y) for x in range(0, colors.width(), 9) for y in range(0, colors.height(), 9)}) > 3, "empty"
    window.close()


def show_progress(_folder: Path) -> None:
    from pacman_prog_bar import MultiPacmanProgress

    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    terminal = Terminal()
    with MultiPacmanProgress(layout="download", stream=terminal) as bars:
        bars.update(bars.add_bar("AI model", 3e9), 3e9)
    assert "AI model" in terminal.getvalue() and "100%" in terminal.getvalue(), terminal.getvalue()


def main() -> int:
    result = 0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        for name in ("HOME", "APPDATA", "LOCALAPPDATA", "XDG_DATA_HOME"):
            os.environ[name] = folder
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["TERM"] = "xterm"  # show_progress draws nothing in a "dumb" one
        for check in (read_a_paper, ask_a_server, draw_the_window, show_progress):
            try:
                check(Path(folder))
                print(f"  [OK] {check.__name__}")
            except Exception as error:
                result = 1
                print(f"  [!] {check.__name__}: {type(error).__name__}: {error}")
    return result


if __name__ == "__main__":
    sys.exit(main())
