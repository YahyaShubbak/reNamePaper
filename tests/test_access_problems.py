"""Unzugängliche Dateien, nicht beschreibbarer Einstellungsordner und Anzeige nach Fehlern."""

from __future__ import annotations

import copy
import errno
import os
from pathlib import Path
import pickle
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox
import pymupdf
import pytest

from renamepaper import file_lock, local_llm, pdf_reader
from renamepaper.config import ConfigStore
from renamepaper.errors import LocalizedText
from renamepaper.gui import edit_dialog as ed
from renamepaper.gui import main_window as mw
from renamepaper.models import AppSettings, PaperItem, PaperMetadata, RenameStatus

posix_only = pytest.mark.skipif(
    sys.platform == "win32" or getattr(os, "geteuid", lambda: 0)() == 0, reason="Rechte per chmod"
)


def _pdf(path: Path, text: str = "Hallo Welt") -> Path:
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 50), text)
        path.write_bytes(doc.tobytes())
    return path


@pytest.fixture
def boxes(monkeypatch):
    shown: list[str] = []
    for kind in ("warning", "information", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda *a, **_k: shown.append(a[2]))
    return shown


@pytest.fixture
def make_window(tmp_path, boxes, monkeypatch):
    app = QApplication.instance() or QApplication([])
    windows: list[mw.MainWindow] = []
    # Ohne echte Prüfung auf geöffnete Dateien: Sie hängt vom Testrechner ab
    monkeypatch.setattr(file_lock, "get_locking_processes", lambda _p: [])

    def make(**settings) -> mw.MainWindow:
        store = ConfigStore(config_dir=tmp_path / "cfg")
        defaults = {"online_doi_lookup": False, "local_llm_enabled": False, "confirm_on_warnings": False}
        store.save_settings(AppSettings(**{**defaults, **settings}))
        win = mw.MainWindow(config_store=store)
        windows.append(win)
        return win

    yield make
    for win in windows:
        for item in win.items:
            item.status = RenameStatus.READY  # keine Rückfrage zu vorgemerkten Dateien
        win.close()
    app.processEvents()


def _add(win: mw.MainWindow, path: Path, target: str = "", **fields) -> PaperItem:
    item = PaperItem(original_path=path)
    item.target_filename = target or path.name
    item.metadata = PaperMetadata(title="Titel", year="2020", first_author="Muster", journal="J. Test")
    item.status = RenameStatus.READY
    for key, value in fields.items():
        setattr(item, key, value)
    win.items.append(item)
    win.table.insertRow(win.table.rowCount())
    win._populate_row(len(win.items) - 1, item)
    return item


def _wait(win: mw.MainWindow, seconds: float = 20) -> None:
    app = QApplication.instance()
    end = time.monotonic() + seconds
    while win.scheduler.is_busy:
        assert time.monotonic() < end
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


# --- Unzugängliche Ordner ---


def _forbid(monkeypatch, folder: Path, error: OSError) -> None:
    """Jeder Zugriff unterhalb von `folder` scheitert wie bei einem getrennten Netzlaufwerk."""
    for name in ("stat", "lstat"):
        real = getattr(os, name)

        def guarded(path, *args, _real=real, **kwargs):
            if not isinstance(path, int) and Path(os.fsdecode(path)).parent == folder:
                raise error
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(os, name, guarded)


@pytest.mark.parametrize("code", [errno.EACCES, errno.EHOSTDOWN])
def test_unreachable_folder_does_not_stop_the_batch(make_window, tmp_path, monkeypatch, code):
    away = tmp_path / "weg"
    away.mkdir()
    first, lost, last = _pdf(tmp_path / "a.pdf"), _pdf(away / "b.pdf"), _pdf(tmp_path / "c.pdf")
    win = make_window(language="de")
    items = [_add(win, first, "A.pdf-1.pdf"), _add(win, lost, "B.pdf-1.pdf"), _add(win, last, "C.pdf-1.pdf")]
    with monkeypatch.context() as patch:
        _forbid(patch, away, OSError(code, "nicht erreichbar"))
        win._execute_rename_batch(items)
    assert [i.status for i in items] == [RenameStatus.RENAMED, RenameStatus.ERROR, RenameStatus.RENAMED]
    assert "Dateizugriff fehlgeschlagen" in items[1].status_message
    assert win.undo_btn.isEnabled()
    win._undo_last_batch()
    assert first.exists() and last.exists() and lost.exists()


def test_undo_can_be_repeated_after_an_unreachable_folder(make_window, tmp_path, monkeypatch, boxes):
    folder = tmp_path / "weg"
    folder.mkdir()
    pdf = _pdf(folder / "a.pdf")
    win = make_window()
    win._execute_rename_batch([_add(win, pdf, "neu.pdf")])
    with monkeypatch.context() as patch:
        _forbid(patch, folder, PermissionError(errno.EACCES, "nein"))
        win._undo_last_batch()
    assert len(boxes) == 1 and not pdf.exists()
    win._undo_last_batch()
    assert pdf.exists()


