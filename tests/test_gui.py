"""Offscreen-GUI-Tests für MainWindow, EditPaperDialog, Lock-Warteschlange und Undo."""

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from renamepaper import __version__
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

    # Standardmäßig Deutsch + aktuelle Version sichtbar + schlichte rahmenlose Flagge
    assert win.lang == "de"
    assert win.version_lbl.text() == f"v{__version__}"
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

    # Zweisprachige Buch-Auflagen: DE- und EN-Vorschau unabhängig prüfen
    assert "-Auf.2.pdf" in dlg.preview_book_lbl.text()
    assert "-Ed.2.pdf" in dlg.preview_book_en_lbl.text()
    dlg.edition_format_combo.setCurrentIndex(dlg.edition_format_combo.findData("Aufl."))
    dlg.edition_format_en_combo.setCurrentIndex(dlg.edition_format_en_combo.findData("omit"))
    assert "-Aufl.2.pdf" in dlg.preview_book_lbl.text()
    assert "-Ed.2.pdf" not in dlg.preview_book_en_lbl.text()
    assert "-Auf.2.pdf" not in dlg.preview_book_en_lbl.text()

    # Always-abstract-Checkbox reagiert auf KI-Aktivierung und wird sauber gespeichert
    assert dlg.always_abstract_cb.isEnabled() is True
    dlg.always_abstract_cb.setChecked(True)
    dlg.llm_enabled_cb.setChecked(False)
    assert dlg.always_abstract_cb.isEnabled() is False
    dlg.llm_enabled_cb.setChecked(True)
    assert dlg.always_abstract_cb.isEnabled() is True

    # Filter blendet nicht passende Zeilen aus, aber _on_save behält ALLE Einträge!
    dlg.journal_filter_edit.setText("Langmuir")
    visible_rows = sum(not dlg.journal_table.isRowHidden(r) for r in range(dlg.journal_table.rowCount()))
    assert visible_rows == 1

    dlg._on_save()
    new_settings, new_journals = dlg.get_results()
    assert new_settings.pages_format == "first"
    assert new_settings.journal_strip_dots is True
    assert new_settings.edition_format == "Aufl."
    assert new_settings.edition_format_en == "omit"
    assert new_settings.always_summarize_from_abstract is True
    assert len(new_journals) == 3
    dlg.close()


def test_changing_journal_abbreviation_updates_all_loaded_papers_with_visible_flash(tmp_path: Path):
    import time
    from PySide6.QtCore import QCoreApplication

    _ensure_qapp()
    store = ConfigStore(config_dir=tmp_path / "cfg")
    win = MainWindow(config_store=store)

    # 10 Paper desselben Journals + 1 Paper eines anderen Journals laden
    for i in range(10):
        pdf = tmp_path / f"jcis_{i}.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        it = PaperItem(original_path=pdf)
        m = PaperMetadata(
            year="1981",
            first_author=f"Author{i}",
            journal="J. Colloid Interface Sci.",
            journal_full="Journal of Colloid and Interface Science",
            volume="83",
            pages=f"{10 + i}-{20 + i}",
            title=f"Study {i}",
            full_title=f"Study {i}",
            source="Crossref (DOI)",
        )
        win.items.append(it)
        win.table.insertRow(i)
        win._on_analysis_finished(
            it.id,
            m,
            f"1981-Author{i}-J. Colloid Interface Sci.-83-{10 + i}-{20 + i}-Study {i}.pdf",
        )

    other_pdf = tmp_path / "langmuir.pdf"
    other_pdf.write_bytes(b"%PDF-1.4")
    other_it = PaperItem(original_path=other_pdf)
    other_m = PaperMetadata(
        year="1999",
        first_author="Ito",
        journal="Langmuir",
        journal_full="Langmuir",
        volume="15",
        pages="2788-2793",
        title="Silver binding",
        full_title="Silver binding",
        source="Crossref (DOI)",
    )
    win.items.append(other_it)
    win.table.insertRow(10)
    win._on_analysis_finished(other_it.id, other_m, "1999-Ito-Langmuir-15-2788-2793-Silver binding.pdf")

    # 1) Im EditPaperDialog auf Paper #0 Journal-Abkürzung ändern -> Checkbox aktiviert sich automatisch!
    dlg = EditPaperDialog(win.items[0], win.settings)
    assert dlg.remember_journal_cb.isChecked() is False
    dlg.journal_edit.setText("JCIS")
    assert dlg.remember_journal_cb.isChecked() is True
    dlg._on_accept()
    meta0, new_name0, remember = dlg.get_result()
    assert remember == ("Journal of Colloid and Interface Science", "JCIS")
    dlg.close()

    # 2) Übernahme simulieren (wie in _edit_row): Journal-Liste aktualisiert + übrige 9 Paper flackern "in progress"
    win.items[0].metadata = meta0
    win.items[0].target_filename = new_name0
    win.custom_journals = win.config_store.set_custom_journal(*remember)
    win._reformat_pending_items(resummarize_titles=False, exclude_ids={win.items[0].id}, flash_changed=True)

    # Journal-Liste sofort gespeichert
    assert store.load_custom_journals()["Journal of Colloid and Interface Science"] == "JCIS"
    # Die anderen 9 JCIS-Paper sind kurz sichtbar im Status ANALYZING ("Aktualisiere Vorschau…")
    for idx in range(1, 10):
        assert win.items[idx].status == RenameStatus.ANALYZING
        assert "Aktualisiere" in win.items[idx].status_message
    # Das fremde Langmuir-Paper bleibt unberührt READY
    assert win.items[10].status == RenameStatus.READY

    # Nach ~300 ms Event-Loop-Durchlauf haben ALLE 10 JCIS-Paper die neue Abkürzung!
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if all(win.items[idx].status == RenameStatus.READY for idx in range(1, 10)):
            break
        time.sleep(0.02)

    for idx in range(10):
        assert win.items[idx].status == RenameStatus.READY
        assert "-JCIS-" in win.items[idx].target_filename
    assert "-Langmuir-" in win.items[10].target_filename
    win.close()


