"""Protokoll, Rechtefehler und langsame Aktionen außerhalb des GUI-Threads."""

from __future__ import annotations

import errno
import logging
import os
from pathlib import Path
import sys
import threading
import time

from PySide6.QtWidgets import QApplication, QMessageBox
import pytest
import requests

from renamepaper import applog, extractor, file_lock, local_llm
from renamepaper.config import ConfigStore
from renamepaper.gui import edit_dialog, main_window as mw
from renamepaper.gui.edit_dialog import EditPaperDialog
from renamepaper.gui.main_window import MainWindow
from renamepaper.local_llm import LocalTitleLLM, take_ai_failure
from renamepaper.models import AppSettings, PaperItem, PaperMetadata, RenameStatus

SLOW = 1.0  # Sekunden, die eine nachgestellte langsame Aktion dauert
MAX_BLOCK = 0.2


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app, tmp_path):
    store = ConfigStore(config_dir=tmp_path / "cfg")
    settings = store.load_settings()
    settings.language = "de"
    settings.local_llm_enabled = False
    settings.online_doi_lookup = False
    store.save_settings(settings)
    window = MainWindow(config_store=store)
    yield window
    for item in window.items:
        item.status = RenameStatus.READY
    window.close()


@pytest.fixture
def logfile(tmp_path):
    path = applog.setup_logging(tmp_path / "data")
    assert path is not None
    path.write_text("")
    yield path
    for handler in [h for h in applog.log.handlers if isinstance(h, logging.FileHandler)]:
        applog.log.removeHandler(handler)
        handler.close()


def _entries(path: Path) -> list[str]:
    return [line for line in path.read_text(encoding="utf-8").splitlines() if " WARNING " in line or " ERROR " in line]


def _pump_until(app, condition, timeout: float = 6.0) -> float:
    """Lässt die Ereignisschleife laufen und gibt die längste Blockade zurück."""
    longest = 0.0
    end = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < end, "Zeitüberschreitung"
        start = time.monotonic()
        app.processEvents()
        longest = max(longest, time.monotonic() - start)
        time.sleep(0.005)
    return longest


def _add(win: MainWindow, path: Path, target: str = "neu.pdf", status=RenameStatus.READY) -> PaperItem:
    path.write_bytes(b"%PDF-1.4")
    item = PaperItem(original_path=path)
    item.metadata = PaperMetadata(title="T", page_count=3)
    item.target_filename = target
    item.status = status
    win.items.append(item)
    win.table.insertRow(win.table.rowCount())
    win._populate_row(win.table.rowCount() - 1, item)
    return item


# --- Protokoll ---


class _Resp:
    def __init__(self, status: int, body: dict) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> dict:
        return self._body


@pytest.fixture
def ai_ready(monkeypatch):
    monkeypatch.setattr(local_llm, "is_runtime_ready", lambda: True)
    monkeypatch.setattr(local_llm, "is_model_ready", lambda *_a: True)
    take_ai_failure()
    yield
    take_ai_failure()


def _ask() -> dict | None:
    return LocalTitleLLM.extract_metadata_from_text("GEHEIMER PDF-TEXT " * 30)


def test_http_400_from_ai_is_logged_once_without_text_or_key(logfile, ai_ready, monkeypatch):
    server = ("http://127.0.0.1:1", "SCHLUESSEL", threading.Semaphore(1))
    monkeypatch.setattr(LocalTitleLLM, "_acquire_server", classmethod(lambda cls, _p: server))
    body = {"error": {"type": "invalid_request_error", "message": "GEHEIMER PDF-TEXT"}}
    monkeypatch.setattr(local_llm._LOCAL_SESSION, "post", lambda *_a, **_k: _Resp(400, body))
    assert _ask() is None
    entries = _entries(logfile)
    assert len(entries) == 1 and "HTTP 400 invalid_request_error" in entries[0]
    assert "GEHEIM" not in logfile.read_text(encoding="utf-8")
    assert "SCHLUESSEL" not in logfile.read_text(encoding="utf-8")
    assert take_ai_failure() is True