@pytest.mark.parametrize("code", [errno.EACCES, errno.EHOSTDOWN])
def test_app_starts_with_an_unreachable_queued_file(make_window, tmp_path, monkeypatch, code):
    folder = tmp_path / "weg"
    folder.mkdir()
    pdf = _pdf(folder / "a.pdf")
    entry = {"source": str(pdf), "target": str(folder / "neu.pdf")}
    ConfigStore(config_dir=tmp_path / "cfg").save_pending_renames([entry])
    with monkeypatch.context() as patch:
        _forbid(patch, folder, OSError(code, "nicht erreichbar"))
        win = make_window()
        assert [(i.current_path, i.status) for i in win.items] == [(pdf, RenameStatus.LOCKED_PENDING)]
        win._process_pending_locks()
        assert win.config_store.load_pending_renames() == [entry]
    # Sobald der Ordner wieder erreichbar ist, wird umbenannt
    win._process_pending_locks()
    assert win.items[0].status == RenameStatus.RENAMED and (folder / "neu.pdf").exists()


@posix_only
def test_rename_in_a_folder_without_access_right(make_window, tmp_path):
    folder = tmp_path / "zu"
    folder.mkdir()
    pdf, other = _pdf(folder / "a.pdf"), _pdf(tmp_path / "b.pdf")
    win = make_window()
    items = [_add(win, other, "neu.pdf"), _add(win, pdf, "neu.pdf")]
    folder.chmod(0)
    try:
        win._execute_rename_batch(items)
    finally:
        folder.chmod(0o755)
    assert [i.status for i in items] == [RenameStatus.RENAMED, RenameStatus.ERROR]
    assert pdf.exists() and len(win.undo_stack) == 1


# --- Löschen ---


@pytest.mark.skipif(sys.platform == "win32", reason="Symlinks brauchen dort Sonderrechte")
def test_broken_symlink_is_really_deleted(tmp_path, monkeypatch):
    link = tmp_path / "link.pdf"
    link.symlink_to(tmp_path / "fehlt.pdf")
    monkeypatch.setattr(mw.QFile, "moveToTrash", lambda _p: False)
    assert mw._delete_pdf_from_disk(link)[0] == "no_trash" and link.is_symlink()
    assert mw._delete_pdf_from_disk(link, permanent=True)[0] == "deleted" and not link.is_symlink()
    folder_link = tmp_path / "ordner.pdf"
    folder_link.symlink_to(tmp_path)
    assert mw._delete_pdf_from_disk(folder_link, permanent=True)[0] == "error" and tmp_path.is_dir()


def test_unreachable_file_is_not_reported_as_deleted(tmp_path, monkeypatch):
    folder = tmp_path / "weg"
    folder.mkdir()
    pdf = _pdf(folder / "a.pdf")
    _forbid(monkeypatch, folder, PermissionError(errno.EACCES, "nein"))
    assert mw._delete_pdf_from_disk(pdf)[0] == "error"


# --- Speichern ---


def test_remembering_a_journal_survives_a_full_disk(make_window, tmp_path, monkeypatch, boxes):
    win = make_window(language="de")
    item = _add(win, _pdf(tmp_path / "a.pdf"))

    class Dialog:
        DialogCode = ed.EditPaperDialog.DialogCode

        def __init__(self, *_a, **_k) -> None:
            pass

        def exec(self):
            return self.DialogCode.Accepted

        def get_result(self):
            return item.metadata, "Neuer Name.pdf", ("Journal of Tests", "J. Tests")

    def full(*_a):
        raise OSError(errno.ENOSPC, "Kein Platz")

    monkeypatch.setattr(mw, "EditPaperDialog", Dialog)
    monkeypatch.setattr(win.config_store, "save_custom_journals", full)
    win._edit_row(0)
    QApplication.instance().processEvents()
    assert win.table.item(0, mw.COL_TARGET).text() == "Neuer Name.pdf"
    assert len(boxes) == 1


def test_save_warning_appears_once_until_saving_works(make_window, monkeypatch, boxes):
    win = make_window()
    broken = [True]
    real = win.config_store.save_custom_journals

    def save(mapping):
        if broken[0]:
            raise OSError(errno.ENOSPC, "Kein Platz")
        real(mapping)

    monkeypatch.setattr(win.config_store, "save_custom_journals", save)
    win.custom_journals = {"Bekannt": "Bek."}

    def alternate(rounds: range) -> None:
        for i in rounds:
            win._save(lambda i=i: win._learn_journal(f"Neu {i}", f"N. {i}"))
            win._save(lambda: win._learn_journal("Bekannt", "Bek."))
        QApplication.instance().processEvents()

    alternate(range(5))
    assert len(boxes) == 1
    broken[0] = False
    alternate(range(5, 6))
    broken[0] = True
    alternate(range(6, 8))
    assert len(boxes) == 2