def test_drag_and_drop_accepts_many_pdfs_and_windows_shell_idlist_fallback(tmp_path: Path):
    import sys
    from PySide6.QtCore import QByteArray, QMimeData, QPointF, Qt, QUrl
    from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
    from renamepaper.gui.main_window import _SHELL_IDLIST_MIME, _extract_dropped_paths

    _ensure_qapp()
    store = ConfigStore(config_dir=tmp_path / "cfg")
    win = MainWindow(config_store=store)

    pdfs = []
    for i in range(8):
        p = tmp_path / f"paper_{i}.pdf"
        p.write_bytes(b"%PDF-1.4")
        pdfs.append(p)

    # 1) 8 PDFs gleichzeitig über dragEnterEvent -> dragMoveEvent -> dropEvent (kein 3-PDF-Limit!)
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in pdfs])

    ev_enter = QDragEnterEvent(
        QPointF(20, 20), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    )
    win.drop_zone.dragEnterEvent(ev_enter)
    assert ev_enter.isAccepted() is True

    ev_move = QDragMoveEvent(
        QPointF(25, 25), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    )
    win.drop_zone.dragMoveEvent(ev_move)
    assert ev_move.isAccepted() is True

    received: list[list[str]] = []
    win.drop_zone.files_dropped.connect(lambda paths: received.append(paths))
    ev_drop = QDropEvent(
        QPointF(25, 25), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
    )
    win.drop_zone.dropEvent(ev_drop)
    assert ev_drop.isAccepted() is True
    assert len(received) == 1
    assert len(received[0]) == 8

    # 2) Auf Windows: Shell IDList Array (CIDA) Fallback, selbst wenn urls() leer ist (MAX_PATH-Bug in Qt6)
    if sys.platform == "win32":
        import ctypes
        import struct

        ctypes.windll.ole32.CoInitialize(None)
        shell32 = ctypes.windll.shell32
        shell32.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
        shell32.ILCreateFromPathW.restype = ctypes.c_void_p
        shell32.ILGetSize.argtypes = [ctypes.c_void_p]
        shell32.ILGetSize.restype = ctypes.c_uint
        shell32.ILFindLastID.argtypes = [ctypes.c_void_p]
        shell32.ILFindLastID.restype = ctypes.c_void_p
        shell32.ILFree.argtypes = [ctypes.c_void_p]
        shell32.ILFree.restype = None

        def _pidl_bytes(path_str: str, *, last_only: bool = False) -> bytes:
            pidl = shell32.ILCreateFromPathW(path_str)
            assert pidl
            try:
                target = shell32.ILFindLastID(pidl) if last_only else pidl
                size = shell32.ILGetSize(target)
                return ctypes.string_at(target, size)
            finally:
                shell32.ILFree(pidl)

        parent_bytes = _pidl_bytes(str(tmp_path), last_only=False)
        child_blobs = [_pidl_bytes(str(p), last_only=True) for p in pdfs[:5]]
        cidl = len(child_blobs)
        header_size = 4 * (cidl + 2)
        offsets = [header_size]
        cur = header_size + len(parent_bytes)
        for cb in child_blobs:
            offsets.append(cur)
            cur += len(cb)
        cida_raw = struct.pack(f"<I{cidl + 1}I", cidl, *offsets) + parent_bytes + b"".join(child_blobs)

        mime_cida = QMimeData()
        # Bewusst KEINE urls() setzen — simuliert Qt6s leeres urls() bei > 260 Zeichen!
        mime_cida.setData(_SHELL_IDLIST_MIME, QByteArray(cida_raw))
        extracted = _extract_dropped_paths(mime_cida)
        assert len(extracted) == 5
        assert all(p.endswith(".pdf") for p in extracted)

        ev_win_enter = QDragEnterEvent(
            QPointF(20, 20), Qt.DropAction.CopyAction, mime_cida, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        )
        win.dragEnterEvent(ev_win_enter)
        assert ev_win_enter.isAccepted() is True

    win.close()


