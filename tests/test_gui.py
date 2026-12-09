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

    # Standardmäßig Deutsch + Version 0.7 sichtbar + schlichte rahmenlose Flagge
    assert win.lang == "de"
    assert win.version_lbl.text() == "v0.7"
    assert "Umbenennen" in win.windowTitle()
    assert win.clear_all_btn.text() == "Liste leeren"
    assert win.settings_btn.text() == "Einstellungen"
    assert not win.lang_btn.icon().isNull()
    assert win.lang_btn.isFlat() is True
    assert win.lang_btn.width() <= 24
    assert "check.svg" in win.styleSheet()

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
    assert s_dlg.windowTitle() == "Settings – RenamePaper"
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