# --- Dateinamen, die kein gültiges UTF-8 sind ---


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="nur unter Linux möglich")
def test_file_name_that_is_not_utf8(make_window, tmp_path):
    pdf = Path(os.fsdecode(os.fsencode(tmp_path) + b"/M\xfcller.pdf"))
    _pdf(pdf, "Inhalt")
    assert pdf_reader.read_pdf(pdf, "front")["texts"][0].strip() == "Inhalt"
    win = make_window()
    win.add_pdf_files([pdf])
    _wait(win)
    item = win.items[0]
    assert item.status != RenameStatus.ERROR
    item.status, item.target_filename = RenameStatus.LOCKED_PENDING, "neu.pdf"
    win._save_pending_renames()
    assert ConfigStore(config_dir=tmp_path / "cfg").load_pending_renames()[0]["source"] == str(pdf)
    win._process_pending_locks()
    assert (tmp_path / "neu.pdf").exists() and not pdf.exists()


# --- Anzeige und Bedienung ---


def test_manual_correction_clears_the_online_hint(make_window, tmp_path):
    item = PaperItem(original_path=_pdf(tmp_path / "a.pdf"))
    item.metadata = PaperMetadata(title="T", year="2020", first_author="M", journal="J", online_failed=True)
    dialog = ed.EditPaperDialog(item, AppSettings())
    dialog._on_accept()
    assert not dialog.get_result()[0].online_failed
    dialog.deleteLater()


def test_cancel_keeps_earlier_results(make_window, tmp_path, monkeypatch):
    win = make_window(language="de")
    good, bad = _pdf(tmp_path / "gut.pdf"), tmp_path / "kaputt.pdf"
    bad.write_bytes(b"keine PDF")
    win.add_pdf_files([good, bad])
    _wait(win)
    before = [(i.current_path, i.status, i.status_message, i.target_filename) for i in win.items]
    assert [s for _p, s, _m, _t in before][1] == RenameStatus.ERROR
    monkeypatch.setattr(win.scheduler, "_pump", lambda **_k: None)  # Auftrag bleibt in der Warteschlange
    win._reanalyze_item_ids([i.id for i in win.items])
    win.add_pdf_files([_pdf(tmp_path / "neu.pdf")])
    win._on_cancel_analysis_clicked()
    assert [(i.current_path, i.status, i.status_message, i.target_filename) for i in win.items] == before


def test_manual_correction_replaces_the_failed_analysis(make_window, tmp_path, monkeypatch):
    win = make_window(language="de")
    bad = tmp_path / "kaputt.pdf"
    bad.write_bytes(b"keine PDF")
    win.add_pdf_files([bad])
    _wait(win)
    monkeypatch.setattr(win.scheduler, "_pump", lambda **_k: None)

    def reanalyse_and_cancel() -> PaperItem:
        win._reanalyze_item_ids([win.items[0].id])
        win._on_cancel_analysis_clicked()
        return win.items[0]

    win._on_toggle_language()
    assert "The file is damaged" in reanalyse_and_cancel().status_message
    meta = PaperMetadata(title="Titel", year="2020", first_author="Muster", journal="J", volume="1", pages="1-2")
    monkeypatch.setattr(ed.EditPaperDialog, "exec", lambda _s: ed.EditPaperDialog.DialogCode.Accepted)
    monkeypatch.setattr(ed.EditPaperDialog, "get_result", lambda _s: (meta, "Von Hand.pdf", None))
    win._edit_row(0)
    item = reanalyse_and_cancel()
    assert item.status != RenameStatus.ERROR and item.target_filename == "Von Hand.pdf" and item.selected


def test_localized_text_can_be_copied():
    text = LocalizedText("en", de="Hallo", en="Hello")
    for clone in (copy.copy(text), copy.deepcopy(text), pickle.loads(pickle.dumps(text))):
        assert clone == "Hello" and clone.in_lang("de") == "Hallo"


def test_file_is_selected_again_after_a_successful_retry(make_window, tmp_path):
    win = make_window()
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"")
    win.add_pdf_files([pdf])
    _wait(win)
    assert not win.items[0].selected
    _pdf(pdf)
    for expected in (True, False):  # beim zweiten Mal hat der Nutzer sie selbst abgewählt
        win.items[0].selected = expected and win.items[0].selected
        win._reanalyze_item_ids([win.items[0].id])
        _wait(win)
        assert win.items[0].selected is expected