def test_orange_accent_and_dark_theme_setting_roundtrip(tmp_path: Path):
    from renamepaper.gui.styles import ACCENT_HEX, get_app_stylesheet, get_theme_palette

    _ensure_qapp()
    assert ACCENT_HEX == "#ff7f0e"

    light_css = get_app_stylesheet("light")
    dark_css = get_app_stylesheet("dark")
    assert "#ff7f0e" in light_css
    assert "#ff7f0e" in dark_css
    assert "#2563eb" not in light_css
    assert "#2563eb" not in dark_css
    assert "#181a1f" in dark_css
    assert "chevron-down-dark.svg" in dark_css

    # SettingsDialog: Wechsel auf Dark Theme aktualisiert Live-Vorschau und speichert "dark"
    settings = AppSettings(language="en", theme="light")
    dlg = SettingsDialog(settings, {})
    assert "#ffffff" in dlg.styleSheet()
    dark_idx = dlg.theme_combo.findData("dark")
    assert dark_idx >= 0
    dlg.theme_combo.setCurrentIndex(dark_idx)
    assert "#181a1f" in dlg.styleSheet()
    assert "#ff7f0e" in dlg.styleSheet()
    dlg._on_save()
    saved_settings, _ = dlg.get_results()
    assert saved_settings.theme == "dark"
    dlg.close()

    # MainWindow + EditPaperDialog laden & rendern im Dark Theme inkl. Tabellen-Farben
    store = ConfigStore(config_dir=tmp_path / "cfg")
    store.save_settings(saved_settings)
    win = MainWindow(config_store=store)
    assert win.settings.theme == "dark"
    assert "#181a1f" in win.styleSheet()
    assert "#ff7f0e" in win.drop_zone._idle_style

    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    item = PaperItem(original_path=pdf)
    item.status = RenameStatus.READY
    item.target_filename = "2024-Doe-Nature-1-10-Test.pdf"
    item.status_message = "Crossref (DOI)"
    win.items.append(item)
    win.table.insertRow(0)
    win._populate_row(0, item)
    dark_palette = get_theme_palette("dark")
    expected_ready_bg = dark_palette["status_colors"][RenameStatus.READY][1]
    assert win.table.item(0, 1).background().color().name() == expected_ready_bg

    edit_dlg = EditPaperDialog(item, win.settings)
    assert "#181a1f" in edit_dlg.styleSheet()
    assert "#ff7f0e" in edit_dlg.styleSheet()
    edit_dlg.close()
    win.close()