@pytest.mark.skipif(sys.platform == "win32", reason="Shell-Skript als Ersatz-Server")
def test_failed_server_start_is_logged_with_its_output(logfile, ai_ready, monkeypatch, tmp_path):
    exe = tmp_path / "llama-server"
    exe.write_text("#!/bin/sh\necho 'api_key: abc'\necho 'unknown argument: --no-webui'\nexit 3\n")
    exe.chmod(0o755)
    model = tmp_path / "modell.gguf"
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(local_llm, "get_llama_server_path", lambda: exe)
    monkeypatch.setattr(local_llm, "resolve_model_path", lambda *_a: model)
    monkeypatch.setattr(local_llm.sys, "platform", "linux")
    assert _ask() is None
    entries = _entries(logfile)
    assert len(entries) == 1
    assert "Exit 3" in entries[0] and "unknown argument" in entries[0] and "api_key" not in entries[0]
    assert take_ai_failure() is True


def test_cancelled_ai_job_is_no_failure(logfile, ai_ready, monkeypatch):
    def start(cls, _path):
        cls.unload()  # „Abbrechen“ während des Starts

    monkeypatch.setattr(LocalTitleLLM, "_ensure_server_running", classmethod(start))
    with LocalTitleLLM.job():
        assert _ask() is None
    assert take_ai_failure() is False
    assert _entries(logfile) == []


def test_crossref_timeout_is_logged_once(logfile, monkeypatch):
    def get(*_a, **_k):
        raise requests.ConnectTimeout("timed out")

    monkeypatch.setattr(extractor.requests, "get", get)
    assert extractor.fetch_crossref_metadata("10.1000/xyz") is None
    entries = _entries(logfile)
    assert len(entries) == 1 and "api.crossref.org" in entries[0] and "ConnectTimeout" in entries[0]


def test_crossref_rate_limit_is_respected_and_retried(monkeypatch):
    monkeypatch.setattr(extractor, "_CROSSREF_LIMITER", extractor._RateLimiter(0.01))
    active, peak, calls = [], [], []
    lock = threading.Lock()

    class Resp:
        headers = {"Retry-After": "0"}

        def iter_content(self, _size):
            return iter(())

        def __init__(self, status: int) -> None:
            self.status_code = status

        def json(self) -> dict:
            return {"message": {"title": ["Titel"], "type": "journal-article"}}

    def get(url, **_k):
        with lock:
            active.append(1)
            peak.append(len(active))
            calls.append(url)
            first = calls.count(url) == 1 and url.endswith("a")
        time.sleep(0.02)
        with lock:
            active.pop()
        return Resp(429 if first else 200)

    monkeypatch.setattr(extractor.requests, "get", get)
    found: list[bool] = []
    threads = [
        threading.Thread(target=lambda d=d: found.append(bool(extractor.fetch_crossref_metadata(f"10.1000/{d}"))))
        for d in "abcd"
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert found == [True] * 4 and len(calls) == 5
    assert max(peak) == 1


def test_log_rotates(tmp_path, monkeypatch, logfile):
    monkeypatch.setattr(applog, "_MAX_BYTES", 2000)
    path = applog.setup_logging(tmp_path / "klein")
    for _ in range(200):
        applog.log.warning("x" * 80)
    files = sorted(p.name for p in path.parent.iterdir())
    assert files == ["renamepaper.log", "renamepaper.log.1", "renamepaper.log.2", "renamepaper.log.3"]
    assert path.stat().st_size <= 2000


def test_ai_failure_is_shown_and_cleared_by_accepting(app, tmp_path):
    item = PaperItem(original_path=tmp_path / "a.pdf")
    item.metadata = PaperMetadata(year="2020", first_author="A", journal="N", volume="1", pages="1", title="T", ai_failed=True)
    item.metadata.rebuild_warnings()
    dlg = EditPaperDialog(item, AppSettings(language="de"))
    assert "KI ausgefallen" in dlg.warning_banner.text()
    dlg._on_accept()
    assert dlg.get_result()[0].warnings == []


# --- Rechtefehler ---


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="braucht POSIX-Rechte ohne root")
def test_read_only_folder_is_an_error_and_not_queued(win, tmp_path):
    folder = tmp_path / "Archiv"
    folder.mkdir()
    item = _add(win, folder / "a.pdf")
    folder.chmod(0o555)
    try:
        win._execute_rename_batch([item])
    finally:
        folder.chmod(0o755)
    assert item.status == RenameStatus.ERROR
    assert "Keine Schreibrechte im Ordner „Archiv“" in item.status_message
    assert win.config_store.load_pending_renames() == []
    assert not win.lock_timer.isActive()


