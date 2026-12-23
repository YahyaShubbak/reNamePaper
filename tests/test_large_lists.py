"""Der Aufwand je Ergebnis darf bei großen Listen nicht mit der Listenlänge wachsen."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from renamepaper.config import ConfigStore
from renamepaper.gui import main_window as mw
from renamepaper.gui.scheduler import AnalysisScheduler
from renamepaper.models import PaperMetadata, RenameStatus
from renamepaper.resources import SystemResources

COUNT = 400


def test_many_results_do_not_rescan_the_whole_list(tmp_path: Path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(AnalysisScheduler, "enqueue_many", lambda *_a, **_k: None)
    window = mw.MainWindow(config_store=ConfigStore(config_dir=tmp_path / "cfg"))
    pdfs = [tmp_path / f"p{i}.pdf" for i in range(COUNT)]
    for pdf in pdfs:
        pdf.touch()
    window.add_pdf_files(pdfs)

    monkeypatch.setattr(AnalysisScheduler, "is_busy", property(lambda _self: True))
    updates: list[int] = []
    real_update = window._update_summary_and_buttons
    window._summary_timer.timeout.disconnect()
    window._summary_timer.timeout.connect(lambda: (updates.append(1), real_update()))
    monkeypatch.setattr(window, "_update_summary_and_buttons", lambda: (updates.append(1), real_update()))
    mw._path_key.cache_clear()
    resources = SystemResources(10.0, 8000.0, 16000.0, 8)
    for i, item in enumerate(list(window.items)):
        meta = PaperMetadata(
            year="2020", first_author=f"A{i}", journal="Langmuir", journal_full="Langmuir", volume="1", pages="1",
            title=f"Title {i}",
        )
        if i % 4 == 3:
            meta.is_supplemental, meta.paired_main_path = True, str(pdfs[i - 1])
        window._on_analysis_finished(item.id, meta, "x.pdf")
        window._on_scheduler_progress(i, COUNT, 0, "fast", resources, False)
        app.processEvents()

    assert len(updates) < COUNT / 4
    assert mw._path_key.cache_info().misses <= COUNT  # jeder Pfad wird höchstens einmal aufgelöst
    assert all(it.status == RenameStatus.READY for it in window.items)
    assert window.items[3].metadata.first_author == "A2"  # Supplement übernimmt die Angaben des Hauptpapers

    # Das letzte Ergebnis aktualisiert Zähler und Knöpfe ohne Verzögerung
    monkeypatch.setattr(AnalysisScheduler, "is_busy", property(lambda _self: False))
    before = len(updates)
    window._update_summary_soon()
    assert len(updates) == before + 1 and window.accept_all_btn.isEnabled()
    window.close()


def test_rows_are_found_after_removing_entries(tmp_path: Path, monkeypatch):
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(AnalysisScheduler, "enqueue_many", lambda *_a, **_k: None)
    window = mw.MainWindow(config_store=ConfigStore(config_dir=tmp_path / "cfg"))
    pdfs = [tmp_path / f"p{i}.pdf" for i in range(5)]
    for pdf in pdfs:
        pdf.touch()
    window.add_pdf_files(pdfs)
    items = list(window.items)
    assert [window._find_item(it.id)[0] for it in items] == [0, 1, 2, 3, 4]
    window._remove_rows([1])
    assert window._find_item(items[1].id) == (None, None)
    assert [window._find_item(it.id)[0] for it in (items[0], items[2], items[4])] == [0, 1, 3]
    window.close()
