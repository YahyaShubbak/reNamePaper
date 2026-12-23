"""F-06 bis F-08: Einstellungen in laufenden Batches, Rückgängig und vorgemerkte Umbenennungen."""

from __future__ import annotations

import os
from pathlib import Path
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from renamepaper import extractor
from renamepaper.config import ConfigStore
from renamepaper.extractor import FastExtractionResult
from renamepaper.file_lock import RenameResult
from renamepaper.formatter import build_filename
from renamepaper.gui import main_window as mw
from renamepaper.gui import workers
from renamepaper.gui.main_window import MainWindow
from renamepaper.gui.settings_dialog import SettingsDialog
from renamepaper.models import PaperItem, PaperMetadata, RenameStatus


def _wait_until(cond, timeout: float = 8.0) -> bool:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            return False
        QApplication.processEvents()
        time.sleep(0.005)
    return True


@pytest.fixture
def win(tmp_path):
    app = QApplication.instance() or QApplication([])
    assert app is not None
    store = ConfigStore(config_dir=tmp_path / "cfg")
    settings = store.load_settings()
    settings.local_llm_enabled = False
    store.save_settings(settings)
    window = MainWindow(config_store=store)
    yield window
    window.close()


def _pdfs(folder: Path, n: int, text: str = "") -> list[Path]:
    paths = []
    for i in range(n):
        doc = pymupdf.open()
        doc.new_page().insert_text((50, 80), text.format(i=i) or "x")
        paths.append(folder / f"p{i}.pdf")
        doc.save(paths[-1])
        doc.close()
    return paths


def test_switching_online_off_stops_requests_of_running_batch(win, tmp_path, monkeypatch):
    requests_started: list[str] = []
    first_request = threading.Event()
    release = threading.Event()

    def fake_get(url, **_kw):
        requests_started.append(url)
        first_request.set()
        release.wait(5)
        raise extractor.requests.ConnectionError

    monkeypatch.setattr(extractor.requests, "get", fake_get)
    win.settings.online_doi_lookup = True
    win.add_pdf_files(_pdfs(tmp_path, 8, "Title page doi:10.1234/abc.{i}"))
    assert _wait_until(first_request.is_set)
    win._on_online_toggled(False)
    before = len(requests_started)
    release.set()
    assert _wait_until(lambda: not win.scheduler.is_busy, 20)
    assert len(requests_started) == before
    assert len(win.items) == 8


def _slow_paper(monkeypatch, gate: threading.Event, seen_lengths: list[int]) -> None:
    def fake_stage(pdf_path, settings, custom_journals=None, config_store=None):
        seen_lengths.append(settings.max_title_length)
        gate.wait(5)
        meta = PaperMetadata(
            year="2020", first_author="A", journal="Nature", journal_full="Nature", volume="1", pages="2",
            title=f"T{settings.max_title_length}", full_title="T", source="x",
        )
        return FastExtractionResult(metadata=meta)

    monkeypatch.setattr(workers, "extract_fast_stage", fake_stage)


def test_format_change_during_analysis_applies_to_all_items(win, tmp_path, monkeypatch):
    gate = threading.Event()
    _slow_paper(monkeypatch, gate, [])
    win.add_pdf_files(_pdfs(tmp_path, 6))
    win.settings.field_separator = "_"
    win.scheduler.update_settings(win.settings, win.custom_journals)
    gate.set()
    assert _wait_until(lambda: not win.scheduler.is_busy)
    for item in win.items:
        assert item.target_filename == build_filename(item.metadata, win.settings, parent_dir=tmp_path)
        assert item.target_filename.startswith("2020_A_Nature")


def test_title_length_change_restarts_running_analyses(win, tmp_path, monkeypatch):
    gate = threading.Event()
    seen: list[int] = []
    _slow_paper(monkeypatch, gate, seen)
    win.add_pdf_files(_pdfs(tmp_path, 6))
    assert _wait_until(lambda: len(seen) >= 1)

    def accept(dlg):
        dlg.max_title_spin.setValue(42)
        dlg._on_save()
        return SettingsDialog.DialogCode.Accepted

    monkeypatch.setattr(SettingsDialog, "exec", accept)
    win._open_settings()
    gate.set()
    assert _wait_until(lambda: not win.scheduler.is_busy)
    assert [it.metadata.title for it in win.items] == ["T42"] * 6
    assert all(it.status == RenameStatus.READY for it in win.items)


def test_failed_undo_can_be_repeated(win, tmp_path, monkeypatch):
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    items = []
    for i, path in enumerate(_pdfs(tmp_path, 3)):
        item = PaperItem(original_path=path)
        item.target_filename = f"neu{i}.pdf"
        item.status = RenameStatus.READY
        items.append(item)
    win.items.extend(items)
    for item in items:
        win.table.insertRow(win.table.rowCount())
        win._populate_row(win.table.rowCount() - 1, item)
    win._execute_rename_batch(items)

    real = mw.try_rename_pdf
    monkeypatch.setattr(
        mw,
        "try_rename_pdf",
        lambda s, t, **k: RenameResult("locked", s, t, "offen") if s.name == "neu1.pdf" else real(s, t, **k),
    )
    win._undo_last_batch()
    assert win.undo_stack == [[(tmp_path / "neu1.pdf", tmp_path / "p1.pdf")]]
    assert win.undo_btn.isEnabled()

    monkeypatch.setattr(mw, "try_rename_pdf", real)
    win._undo_last_batch()
    assert sorted(p.name for p in tmp_path.glob("*.pdf")) == ["p0.pdf", "p1.pdf", "p2.pdf"]
    assert win.undo_stack == []


def test_unreachable_pending_rename_survives_and_runs_later(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    assert app is not None
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    store = ConfigStore(config_dir=tmp_path / "cfg")
    here = _pdfs(tmp_path, 1)[0]
    usb = tmp_path / "usb"
    away = {"source": str(usb / "fern.pdf"), "target": str(usb / "neu.pdf")}
    store.save_pending_renames([{"source": str(here), "target": str(tmp_path / "hier.pdf")}, away])

    win = MainWindow(config_store=store)
    assert (tmp_path / "hier.pdf").exists()
    assert store.load_pending_renames() == [away]
    assert "nicht erreichbar" in win.items[1].status_message
    assert win.lock_timer.isActive()
    win.close()
    assert store.load_pending_renames() == [away]

    win = MainWindow(config_store=store)
    usb.mkdir()
    here_again = _pdfs(usb, 1)[0]
    here_again.rename(usb / "fern.pdf")
    win._process_pending_locks()
    assert (usb / "neu.pdf").exists()
    assert store.load_pending_renames() == []
    win.close()
