"""Rückfragen im Hauptfenster (Abbrechen darf nichts ändern), Kontextmenü und Ausfälle in der Warteschlange."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint
from PySide6.QtWidgets import QCheckBox, QMenu, QMessageBox

from renamepaper.config import ConfigStore
from renamepaper.extractor import FastExtractionResult
from renamepaper.gui import main_window as mw
from renamepaper.gui.main_window import MainWindow
from renamepaper.gui.scheduler import AnalysisScheduler, _AiJob
from renamepaper.models import AppSettings, DocumentType, PaperMetadata, RenameStatus


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setattr(AnalysisScheduler, "enqueue_many", lambda *_a, **_k: None)
    win = MainWindow(config_store=ConfigStore(config_dir=tmp_path / "cfg"))
    yield win
    win.items.clear()  # sonst fragt das Fenster wegen wartender Dateien nach
    win.close()


def _load(win: MainWindow, folder: Path, count: int, *, complete: bool = True, target: str = "Ziel.pdf") -> list:
    paths = [folder / f"alt{i}.pdf" for i in range(count)]
    for i, path in enumerate(paths):
        path.write_bytes(b"%PDF-1.4 " + str(i).encode())
    win.add_pdf_files(paths)
    for item in win.items:
        item.metadata = PaperMetadata(
            year="2020", first_author="Autor", journal="Langmuir", volume="1", pages="1", title="Titel" if complete else ""
        )
        item.target_filename = target
        win._recompute_item_status(item)
    win._update_summary_and_buttons()
    return list(win.items)


def _answer(monkeypatch, *roles: QMessageBox.ButtonRole, tick: bool = False) -> list[str]:
    """Beantwortet die echten Meldungsfenster der Reihe nach über den Knopf mit der angegebenen Rolle."""
    shown: list[str] = []
    pending = list(roles)

    def fake_exec(box: QMessageBox) -> int:
        shown.append(box.text())
        role = pending.pop(0)
        button = next(b for b in box.buttons() if box.buttonRole(b) == role)
        if tick and box.checkBox() is not None:
            box.checkBox().setChecked(True)
        button.click()
        return box.standardButton(button).value

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    return shown


Role = QMessageBox.ButtonRole


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.glob("*.pdf"))


def test_cancelling_the_warning_renames_nothing(window, tmp_path, monkeypatch):
    items = _load(window, tmp_path, 2, complete=False)
    assert {it.status for it in items} == {RenameStatus.WARNING}
    shown = _answer(monkeypatch, Role.RejectRole)
    window._rename_all_selected()
    assert len(shown) == 1 and _names(tmp_path) == ["alt0.pdf", "alt1.pdf"]
    assert not any(it.metadata.warnings_ignored for it in items)


@pytest.mark.parametrize(
    ("roles", "tick", "expected"),
    [
        ((Role.YesRole, Role.NoRole), False, ["Ziel (2).pdf", "Ziel.pdf", "alt2.pdf"]),
        ((Role.YesRole,), True, ["Ziel (2).pdf", "Ziel (3).pdf", "Ziel.pdf"]),
        ((Role.NoRole,), True, ["Ziel.pdf", "alt1.pdf", "alt2.pdf"]),
    ],
)
def test_name_collision_dialog(window, tmp_path, monkeypatch, roles, tick, expected):
    items = _load(window, tmp_path, 3)
    shown = _answer(monkeypatch, *roles, tick=tick)
    window._rename_all_selected()
    assert _names(tmp_path) == expected
    assert len(shown) == len(roles)
    # Kein Inhalt verloren oder überschrieben
    assert sorted(p.read_bytes()[-1:] for p in tmp_path.glob("*.pdf")) == [b"0", b"1", b"2"]
    assert items[0].status == RenameStatus.RENAMED
    window._undo_last_batch()
    assert _names(tmp_path) == ["alt0.pdf", "alt1.pdf", "alt2.pdf"]


def test_collision_checkbox_lives_as_long_as_its_dialog(window, monkeypatch):
    """Blieb das Fenster ohne sein Häkchen übrig, stürzte Qt beim nächsten Stilwechsel ab (Windows, macOS)."""
    boxes: list[QMessageBox] = []

    def fake_exec(box: QMessageBox) -> int:
        boxes.append(box)
        return QMessageBox.StandardButton.Yes.value

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    window._ask_collision_resolution("a.pdf", "a (2).pdf", show_apply_all=True)
    assert boxes[0].findChildren(QCheckBox)
    window.settings.theme = "dark"
    window._apply_global_style()
    boxes.clear()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not window.findChildren(QMessageBox)
    window._apply_global_style()


def test_cancelling_delete_keeps_the_files(window, tmp_path, monkeypatch):
    _load(window, tmp_path, 2)
    monkeypatch.setattr(mw, "_delete_pdf_from_disk", lambda *_a, **_k: pytest.fail("darf nicht löschen"))
    shown = _answer(monkeypatch, Role.RejectRole, Role.RejectRole)
    window._delete_rows_from_disk([0])
    window._delete_rows_from_disk([0, 1])
    assert len(shown) == 2 and len(window.items) == 2 and len(_names(tmp_path)) == 2


@pytest.mark.parametrize("lang", ["de", "en"])
def test_context_menu_for_every_state(window, tmp_path, monkeypatch, lang):
    window.settings.language = lang
    items = _load(window, tmp_path, len(RenameStatus), complete=False)
    menus: list[list[str]] = []

    class Menu(QMenu):
        def exec(self, *_a) -> None:
            menus.append([action.text() for action in self.actions() if action.text()])

    monkeypatch.setattr(mw, "QMenu", Menu)
    for i, (item, status) in enumerate(zip(items, RenameStatus)):
        item.status = status
        item.metadata.is_supplemental = i % 2 == 0
        item.metadata.doc_type = list(DocumentType)[i % len(DocumentType)]
        window._populate_row(i, item)
        window.table.clearSelection()
        window._show_context_menu(window.table.visualRect(window.table.model().index(i, 1)).center())
        assert window._t("ctx_open_pdf") in menus[-1] and window._t("ctx_delete_disk") in menus[-1]
    count = len(menus)
    window.table.selectAll()
    window._show_context_menu(window.table.visualRect(window.table.model().index(0, 1)).center())
    assert len(menus) == count + 1 and len(menus[-1]) >= 4
    window._show_context_menu(QPoint(5, 100_000))  # unterhalb der letzten Zeile
    assert len(menus) == count + 1


def test_changing_the_type_of_several_files(window, tmp_path):
    items = _load(window, tmp_path, 3)
    window._set_doc_type_rows([0, 2], DocumentType.BOOK)
    assert [it.metadata.doc_type for it in items] == [DocumentType.BOOK, DocumentType.PAPER, DocumentType.BOOK]


def test_failed_ai_step_keeps_the_first_result(tmp_path):
    sched = AnalysisScheduler(ConfigStore(config_dir=tmp_path / "cfg"))
    meta = PaperMetadata(title="Titel aus Stufe 1")
    job = _AiJob("a", tmp_path / "a.pdf", FastExtractionResult(metadata=meta), "Name.pdf", AppSettings(), {})
    finished: list[tuple] = []
    failed: list[tuple] = []
    sched.item_finished.connect(lambda *args: finished.append(args))
    sched.item_failed.connect(lambda *args: failed.append(args))
    sched._ai_active["a"] = job
    sched._on_ai_failed(sched._generation, "a", "KI kaputt")
    assert [(f[0], f[1].title, f[2]) for f in finished] == [("a", "Titel aus Stufe 1", "Name.pdf")] and not failed
    sched._ai_active["b"] = job
    sched._on_ai_failed(sched._generation - 1, "b", "veraltet")  # nach „Abbrechen“
    assert len(finished) == 1
    sched._ai_active.clear()
    sched.shutdown()


def test_removing_a_waiting_file_leaves_the_others(tmp_path):
    sched = AnalysisScheduler(ConfigStore(config_dir=tmp_path / "cfg"))
    sched.pause()
    sched.enqueue_many([(x, tmp_path / f"{x}.pdf") for x in "abc"], AppSettings(online_doi_lookup=False), {})
    sched.remove_item("b")
    assert sched.pending_item_ids() == {"a", "c"} and sched._batch_total == 2
    sched.remove_item("a")
    sched.remove_item("c")
    assert not sched.is_busy
    sched.shutdown()