def test_supplemental_info_settings_and_live_pair_sync(tmp_path: Path):
    _ensure_qapp()

    # 1) SettingsDialog: SI-Suffix ist frei anpassbar mit Live-Vorschau (Standard: _SI)
    dlg = SettingsDialog(AppSettings(language="en"), {})
    assert dlg.si_suffix_combo.currentText() == "_SI"
    assert dlg.preview_si_lbl.text().endswith("_SI.pdf")
    dlg.si_suffix_combo.setCurrentText("-Supp")
    assert dlg.preview_si_lbl.text().endswith("-Supp.pdf")
    dlg._on_save()
    saved_cfg, _ = dlg.get_results()
    assert saved_cfg.si_suffix == "-Supp"
    dlg.close()

    # 2) MainWindow: Verknüpftes SI übernimmt automatisch Titel/Metadaten vom Hauptpaper
    store = ConfigStore(config_dir=tmp_path / "cfg")
    store.save_settings(AppSettings(language="en", si_suffix="_SI", local_llm_enabled=False))
    win = MainWindow(config_store=store)

    main_pdf = tmp_path / "paper.pdf"
    si_pdf = tmp_path / "paper_supl.pdf"
    main_pdf.write_bytes(b"%PDF-1.4")
    si_pdf.write_bytes(b"%PDF-1.4")

    main_item = PaperItem(original_path=main_pdf)
    si_item = PaperItem(original_path=si_pdf)
    win.items.extend([main_item, si_item])
    win.table.insertRow(0)
    win.table.insertRow(1)

    si_meta = PaperMetadata(
        year="2013",
        first_author="Li",
        journal="Lab Chip",
        volume="13",
        pages="4400",
        title="Rule shortened title",
        is_supplemental=True,
        paired_main_path=str(main_pdf),
        source="Crossref (DOI)",
    )
    win._on_analysis_finished(si_item.id, si_meta, "2013-Li-Lab Chip-13-4400-Rule shortened title_SI.pdf")

    # Hauptpaper wird mit finalem AI-Titel fertig -> verknüpftes SI zieht sofort mit identischem Titel nach!
    main_meta = PaperMetadata(
        year="2013",
        first_author="Li",
        journal="Lab Chip",
        journal_full="Lab on a Chip",
        volume="13",
        pages="4400",
        title="Flow enhanced nonlinear separation of beads",
        source="Crossref (DOI)",
    )
    win._on_analysis_finished(
        main_item.id,
        main_meta,
        "2013-Li-Lab Chip-13-4400-Flow enhanced nonlinear separation of beads.pdf",
    )
    assert si_item.target_filename == "2013-Li-Lab Chip-13-4400-Flow enhanced nonlinear separation of beads_SI.pdf"
    assert "SI" in si_item.status_message

    # Manuelles Umschalten im Kontextmenü entfernt/ergänzt _SI-Suffix
    win._toggle_supplemental(1)
    assert si_item.metadata.is_supplemental is False
    assert not si_item.target_filename.endswith("_SI.pdf")
    win._link_si_to_loaded_item(1, main_item.id)
    assert si_item.metadata.is_supplemental is True
    assert si_item.target_filename == "2013-Li-Lab Chip-13-4400-Flow enhanced nonlinear separation of beads_SI.pdf"
    win.close()


def test_optional_qwen4b_model_selector_ram_notice_and_badge(tmp_path: Path, monkeypatch):
    import renamepaper.gui.main_window as mw_mod

    _ensure_qapp()

    # 1) SettingsDialog: Standard Gemma versteckt RAM-Hinweis; Auswahl von 4B zeigt RAM-Hinweis & speichert "qwen3.5-4b"
    dlg = SettingsDialog(AppSettings(language="de"), {})
    assert dlg.model_preset_combo.currentData() == "gemma-4-e2b"
    assert dlg.model_ram_hint_lbl.isHidden() is True
    assert "Gemma 4 E2B" in dlg.llm_group.title()

    idx_4b = dlg.model_preset_combo.findData("qwen3.5-4b")
    assert idx_4b >= 0
    dlg.model_preset_combo.setCurrentIndex(idx_4b)
    assert dlg.model_ram_hint_lbl.isHidden() is False
    assert "RAM" in dlg.model_ram_hint_lbl.text()
    assert "Qwen3.5-4B" in dlg.llm_group.title()

    dlg._on_save()
    saved, _ = dlg.get_results()
    assert saved.local_llm_model == "qwen3.5-4b"
    dlg.close()

    # 2) MainWindow zeigt im Badge "Qwen3.5-4B", sobald Runtime + 4B-Modell bereit sind
    monkeypatch.setattr(mw_mod, "runtime_ready_if_known", lambda: True)
    monkeypatch.setattr(mw_mod, "is_model_ready", lambda custom_path="", model_key="gemma-4-e2b": model_key == "qwen3.5-4b")

    store = ConfigStore(config_dir=tmp_path / "cfg")
    store.save_settings(saved)
    win = MainWindow(config_store=store)
    assert "Qwen3.5-4B" in win.llm_badge_btn.text()
    assert "Qwen3.5-4B" in win.llm_badge_btn.toolTip()

    # Alle vier Textspalten (Status, Aktueller Name, Neuer Name, Quelle / Hinweis) müssen frei skalierbar sein
    from PySide6.QtWidgets import QHeaderView

    hdr = win.table.horizontalHeader()
    for col in (1, 2, 3, 4):
        assert hdr.sectionResizeMode(col) == QHeaderView.ResizeMode.Interactive
    assert hdr.stretchLastSection() is True
    win.close()


