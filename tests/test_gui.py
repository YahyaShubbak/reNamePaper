"""Offscreen-GUI-Tests für MainWindow, EditPaperDialog, Lock-Warteschlange und Undo."""

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from renamepaper.config import ConfigStore
from renamepaper.gui.edit_dialog import EditPaperDialog
from renamepaper.gui.main_window import MainWindow
from renamepaper.gui.settings_dialog import SettingsDialog
from renamepaper.models import AppSettings, PaperItem, PaperMetadata, RenameStatus


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_edit_dialog_highlights_missing_and_updates_preview(tmp_path: Path):
    _ensure_qapp()
    pdf = tmp_path / "generic.pdf"
    pdf.write_bytes(b"%PDF-1.4")

    item = PaperItem(original_path=pdf)
    item.metadata = PaperMetadata(
        year="2015",
        first_author="Ahrend",
        journal="J. Magn. Magn. Mater.",
        journal_full="Journal of Magnetism and Magnetic Materials",
        volume="",
        pages="292-296",
        title="Stray fields",
        full_title="Stray fields above artificial magnetic in-plane domains",
        source="Heuristik (Offline)",
    )
    item.metadata.rebuild_warnings()

    dlg = EditPaperDialog(item, AppSettings())
    assert not dlg.warning_banner.isHidden()

    # Fehlendes Volume nachtragen -> Warnung verschwindet, Vorschau aktualisiert sich
    dlg.volume_edit.setText("381")
    assert dlg.warning_banner.isHidden()
    assert dlg.preview_edit.text() == "2015-Ahrend-J. Magn. Magn. Mater.-381-292-296-Stray fields.pdf"
    dlg.close()


def test_settings_dialog_roundtrip():
    _ensure_qapp()
    settings = AppSettings(online_doi_lookup=True, max_title_length=70, local_llm_enabled=True, local_llm_use_abstract=True)
    custom = {"Journal of Magnetism and Magnetic Materials": "JMMM"}

    dlg = SettingsDialog(settings, custom)
    dlg.max_title_spin.setValue(65)
    dlg.underscores_cb.setChecked(True)
    dlg.llm_abstract_cb.setChecked(False)
    dlg._on_save()

    new_settings, new_custom = dlg.get_results()
    assert new_settings.max_title_length == 65
    assert new_settings.use_underscores is True
    assert new_settings.local_llm_enabled is True
    assert new_settings.local_llm_use_abstract is False
    assert new_custom == custom
    dlg.close()


def test_main_window_rename_and_undo_flow(tmp_path: Path):
    _ensure_qapp()
    store = ConfigStore(config_dir=tmp_path / "cfg")
    win = MainWindow(config_store=store)

    pdf = tmp_path / "1-s2.0-test-main.pdf"
    pdf.write_bytes(b"%PDF-1.4")

    item = PaperItem(original_path=pdf)
    meta = PaperMetadata(
        year="2015",
        first_author="Ahrend",
        journal="J. Magn. Magn. Mater.",
        volume="381",
        pages="292-296",
        title="Stray fields above artificial magnetic in-plane domains",
        full_title="Stray fields above artificial magnetic in-plane domains",
        source="Crossref (DOI)",
    )
    meta.rebuild_warnings()
    win.items.append(item)
    win.table.insertRow(0)
    win._on_analysis_finished(
        item.id,
        meta,
        "2015-Ahrend-J. Magn. Magn. Mater.-381-292-296-Stray fields above artificial magnetic in-plane domains.pdf",
    )

    assert item.status == RenameStatus.READY
    assert win.accept_all_btn.isEnabled()

    # Umbenennen ausführen
    win._execute_rename_batch([item])
    assert item.status == RenameStatus.RENAMED
    expected = tmp_path / "2015-Ahrend-J. Magn. Magn. Mater.-381-292-296-Stray fields above artificial magnetic in-plane domains.pdf"
    assert expected.exists()
    assert not pdf.exists()
    assert win.undo_btn.isEnabled()

    # Rückgängig ausführen
    win._undo_last_batch()
    assert pdf.exists()
    assert not expected.exists()
    assert item.status == RenameStatus.READY

    win.close()


def test_main_window_persists_and_restores_pending_locked_rename(tmp_path: Path):
    _ensure_qapp()
    store = ConfigStore(config_dir=tmp_path / "cfg")

    pdf = tmp_path / "locked_before_restart.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    target = tmp_path / "2012-Holzinger-Appl. Phys. Lett.-100-153504-Microfluid mixing.pdf"
    store.save_pending_renames([{"source": str(pdf), "target": str(target)}])

    # Beim Neustart prüft MainWindow gespeicherte Warteschlange und benennt freie Datei sofort um!
    win = MainWindow(config_store=store)
    assert target.exists()
    assert not pdf.exists()
    assert store.load_pending_renames() == []
    win.close()