@pytest.mark.parametrize(
    ("winerror", "procs", "outcome"),
    [(32, [], "locked"), (33, [], "locked"), (5, ["Acrobat"], "locked"), (5, [], "error")],
)
def test_windows_error_codes(tmp_path, monkeypatch, winerror, procs, outcome):
    src = tmp_path / "a.pdf"
    src.write_bytes(b"%PDF-1.4")
    exc = PermissionError(errno.EACCES, "denied")
    monkeypatch.setattr(exc, "winerror", winerror, raising=False)

    def rename(*_a):
        raise exc

    calls = []

    def locking(_path):
        calls.append(1)
        # Unter Linux/macOS prüft try_rename_pdf schon vorher; dort darf noch nichts gemeldet werden
        return procs if sys.platform == "win32" or len(calls) > 1 else []

    monkeypatch.setattr(file_lock, "_atomic_rename_no_overwrite", rename)
    monkeypatch.setattr(file_lock, "get_locking_processes", locking)
    assert file_lock.try_rename_pdf(src, tmp_path / "b.pdf").outcome == outcome


# --- Langsame Aktionen ---


def test_linking_a_slow_main_paper_does_not_block(app, win, tmp_path, monkeypatch):
    item = _add(win, tmp_path / "x_SI.pdf")

    def slow(path, settings, **_k):
        time.sleep(SLOW)
        return PaperMetadata(year="2020", first_author="Muster", title="Haupttitel")

    monkeypatch.setattr(mw, "extract_paper_metadata", slow)
    start = time.monotonic()
    win._link_si_to_external_file(item, tmp_path / "main.pdf")
    assert time.monotonic() - start < MAX_BLOCK
    assert item.status == RenameStatus.ANALYZING
    assert _pump_until(app, lambda: item.status != RenameStatus.ANALYZING) < MAX_BLOCK
    assert item.metadata.is_supplemental and item.metadata.first_author == "Muster"
    assert "Haupttitel" in item.target_filename
    assert win._background_settings == []


def test_linking_a_broken_main_paper_reports_it(app, win, tmp_path, monkeypatch):
    item = _add(win, tmp_path / "x_SI.pdf")
    broken = tmp_path / "kaputt.pdf"
    broken.write_bytes(b"kein PDF")
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **_k: shown.append(a[2]))
    win._link_si_to_external_file(item, broken)
    _pump_until(app, lambda: bool(shown))
    assert "kaputt.pdf" in shown[0]
    assert item.status != RenameStatus.ANALYZING and item.metadata.title == "T"


def test_switching_online_off_reaches_running_link(app, win, tmp_path, monkeypatch):
    win.settings.online_doi_lookup = True
    item = _add(win, tmp_path / "x_SI.pdf")
    seen: list[bool] = []
    release = threading.Event()

    def slow(path, settings, **_k):
        release.wait(5)
        seen.append(settings.online_doi_lookup)
        return PaperMetadata(title="X")

    monkeypatch.setattr(mw, "extract_paper_metadata", slow)
    win._link_si_to_external_file(item, tmp_path / "main.pdf")
    win.settings.online_doi_lookup = False
    win._push_settings_to_running_jobs()
    release.set()
    _pump_until(app, lambda: item.status != RenameStatus.ANALYZING)
    assert seen == [False]


