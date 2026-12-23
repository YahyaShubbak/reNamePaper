"""Umbenennen, Löschen und Speichern, wenn Laufwerk oder Datei nicht mitspielen."""

from __future__ import annotations

import errno
import os
from pathlib import Path
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
import pytest
import requests
from PySide6.QtWidgets import QApplication, QMessageBox

from renamepaper import file_lock
from renamepaper.config import ConfigStore
from renamepaper.errors import PdfReadError, user_message
from renamepaper.extractor import extract_fast_stage
from renamepaper.file_lock import try_rename_pdf
from renamepaper.gui import main_window as mw
from renamepaper.gui.main_window import MainWindow
from renamepaper.gui.workers import FastAnalyzeWorker
from renamepaper.models import AppSettings, PaperItem, PaperMetadata, RenameStatus

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX-Umbenennen")


# --- Umbenennen ---


@pytest.fixture(params=["exklusiv", "hardlink", "ohne_hardlink"])
def rename_method(request, monkeypatch):
    """Alle drei Wege: Systemfunktion, Hardlink und Laufwerke, die beides nicht können."""
    if request.param != "exklusiv":
        monkeypatch.setattr(file_lock, "_rename_exclusive", lambda *_a: False)
    if request.param == "ohne_hardlink":

        def no_link(*_a, **_k):
            raise OSError(errno.EPERM, "keine Hardlinks")

        monkeypatch.setattr(os, "link", no_link)
    return request.param


@posix_only
def test_symlink_stays_a_symlink(tmp_path, rename_method):
    original = tmp_path / "original.pdf"
    original.write_bytes(b"%PDF-1.4 original")
    link = tmp_path / "link.pdf"
    link.symlink_to(original.name)
    assert try_rename_pdf(link, tmp_path / "neu.pdf").outcome == "renamed"
    renamed = tmp_path / "neu.pdf"
    assert renamed.is_symlink() and os.readlink(renamed) == "original.pdf"
    assert not link.is_symlink()
    assert original.stat().st_nlink == 1


@posix_only
def test_target_appearing_at_the_last_moment_is_not_overwritten(tmp_path, rename_method):
    source, target = tmp_path / "a.pdf", tmp_path / "b.pdf"
    source.write_bytes(b"Quelle")
    target.write_bytes(b"fremde Datei")
    with pytest.raises(FileExistsError):
        file_lock._atomic_rename_no_overwrite(source, target)
    assert (source.read_bytes(), target.read_bytes()) == (b"Quelle", b"fremde Datei")


@posix_only
def test_rename_works_with_every_method(tmp_path, rename_method):
    source, target = tmp_path / "a.pdf", tmp_path / "Größe 模.pdf"
    source.write_bytes(b"Inhalt")
    assert try_rename_pdf(source, target).outcome == "renamed"
    assert target.read_bytes() == b"Inhalt" and not source.exists()


# --- Löschen und Speichern im Hauptfenster ---


@pytest.fixture
def win(tmp_path):
    app = QApplication.instance() or QApplication([])
    store = ConfigStore(config_dir=tmp_path / "cfg")
    settings = store.load_settings()
    settings.language = "de"
    settings.local_llm_enabled = False
    settings.online_doi_lookup = False
    store.save_settings(settings)
    window = MainWindow(config_store=store)
    yield window
    app.processEvents()
    window.close()


def _add(win: MainWindow, path: Path, status: RenameStatus = RenameStatus.READY) -> PaperItem:
    path.write_bytes(b"%PDF-1.4")
    item = PaperItem(original_path=path)
    item.metadata = PaperMetadata(title="T")
    item.target_filename = "neu.pdf"
    item.status = status
    win.items.append(item)
    win.table.insertRow(win.table.rowCount())
    win._populate_row(win.table.rowCount() - 1, item)
    return item