def test_errors_follow_the_language(make_window, tmp_path):
    win = make_window(language="de")
    bad = tmp_path / "kaputt.pdf"
    bad.write_bytes(b"keine PDF")
    win.add_pdf_files([bad])
    win._on_toggle_language()  # während der Analyse
    _wait(win)
    assert "The file is damaged" in win.items[0].status_message
    gone = _add(win, tmp_path / "fehlt.pdf", "neu.pdf")
    win._execute_rename_batch([gone])
    win._on_toggle_language()
    assert "beschädigt" in win.items[0].status_message
    assert "nicht gefunden" in gone.status_message
    assert isinstance(gone.status_message, LocalizedText)


def test_cancelling_thousands_of_files_is_quick(make_window, tmp_path, monkeypatch):
    win = make_window()
    count = [0]
    real = win._update_summary_and_buttons
    monkeypatch.setattr(win, "_update_summary_and_buttons", lambda: (count.__setitem__(0, count[0] + 1), real()))
    items = [_add(win, tmp_path / f"{i}.pdf", status=RenameStatus.ANALYZING) for i in range(300)]
    settled = [(i.id, i.metadata, i.target_filename) for i in items]
    monkeypatch.setattr(win.scheduler, "cancel_all", lambda: ([], settled))
    win._on_cancel_analysis_clicked()
    assert count[0] == 1 and all(i.status != RenameStatus.ANALYZING for i in items)


def test_low_ram_text_mentions_the_ai_only_if_it_waits(make_window):
    win = make_window(language="de")
    resources = win.scheduler._last_resources
    win._on_scheduler_progress(0, 5, 0, "low_ram", resources, False)
    assert "Wenig RAM" in win.sched_status_lbl.text() and "KI wartet" not in win.sched_status_lbl.text()
    win._on_scheduler_progress(0, 5, 2, "low_ram", resources, False)
    assert "KI wartet" in win.sched_status_lbl.text()


def test_ram_shortage_compares_free_and_needed_memory(monkeypatch):
    installed = [True]
    monkeypatch.setattr(local_llm.LocalTitleLLM, "is_loaded", classmethod(lambda _cls: False))
    monkeypatch.setattr(local_llm, "get_llama_server_path", lambda: Path("llama-server"))
    monkeypatch.setattr(local_llm, "is_model_ready", lambda *_a: installed[0])
    needed = local_llm.required_free_ram_mb()
    monkeypatch.setattr(local_llm, "read_memory_mb", lambda: (needed - 1, 16000.0))
    assert local_llm.ram_shortage() == (needed - 1, needed)
    installed[0] = False  # Ohne Modell liegt es nicht am RAM
    assert local_llm.ram_shortage() is None
    installed[0] = True
    monkeypatch.setattr(local_llm, "read_memory_mb", lambda: (needed, 16000.0))
    assert local_llm.ram_shortage() is None


def test_shorten_button_and_linking_respect_low_ram(make_window, tmp_path, monkeypatch, boxes):
    app = QApplication.instance()
    seen: list[bool] = []

    def wait(condition) -> None:
        end = time.monotonic() + 10
        while not condition():
            assert time.monotonic() < end
            app.processEvents()
            time.sleep(0.01)

    monkeypatch.setattr(ed, "ram_shortage", lambda *_a: (1000.0, 2800.0))
    monkeypatch.setattr(
        ed, "summarize_title_detailed",
        lambda *_a, **k: seen.append(k["local_llm_enabled"]) or ("Kurz", True, "Regeln (Offline)"),
    )
    item = PaperItem(original_path=_pdf(tmp_path / "a.pdf"))
    item.metadata = PaperMetadata(title="Ein sehr langer Titel", full_title="Ein sehr langer Titel")
    dialog = ed.EditPaperDialog(item, AppSettings(local_llm_enabled=True, language="de"))
    dialog.shorten_title_btn.click()
    wait(lambda: boxes)
    assert seen == [False] and dialog.title_edit.text() == "Kurz" and "1.0 GB" in boxes[0]
    dialog.close()
    dialog.deleteLater()

    win = make_window(language="de")
    win.settings.local_llm_enabled = True
    monkeypatch.setattr(mw, "ram_shortage", lambda *_a: (1000.0, 2800.0))
    monkeypatch.setattr(
        mw, "extract_paper_metadata",
        lambda _p, settings, **_k: seen.append(settings.local_llm_enabled) or PaperMetadata(title="Haupt", year="2020"),
    )
    si = _add(win, _pdf(tmp_path / "si.pdf"))
    win._link_si_to_external_file(si, _pdf(tmp_path / "haupt.pdf"))
    wait(lambda: si.status != RenameStatus.ANALYZING)
    assert seen == [False, False] and "wenig RAM" in si.status_message
    assert win.settings.local_llm_enabled