def test_reveal_in_explorer_handles_spaces_commas_and_fallback_quoting(tmp_path: Path, monkeypatch):
    import renamepaper.gui.main_window as mw_mod

    _ensure_qapp()
    folder = tmp_path / "Brownian Motion"
    folder.mkdir()
    pdf = folder / "2024-Doe-Ann. Phys.-10-12-Magnetic beads, forces & flow.pdf"
    pdf.write_bytes(b"%PDF-1.4")

    store = ConfigStore(config_dir=tmp_path / "cfg")
    win = MainWindow(config_store=store)

    # 1) Primärer Pfad nutzt _win_reveal_file (Shell API SHOpenFolderAndSelectItems)
    revealed: list[Path] = []
    monkeypatch.setattr(mw_mod.sys, "platform", "win32")
    monkeypatch.setattr(mw_mod, "_win_reveal_file", lambda p: revealed.append(p) or True)
    win._reveal_in_explorer(pdf)
    assert revealed == [pdf]

    # 2) Fallback auf explorer.exe setzt /select, außerhalb der Anführungszeichen (nie '"/select,..."')
    popen_calls: list[object] = []
    monkeypatch.setattr(mw_mod, "_win_reveal_file", lambda _p: False)
    monkeypatch.setattr(mw_mod.subprocess, "Popen", lambda cmd, *a, **kw: popen_calls.append(cmd))
    win._reveal_in_explorer(pdf)
    assert len(popen_calls) == 1
    cmd = str(popen_calls[0])
    assert cmd.startswith('explorer.exe /select,"')
    assert '"/select,' not in cmd
    assert str(pdf) in cmd
    win.close()