def test_language_flag_toggle_switches_gui_between_de_and_en(tmp_path: Path):
    _ensure_qapp()
    store = ConfigStore(config_dir=tmp_path / "cfg")
    win = MainWindow(config_store=store)

    # Standardmäßig Deutsch + Version 0.7.2 sichtbar + schlichte rahmenlose Flagge
    assert win.lang == "de"
    assert win.version_lbl.text() == "v0.7.2"
    assert "Umbenennen" in win.windowTitle()
    assert win.clear_all_btn.text() == "Liste leeren"
    assert win.settings_btn.text() == "Einstellungen"
    assert not win.lang_btn.icon().isNull()
    assert win.lang_btn.isFlat() is True
    assert win.lang_btn.width() <= 24
    assert "check.svg" in win.styleSheet()
    assert not win.windowIcon().isNull()

    # Klick auf Deutschlandflagge -> Englandflagge & englische GUI
    win.lang_btn.click()
    assert win.lang == "en"
    assert store.load_settings().language == "en"
    assert "Rename PDF Papers" in win.windowTitle()
    assert win.clear_all_btn.text() == "Clear All"
    assert win.settings_btn.text() == "Settings"
    assert "Drop PDF papers or books here" in win.drop_zone.title_lbl.text()

    # Auch Dialoge laufen auf Englisch
    s_dlg = SettingsDialog(win.settings, {})
    assert s_dlg.windowTitle() == "Settings – ReNamePaper"
    s_dlg.close()

    pdf = tmp_path / "demo.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    e_dlg = EditPaperDialog(PaperItem(original_path=pdf), win.settings)
    assert e_dlg.windowTitle() == "Edit Metadata"
    e_dlg.close()

    # Erneuter Klick -> zurück auf Deutsch
    win.lang_btn.click()
    assert win.lang == "de"
    assert win.clear_all_btn.text() == "Liste leeren"
    win.close()


def test_auto_growing_journal_list_preserves_custom_overrides_and_skips_books(tmp_path: Path):
    _ensure_qapp()
    from renamepaper.models import DocumentType

    store = ConfigStore(config_dir=tmp_path / "cfg")
    store.save_custom_journals({"Journal of Magnetism and Magnetic Materials": "JMMM"})
    win = MainWindow(config_store=store)

    # 1. Paper mit neuem Journal -> wird automatisch in custom_journals aufgenommen
    p1 = tmp_path / "new_journal.pdf"
    p1.write_bytes(b"%PDF-1.4")
    it1 = PaperItem(original_path=p1)
    m1 = PaperMetadata(
        doc_type=DocumentType.PAPER,
        year="2021",
        first_author="Ito",
        journal="Langmuir",
        journal_full="Langmuir",
        volume="15",
        pages="2788-2793",
        title="Silver binding",
        source="Crossref (DOI)",
    )
    win.items.append(it1)
    win.table.insertRow(0)
    win._on_analysis_finished(it1.id, m1, "2021-Ito-Langmuir-15-2788-2793-Silver binding.pdf")
    assert "Langmuir" in win.custom_journals
    assert store.load_custom_journals()["Langmuir"] == "Langmuir"

    # 2. Paper mit bereits benutzerdefinierter Abkürzung -> Override bleibt unangetastet
    p2 = tmp_path / "existing_journal.pdf"
    p2.write_bytes(b"%PDF-1.4")
    it2 = PaperItem(original_path=p2)
    m2 = PaperMetadata(
        doc_type=DocumentType.PAPER,
        year="2015",
        first_author="Ahrend",
        journal="J. Magn. Magn. Mater.",
        journal_full="Journal of Magnetism and Magnetic Materials",
        volume="381",
        pages="292-296",
        title="Stray fields",
        source="Crossref (DOI)",
    )
    win.items.append(it2)
    win.table.insertRow(1)
    win._on_analysis_finished(it2.id, m2, "2015-Ahrend-JMMM-381-292-296-Stray fields.pdf")
    assert store.load_custom_journals()["Journal of Magnetism and Magnetic Materials"] == "JMMM"

    # 3. Buch -> wird NICHT in die Journal-Liste eingetragen
    p3 = tmp_path / "book.pdf"
    p3.write_bytes(b"%PDF-1.4")
    it3 = PaperItem(original_path=p3)
    m3 = PaperMetadata(
        doc_type=DocumentType.BOOK,
        year="2003",
        first_author="Bergmann-Schaefer",
        journal="Ignored",
        journal_full="Ignored Publisher",
        title="Experimentalphysik 4",
        source="Qwen3.5-2B (Lokal)",
    )
    win.items.append(it3)
    win.table.insertRow(2)
    win._on_analysis_finished(it3.id, m3, "2003-Bergmann-Schaefer-Experimentalphysik 4.pdf")
    assert "Ignored Publisher" not in store.load_custom_journals()
    win.close()


def test_settings_dialog_formatting_personalizations_and_journal_filter():
    _ensure_qapp()
    settings = AppSettings()
    journals = {
        "Journal of Applied Physics": "J. Appl. Phys.",
        "Langmuir": "Langmuir",
        "Physical Review Letters": "Phys. Rev. Lett.",
    }
    dlg = SettingsDialog(settings, journals)

    # Live-Vorschau reagiert sofort auf Startseite-only & Punkte entfernen
    assert "16525-16528" in dlg.preview_paper_lbl.text()
    idx_first = dlg.pages_format_combo.findData("first")
    dlg.pages_format_combo.setCurrentIndex(idx_first)
    assert "16525-16528" not in dlg.preview_paper_lbl.text()
    assert "-16525-" in dlg.preview_paper_lbl.text()

    dlg.strip_dots_cb.setChecked(True)
    assert "J Appl Phys" in dlg.preview_paper_lbl.text()

    # Filter blendet nicht passende Zeilen aus, aber _on_save behält ALLE Einträge!
    dlg.journal_filter_edit.setText("Langmuir")
    visible_rows = sum(not dlg.journal_table.isRowHidden(r) for r in range(dlg.journal_table.rowCount()))
    assert visible_rows == 1

    dlg._on_save()
    new_settings, new_journals = dlg.get_results()
    assert new_settings.pages_format == "first"
    assert new_settings.journal_strip_dots is True
    assert len(new_journals) == 3
    dlg.close()