def test_slow_folder_scan_does_not_block(app, win, tmp_path, monkeypatch):
    folder = tmp_path / "gross"
    folder.mkdir()
    (folder / "a.pdf").write_bytes(b"%PDF-1.4")
    real = mw._scan_dropped_paths
    monkeypatch.setattr(mw, "_scan_dropped_paths", lambda *a: (time.sleep(SLOW), real(*a))[1])
    added: list[list[Path]] = []
    monkeypatch.setattr(win, "add_pdf_files", added.append)
    start = time.monotonic()
    assert mw._may_contain_pdf([str(folder)])
    win.handle_dropped_paths([str(folder)])
    assert time.monotonic() - start < MAX_BLOCK
    assert win.drop_zone.sub_lbl.text() == "Ordner wird durchsucht…"
    assert _pump_until(app, lambda: bool(added)) < MAX_BLOCK
    assert added == [[folder / "a.pdf"]]
    assert "Ordner — oder klicken" in win.drop_zone.sub_lbl.text()


def test_folder_without_pdfs_says_so(app, win, tmp_path):
    folder = tmp_path / "leer"
    folder.mkdir()
    win.handle_dropped_paths([str(folder)])
    _pump_until(app, lambda: win._scans_running == 0)
    assert win.drop_zone.sub_lbl.text() == "Keine PDF-Dateien im Ordner gefunden"


def _dialog(tmp_path) -> EditPaperDialog:
    item = PaperItem(original_path=tmp_path / "a.pdf")
    item.metadata = PaperMetadata(title="Alt", full_title="Ein sehr langer Titel")
    return EditPaperDialog(item, AppSettings(language="de"))


def test_slow_title_shortening_does_not_block(app, tmp_path, monkeypatch):
    monkeypatch.setattr(edit_dialog, "summarize_title_detailed", lambda *_a, **_k: (time.sleep(SLOW), ("Kurz", True, "X"))[1])
    dlg = _dialog(tmp_path)
    label = dlg.shorten_title_btn.text()
    start = time.monotonic()
    dlg._on_shorten_title()
    assert time.monotonic() - start < MAX_BLOCK
    assert not dlg.shorten_title_btn.isEnabled()
    assert _pump_until(app, dlg.shorten_title_btn.isEnabled) < MAX_BLOCK
    assert dlg.title_edit.text() == "Kurz" and dlg.shorten_title_btn.text() == label


def test_late_title_does_not_change_accepted_or_edited_values(app, tmp_path, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(edit_dialog, "summarize_title_detailed", lambda *_a, **_k: (release.wait(5), ("Kurz", True, "X"))[1])
    closed, edited = _dialog(tmp_path), _dialog(tmp_path)
    for dlg in (closed, edited):
        dlg._on_shorten_title()
    closed._on_accept()
    edited.title_edit.setText("Von Hand")
    release.set()
    _pump_until(app, edited.shorten_title_btn.isEnabled)
    assert edited.title_edit.text() == "Von Hand"
    assert closed.get_result()[0].title == "Alt"


def test_retry_button_and_timer_rename_freed_files_without_blocking(app, win, tmp_path, monkeypatch):
    item = _add(win, tmp_path / "a.pdf", status=RenameStatus.LOCKED_PENDING)
    blocking = ["Okular"]

    def slow_probe(paths):
        time.sleep(SLOW / 2)
        return {p: list(blocking) for p in paths}

    monkeypatch.setattr(mw, "get_locking_processes_many", slow_probe)
    start = time.monotonic()
    win.retry_now_btn.click()
    assert time.monotonic() - start < MAX_BLOCK
    _pump_until(app, lambda: not win._lock_probe_running)
    assert item.status == RenameStatus.LOCKED_PENDING and "Okular" in item.status_message
    blocking.clear()
    win.retry_now_btn.click()
    _pump_until(app, lambda: item.status == RenameStatus.RENAMED)
    assert (tmp_path / "neu.pdf").exists()


def test_closing_waits_for_background_work(app, win, tmp_path, monkeypatch):
    item = _add(win, tmp_path / "x_SI.pdf")
    finished = threading.Event()

    def slow(path, settings, **_k):
        time.sleep(0.4)
        finished.set()
        return PaperMetadata(title="X")

    monkeypatch.setattr(mw, "extract_paper_metadata", slow)
    win._link_si_to_external_file(item, tmp_path / "main.pdf")
    time.sleep(0.05)
    win.close()
    assert finished.is_set()