def test_multiselect_and_delete_from_disk_with_confirmation(tmp_path: Path, monkeypatch):
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtWidgets import QAbstractItemView
    import renamepaper.gui.main_window as mw_mod

    _ensure_qapp()
    store = ConfigStore(config_dir=tmp_path / "cfg")
    store.save_settings(AppSettings(language="de", local_llm_enabled=False))
    win = MainWindow(config_store=store)

    assert win.table.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection

    pdfs = []
    for i in range(4):
        p = tmp_path / f"paper_{i}.pdf"
        p.write_bytes(b"%PDF-1.4")
        pdfs.append(p)
        item = PaperItem(original_path=p)
        item.status = RenameStatus.READY
        item.target_filename = f"2024-Author-Nature-1-{i}-Title.pdf"
        win.items.append(item)
        win.table.insertRow(i)
        win._populate_row(i, item)

    # Mehrfachauswahl (wie Strg+Klick auf Zeilen 0 und 2)
    sel = win.table.selectionModel()
    assert sel is not None
    sel.select(
        win.table.model().index(0, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )
    sel.select(
        win.table.model().index(2, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )
    assert win._selected_rows() == [0, 2]

    # Sicherheits-Guard: Nicht-PDFs dürfen niemals gelöscht werden
    txt = tmp_path / "notes.txt"
    txt.write_text("keep", encoding="utf-8")
    outcome, _ = mw_mod._delete_pdf_from_disk(txt)
    assert outcome == "error"
    assert txt.exists()

    # 1) Warnung abgebrochen -> Dateien bleiben auf Datenträger UND in Liste
    monkeypatch.setattr(win, "_confirm_delete_from_disk", lambda _targets: False)
    win._delete_rows_from_disk([0, 2])
    assert len(win.items) == 4
    assert all(p.exists() for p in pdfs)

    # 2) Warnung bestätigt -> nur ausgewählte PDFs werden gelöscht und aus Liste + Undo-Stack entfernt
    win.undo_stack.append([(pdfs[0], tmp_path / "old_0.pdf"), (pdfs[1], tmp_path / "old_1.pdf")])
    # Ohne den echten Papierkorb des Benutzers zu füllen: Papierkorb scheitert, endgültiges Löschen wird bestätigt
    monkeypatch.setattr(mw_mod.QFile, "moveToTrash", staticmethod(lambda _p: False))
    monkeypatch.setattr(win, "_confirm_delete_from_disk", lambda targets: len(targets) == 2)
    monkeypatch.setattr(win, "_confirm_permanent_delete", lambda targets: len(targets) == 2)
    win._delete_rows_from_disk([0, 2])

    assert not pdfs[0].exists()
    assert pdfs[1].exists()
    assert not pdfs[2].exists()
    assert pdfs[3].exists()
    assert [it.current_path for it in win.items] == [pdfs[1], pdfs[3]]
    assert win.table.rowCount() == 2
    assert win.undo_stack == [[(pdfs[1], tmp_path / "old_1.pdf")]]

    # 3) Entf-Taste entfernt mehrere markierte Zeilen nur aus der Liste (lässt Dateien auf Datenträger!)
    win.table.selectAll()
    assert win._selected_rows() == [0, 1]
    win._remove_selected_row()
    assert len(win.items) == 0
    assert pdfs[1].exists() and pdfs[3].exists()
    win.close()


def test_rename_ready_files_while_scheduler_paused(tmp_path: Path):
    _ensure_qapp()
    store = ConfigStore(config_dir=tmp_path / "cfg")
    store.save_settings(AppSettings(language="en", local_llm_enabled=False))
    win = MainWindow(config_store=store)

    p_ready = tmp_path / "raw_ready.pdf"
    p_warn = tmp_path / "raw_warn.pdf"
    p_analyzing = tmp_path / "raw_analyzing.pdf"
    for p in (p_ready, p_warn, p_analyzing):
        p.write_bytes(b"%PDF-1.4")

    it_ready = PaperItem(original_path=p_ready)
    it_ready.status = RenameStatus.READY
    it_ready.target_filename = "2024-Doe-Nature-10-12-Ready Paper.pdf"

    it_warn = PaperItem(original_path=p_warn)
    it_warn.status = RenameStatus.WARNING
    it_warn.metadata.missing_fields = ["volume"]
    it_warn.metadata.warnings = ["Fehlt: Volume"]
    it_warn.target_filename = "2024-Smith-Science-Warn Paper.pdf"

    it_analyzing = PaperItem(original_path=p_analyzing)
    it_analyzing.status = RenameStatus.ANALYZING
    it_analyzing.status_message = "Analyzing PDF…"

    for idx, it in enumerate((it_ready, it_warn, it_analyzing)):
        win.items.append(it)
        win.table.insertRow(idx)
        win._populate_row(idx, it)
    win._update_summary_and_buttons()

    # Während aktiver Analyse bleibt der Hauptbutton gesperrt
    assert win.accept_all_btn.isEnabled() is False

    # Nach Klick auf Pause wird der Button für alle "Ready"-Dateien freigegeben
    win._on_pause_resume_clicked()
    assert win.scheduler.is_paused is True
    assert win.accept_all_btn.isEnabled() is True
    assert win.accept_all_btn.text() == "Rename Ready (1)"

    # Umbenennen im Pause-Modus benennt NUR die Ready-Datei um; Warning & Analyzing bleiben unberührt
    win._rename_all_selected()
    assert not p_ready.exists()
    assert (tmp_path / "2024-Doe-Nature-10-12-Ready Paper.pdf").exists()
    assert it_ready.status == RenameStatus.RENAMED
    assert p_warn.exists() and it_warn.status == RenameStatus.WARNING
    assert p_analyzing.exists() and it_analyzing.status == RenameStatus.ANALYZING
    assert win.accept_all_btn.isEnabled() is False

    # Nach Fortsetzen bleibt alles konsistent
    win._on_pause_resume_clicked()
    assert win.scheduler.is_paused is False
    win.close()


def test_collision_dialog_apply_to_all_yes_and_no(tmp_path: Path, monkeypatch):
    _ensure_qapp()
    store = ConfigStore(config_dir=tmp_path / "cfg")
    store.save_settings(AppSettings(language="en", local_llm_enabled=False))
    win = MainWindow(config_store=store)

    # Bestehende Zieldatei im Ordner erzeugt Kollision für alle 3 Batch-Einträge
    existing = tmp_path / "2026-Test-Paper.pdf"
    existing.write_bytes(b"%PDF-1.4")

    # 1) "Yes" + "Apply to all" -> fragt nur 1x und benennt alle 3 auf (2), (3), (4) um
    yes_items = []
    for i in range(3):
        src = tmp_path / f"dup_yes_{i}.pdf"
        src.write_bytes(b"%PDF-1.4")
        it = PaperItem(original_path=src)
        it.status = RenameStatus.READY
        it.target_filename = existing.name
        yes_items.append(it)
        win.items.append(it)
        win.table.insertRow(len(win.items) - 1)
        win._populate_row(len(win.items) - 1, it)

    prompts_yes = []

    def _fake_ask_yes(target_name, unique_name, *, show_apply_all):
        prompts_yes.append((target_name, unique_name, show_apply_all))
        return True, True

    monkeypatch.setattr(win, "_ask_collision_resolution", _fake_ask_yes)
    win._execute_rename_batch(yes_items)

    assert len(prompts_yes) == 1
    assert prompts_yes[0][2] is True
    assert (tmp_path / "2026-Test-Paper (2).pdf").exists()
    assert (tmp_path / "2026-Test-Paper (3).pdf").exists()
    assert (tmp_path / "2026-Test-Paper (4).pdf").exists()
    assert all(it.status == RenameStatus.RENAMED for it in yes_items)

    # 2) "No" + "Apply to all" -> fragt nur 1x und überspringt beide Dateien ohne Umbenennung
    no_items = []
    for i in range(2):
        src = tmp_path / f"dup_no_{i}.pdf"
        src.write_bytes(b"%PDF-1.4")
        it = PaperItem(original_path=src)
        it.status = RenameStatus.READY
        it.target_filename = existing.name
        no_items.append(it)
        win.items.append(it)
        win.table.insertRow(len(win.items) - 1)
        win._populate_row(len(win.items) - 1, it)

    prompts_no = []

    def _fake_ask_no(target_name, unique_name, *, show_apply_all):
        prompts_no.append((target_name, unique_name, show_apply_all))
        return False, True

    monkeypatch.setattr(win, "_ask_collision_resolution", _fake_ask_no)
    win._execute_rename_batch(no_items)

    assert len(prompts_no) == 1
    assert all(it.status == RenameStatus.ERROR for it in no_items)
    assert (tmp_path / "dup_no_0.pdf").exists()
    assert (tmp_path / "dup_no_1.pdf").exists()
    win.close()


def test_field_order_tiles_drag_drop_swap_insert_and_checkbox_sync():
    from PySide6.QtCore import QByteArray, QMimeData, QPointF, Qt
    from PySide6.QtGui import QDropEvent
    from renamepaper.gui.settings_dialog import _FIELD_TILE_MIME

    _ensure_qapp()
    dlg = SettingsDialog(AppSettings(language="en"), {})
    dlg.tabs.setCurrentIndex(1)
    dlg.resize(680, 680)
    dlg.show()
    QApplication.processEvents()

    w = dlg.field_order_widget
    assert w.get_visible_order() == ["year", "first_author", "journal", "volume", "pages", "title"]

    # 1) Element 4 (volume) AUF Element 2 (first_author) droppen -> Plätze tauschen (ohne Top-Level-Fenster-Flash!)
    before_top = set(QApplication.topLevelWidgets())
    old_tiles = list(w._tiles)
    author_rect = w._tiles[1].geometry()
    mime_vol = QMimeData()
    mime_vol.setData(_FIELD_TILE_MIME, QByteArray(b"volume"))
    ev_swap = QDropEvent(
        QPointF(author_rect.center()),
        Qt.DropAction.MoveAction,
        mime_vol,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    w.dropEvent(ev_swap)
    assert set(QApplication.topLevelWidgets()) <= before_top
    assert all((not t.isWindow()) and (not t.isVisible()) for t in old_tiles)
    assert ev_swap.isAccepted() is True
    assert w.get_visible_order() == ["year", "volume", "journal", "first_author", "pages", "title"]
    assert dlg.preview_paper_lbl.text().startswith("2021-129-J. Appl. Phys.-Ahrend-")

    # 2) Zurück auf Standard, dann Element 4 (volume) VOR Element 2 (first_author) droppen -> einfügen & nachrücken!
    dlg._on_reset_formatting()
    QApplication.processEvents()
    assert w.get_visible_order() == ["year", "first_author", "journal", "volume", "pages", "title"]

    gap_x = (w._tiles[0].geometry().right() + w._tiles[1].geometry().left()) / 2.0
    gap_y = w._tiles[1].geometry().center().y()
    ev_ins = QDropEvent(
        QPointF(gap_x, gap_y),
        Qt.DropAction.MoveAction,
        mime_vol,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    w.dropEvent(ev_ins)
    assert ev_ins.isAccepted() is True
    assert w.get_visible_order() == ["year", "volume", "first_author", "journal", "pages", "title"]
    assert dlg.preview_paper_lbl.text().startswith("2021-129-Ahrend-J. Appl. Phys.-")

    # 3) Checkbox abwählen blendet die Kachel sofort aus, aber Reihenfolge der übrigen bleibt erhalten
    dlg.inc_journal_cb.setChecked(False)
    assert w.get_visible_order() == ["year", "volume", "first_author", "pages", "title"]
    assert "J. Appl. Phys." not in dlg.preview_paper_lbl.text()

    # Wieder anhaken stellt die Kachel an ihrer Position wieder her
    dlg.inc_journal_cb.setChecked(True)
    assert w.get_visible_order() == ["year", "volume", "first_author", "journal", "pages", "title"]

    # Speichern persistiert die benutzerdefinierte Reihenfolge sauber in AppSettings.field_order
    dlg._on_save()
    saved, _ = dlg.get_results()
    assert saved.field_order == "year,volume,first_author,journal,pages,title"
    dlg.close()


def test_all_catalog_models_selectable_and_ai_titles_labelled(tmp_path: Path):
    from renamepaper.local_llm import MODEL_CATALOG

    _ensure_qapp()
    for lang in ("de", "en"):
        dlg = SettingsDialog(AppSettings(language=lang), {})
        combo = dlg.model_preset_combo
        assert combo.currentData() == "gemma-4-e2b"
        assert {combo.itemData(i) for i in range(combo.count())} == set(MODEL_CATALOG)
        for key, spec in MODEL_CATALOG.items():
            combo.setCurrentIndex(combo.findData(key))
            assert spec.short_name in combo.currentText()
            assert spec.short_name in dlg.llm_group.title()
            assert spec.repo_url in dlg.model_sources_lbl.text()
        dlg.close()

    # KI-Titel werden unabhängig vom Modellnamen als KI (nicht als Regel-Kürzung) angezeigt
    win = MainWindow(config_store=ConfigStore(config_dir=tmp_path / "cfg"))
    for method, expected in (
        ("Gemma 4 E2B (Lokal)", "via_ai"),
        ("Qwen3.5-4B (Lokal)", "via_ai"),
        ("Mein-Modell (Lokal)", "via_ai"),
        ("Regeln (Offline)", "via_rules"),
    ):
        assert win._shortened_via_label(method) == win._t(expected)
    win.close()


def test_legacy_qwen2b_setting_migrates_without_disabling_ai(tmp_path: Path):
    from renamepaper.config import get_shared_models_dir

    def load(name: str, files: tuple[str, ...], path: str = "") -> tuple[AppSettings, Path]:
        cfg = tmp_path / name
        models = cfg / "models"
        models.mkdir(parents=True)
        for fn in files:
            (models / fn).write_bytes(b"GGUF")
        store = ConfigStore(config_dir=cfg)
        store.save_settings(AppSettings(local_llm_model="qwen3.5-2b", local_llm_model_path=path.format(models=models)))
        return store.load_settings(), models

    old, new = "Qwen3.5-2B-Q4_K_M.gguf", "gemma-4-E2B-it-Q4_K_M.gguf"

    # Nur das alte Modell vorhanden -> läuft als eigene GGUF weiter
    s, models = load("only_old", (old,))
    assert s.local_llm_model == "gemma-4-e2b"
    assert Path(s.local_llm_model_path) == models / old
    # Gemma bereits vorhanden (auch bei explizit gespeichertem altem Standardpfad) -> Gemma
    for name, path in (("both", ""), ("both_explicit", "{models}/" + old)):
        s, _ = load(name, (old, new), path)
        assert (s.local_llm_model, s.local_llm_model_path) == ("gemma-4-e2b", "")
    # Gemma liegt schon im gemeinsamen Ordner
    get_shared_models_dir().mkdir()
    (get_shared_models_dir() / new).write_bytes(b"GGUF")
    s, _ = load("shared", (old,))
    assert s.local_llm_model_path == ""
    # Kein Modell -> neuer Standard; fremder eigener Pfad bleibt unangetastet
    s, _ = load("none", ())
    assert (s.local_llm_model, s.local_llm_model_path) == ("gemma-4-e2b", "")
    s, _ = load("custom", (old, new), "D:/llm/eigenes.gguf")
    assert s.local_llm_model_path == "D:/llm/eigenes.gguf"


def test_reselecting_same_preset_leaves_custom_gguf():
    _ensure_qapp()
    dlg = SettingsDialog(AppSettings(language="de", local_llm_model_path="D:/llm/eigenes.gguf"), {})
    combo = dlg.model_preset_combo
    combo.activated.emit(combo.currentIndex())
    assert dlg.settings.local_llm_model_path == ""
    assert "Gemma 4 E2B" in dlg.llm_group.title()
    dlg.close()