@pytest.mark.parametrize("confirmed", [True, False])
def test_failed_trash_never_deletes_without_asking_again(win, tmp_path, monkeypatch, confirmed):
    for name in ("a.pdf", "b.pdf"):
        _add(win, tmp_path / name)
    monkeypatch.setattr(mw.QFile, "moveToTrash", lambda *_a: False)
    monkeypatch.setattr(win, "_confirm_delete_from_disk", lambda _t: True)
    asked: list[list[str]] = []

    def confirm(items):
        asked.append([it.current_path.name for it in items])
        assert all(it.current_path.exists() for it in items)
        return confirmed

    monkeypatch.setattr(win, "_confirm_permanent_delete", confirm)
    win._delete_rows_from_disk([0, 1])
    assert asked == [["a.pdf", "b.pdf"]]
    assert (tmp_path / "a.pdf").exists() is not confirmed
    assert win.table.rowCount() == len(win.items) == (0 if confirmed else 2)


def test_trash_success_does_not_ask_again(win, tmp_path, monkeypatch):
    _add(win, tmp_path / "a.pdf")
    monkeypatch.setattr(mw.QFile, "moveToTrash", lambda p: Path(p).unlink() is None)
    monkeypatch.setattr(win, "_confirm_delete_from_disk", lambda _t: True)
    monkeypatch.setattr(win, "_confirm_permanent_delete", lambda _t: pytest.fail("unnötige Rückfrage"))
    win._delete_rows_from_disk([0])
    assert win.items == []


def test_full_disk_does_not_block_the_queue(win, tmp_path, monkeypatch):
    app = QApplication.instance()

    def full(*_a, **_k):
        raise OSError(errno.ENOSPC, "No space left on device")

    for name in ("save_settings", "save_custom_journals", "save_pending_renames", "save_doi_cache_entry"):
        monkeypatch.setattr(win.config_store, name, full)
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **_k: shown.append(a[2]))
    items = [_add(win, tmp_path / f"{i}.pdf", RenameStatus.ANALYZING) for i in range(3)]
    for i, item in enumerate(items):
        meta = PaperMetadata(
            year="2020", first_author="A", journal=f"J{i}", journal_full=f"Journal {i}", volume="1", pages="1", title="T"
        )
        win._on_analysis_finished(item.id, meta, "x.pdf")
    win._on_online_toggled(True)
    win._on_toggle_language()
    win._save_pending_renames()
    app.processEvents()
    assert all(it.status != RenameStatus.ANALYZING for it in items)
    assert len(shown) == 1 and "No space left" in shown[0]

    # Klappt das Speichern wieder, darf ein späterer Fehler erneut gemeldet werden
    monkeypatch.setattr(win.config_store, "save_settings", lambda *_a: None)
    win._on_toggle_language()
    monkeypatch.setattr(win.config_store, "save_settings", full)
    win._on_toggle_language()
    app.processEvents()
    assert len(shown) == 2


# --- Verständliche Fehlermeldungen ---


def _broken_pdf(kind: str, path: Path) -> None:
    if kind == "leer":
        path.write_bytes(b"")
    elif kind == "beschädigt":
        path.write_bytes(b"das ist keine PDF" * 50)
    elif kind == "passwort":
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50, 50), "geheim")
            doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")


@pytest.mark.parametrize(
    ("kind", "de", "en"),
    [
        ("leer", "leer", "empty"),
        ("beschädigt", "beschädigt", "damaged"),
        ("passwort", "passwortgeschützt", "password-protected"),
        ("fehlt", "nicht gefunden", "not found"),
    ],
)
def test_unreadable_pdf_is_explained_in_both_languages(tmp_path, kind, de, en):
    path = tmp_path / "x.pdf"
    _broken_pdf(kind, path)
    with pytest.raises(PdfReadError):
        extract_fast_stage(path, AppSettings(online_doi_lookup=False))
    for lang, expected in (("de", de), ("en", en)):
        store = ConfigStore(config_dir=tmp_path / "cfg")
        worker = FastAnalyzeWorker(0, "id", path, AppSettings(language=lang, online_doi_lookup=False), {}, store)
        messages: list[str] = []
        worker.signals.failed.connect(lambda _g, _i, msg: messages.append(msg))
        worker.run()
        assert expected in messages[0]
        assert messages[0].startswith("Analysis failed" if lang == "en" else "Analyse fehlgeschlagen")


def test_technical_errors_are_not_shown_raw():
    secret = "interner Rohtext"
    for exc in (ValueError(secret), requests.ConnectionError(secret), OSError(errno.ENOSPC, "voll")):
        assert secret not in user_message(exc, "en") + user_message(exc, "de")
    assert "connection" in user_message(requests.Timeout("x"), "en")
