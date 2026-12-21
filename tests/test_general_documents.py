"""Tests für Bonus-Funktion: KI-Zusammenfassung sonstiger Nicht-Paper/Buch/Thesis-PDFs (Rechnungen, Steuer, Anleitungen)."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
from PySide6.QtWidgets import QApplication

from renamepaper.config import ConfigStore
from renamepaper.extractor import extract_paper_metadata
from renamepaper.formatter import build_filename
from renamepaper.gui.edit_dialog import EditPaperDialog
from renamepaper.gui.main_window import MainWindow
from renamepaper.gui.settings_dialog import SettingsDialog
from renamepaper.local_llm import LocalTitleLLM, _parse_llm_metadata_json
from renamepaper.models import (
    AppSettings,
    DocumentType,
    PaperItem,
    PaperMetadata,
    RenameStatus,
    normalize_document_date,
)


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_normalize_document_date_and_general_document_formatting():
    assert normalize_document_date("2026_12") == "2026_12"
    assert normalize_document_date("2026-12") == "2026_12"
    assert normalize_document_date("2026-12-18") == "2026_12"
    assert normalize_document_date("15.04.2025") == "2025_04"
    assert normalize_document_date("09/2024") == "2024_09"
    assert normalize_document_date("2024") == "2024"
    assert normalize_document_date("not-a-date") == ""

    settings = AppSettings()

    # 1) Mit Jahr_Monat (Rechnung)
    inv = PaperMetadata(doc_type=DocumentType.DOCUMENT, year="2026_12", title="Rechnung-Röstmarket")
    inv.rebuild_warnings(settings=settings)
    assert not inv.warnings
    assert build_filename(inv, settings) == "2026_12-Rechnung-Röstmarket.pdf"

    # 2) Mit reinem Jahr (Steuererklärung)
    tax = PaperMetadata(doc_type=DocumentType.DOCUMENT, year="2024", title="Steuererklärung")
    tax.rebuild_warnings(settings=settings)
    assert not tax.warnings
    assert build_filename(tax, settings) == "2024-Steuererklärung.pdf"

    # 3) Ohne Datum (Anleitung) -> KEINE Warnung wegen fehlendem Datum!
    man = PaperMetadata(doc_type=DocumentType.DOCUMENT, year="", title="Anleitung-Kaffeemaschine")
    man.rebuild_warnings(settings=settings)
    assert not man.warnings
    assert build_filename(man, settings) == "Anleitung-Kaffeemaschine.pdf"

    # 4) Doppeltes führendes Datum im Titel wird sauber dedupliziert
    dup = PaperMetadata(doc_type=DocumentType.DOCUMENT, year="2026_12", title="2026_12-Rechnung-Röstmarket")
    assert build_filename(dup, settings) == "2026_12-Rechnung-Röstmarket.pdf"


def test_parse_llm_metadata_json_supports_document_date_and_thesis_mapping():
    raw_doc = (
        '{"doc_type":"document","year":"","date":"2026-12-03","author":"",'
        '"journal":"","volume":"","pages":"","edition":"","title":"Rechnung-Röstmarket"}'
    )
    parsed = _parse_llm_metadata_json(raw_doc)
    assert parsed is not None
    assert parsed["doc_type"] == "document"
    assert parsed["date"] == "2026_12"
    assert parsed["title"] == "Rechnung-Röstmarket"

    # Thesis-Synonym bleibt immer "paper" (nie "document")
    raw_thesis = '{"doc_type":"thesis","year":"2025","author":"Muster","title":"Magnetic Nanoparticles"}'
    parsed_t = _parse_llm_metadata_json(raw_thesis)
    assert parsed_t is not None
    assert parsed_t["doc_type"] == "paper"


def test_general_document_extraction_invoice_tax_and_long_manual(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("renamepaper.extractor.is_runtime_ready", lambda: True)
    monkeypatch.setattr("renamepaper.extractor.is_model_ready", lambda *_a, **_kw: True)

    # 1) Rechnung (1 Seite)
    inv_pdf = tmp_path / "scan_001.pdf"
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((50, 80), "Röstmarket GmbH - Rechnung", fontsize=14)
    p.insert_text((50, 120), "Rechnungsnummer: RM-2026-4412\nRechnungsdatum: 14.12.2026", fontsize=10)
    p.insert_text((50, 160), "Gesamtbetrag inkl. MwSt.: 42,90 EUR\nIBAN: DE89370400440532013000", fontsize=10)
    doc.save(inv_pdf)
    doc.close()

    captured_calls: list[dict] = []

    def fake_extract_inv(cls, front_text, **kwargs):
        captured_calls.append(kwargs)
        return {
            "doc_type": "document",
            "year": "",
            "date": "2026_12",
            "author": "",
            "journal": "",
            "volume": "",
            "pages": "",
            "edition": "",
            "title": "Rechnung-Röstmarket",
        }

    monkeypatch.setattr(LocalTitleLLM, "extract_metadata_from_text", classmethod(fake_extract_inv))
    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=True, local_llm_general_documents=True)
    meta_inv = extract_paper_metadata(inv_pdf, settings)

    assert meta_inv.doc_type == DocumentType.DOCUMENT
    assert meta_inv.year == "2026_12"
    assert meta_inv.title == "Rechnung-Röstmarket"
    assert not meta_inv.warnings
    assert captured_calls[-1]["allow_general_document"] is True
    assert captured_calls[-1]["hint_doc_type"] == "document"
    assert build_filename(meta_inv, settings) == "2026_12-Rechnung-Röstmarket.pdf"

    # 2) 60-seitige Bedienungsanleitung mit PDF creationDate -> darf NICHT als Buch gelten und übernimmt kein creationDate!
    man_pdf = tmp_path / "doc_9981.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"creationDate": "D:20250310120000"})
    for i in range(60):
        pg = doc.new_page()
        if i == 0:
            pg.insert_text((50, 100), "Bedienungsanleitung Kaffeevollautomat X300", fontsize=16)
            pg.insert_text((50, 140), "Sicherheitshinweise, Inbetriebnahme, Wartung und Reinigung", fontsize=10)
    doc.save(man_pdf)
    doc.close()

    monkeypatch.setattr(
        LocalTitleLLM,
        "extract_metadata_from_text",
        classmethod(
            lambda cls, front_text, **kwargs: {
                "doc_type": "document",
                "year": "2025",  # selbst wenn LLM ein Jahr in "year" setzt: bei Anleitung wird es ignoriert!
                "date": "",
                "author": "",
                "journal": "",
                "volume": "",
                "pages": "",
                "edition": "",
                "title": "Anleitung-Kaffeemaschine",
            }
        ),
    )
    meta_man = extract_paper_metadata(man_pdf, settings)
    assert meta_man.doc_type == DocumentType.DOCUMENT
    assert meta_man.year == ""
    assert meta_man.title == "Anleitung-Kaffeemaschine"
    assert not meta_man.warnings
    assert build_filename(meta_man, settings) == "Anleitung-Kaffeemaschine.pdf"

    # 3) Option deaktiviert -> kein allgemeiner Dokument-Modus
    disabled_settings = AppSettings(
        online_doi_lookup=False,
        local_llm_enabled=True,
        local_llm_extract_metadata=True,
        local_llm_general_documents=False,
    )
    meta_disabled = extract_paper_metadata(inv_pdf, disabled_settings)
    assert meta_disabled.doc_type != DocumentType.DOCUMENT


def test_thesis_and_academic_papers_are_never_downgraded_to_general_document(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("renamepaper.extractor.is_runtime_ready", lambda: True)
    monkeypatch.setattr("renamepaper.extractor.is_model_ready", lambda *_a, **_kw: True)

    thesis_pdf = tmp_path / "thesis_final.pdf"
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((50, 100), "Magnetophoretic Transport of Superparamagnetic Beads", fontsize=16)
    p.insert_text((50, 140), "Masterarbeit vorgelegt von Max Mustermann", fontsize=11)
    p.insert_text((50, 170), "Zur Erlangung des akademischen Grades Master of Science (2025)", fontsize=10)
    p.insert_text((50, 210), "Erstgutachter: Prof. Dr. A. Ehresmann", fontsize=10)
    doc.save(thesis_pdf)
    doc.close()

    captured = {}

    def fake_bad_llm(cls, front_text, **kwargs):
        captured.update(kwargs)
        # Selbst wenn das LLM fälschlich "document" zurückgäbe, blockiert der Thesis-Guard das sicher!
        return {
            "doc_type": "document",
            "date": "2025",
            "year": "2025",
            "author": "Mustermann",
            "journal": "",
            "volume": "",
            "pages": "",
            "edition": "",
            "title": "Masterarbeit-Magnetophoretic",
        }

    monkeypatch.setattr(LocalTitleLLM, "extract_metadata_from_text", classmethod(fake_bad_llm))
    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=True, local_llm_general_documents=True)
    meta = extract_paper_metadata(thesis_pdf, settings)

    assert captured.get("allow_general_document") is False
    assert meta.doc_type != DocumentType.DOCUMENT


def test_gui_document_mode_edit_settings_and_main_window(tmp_path: Path):
    _ensure_qapp()

    # 1) SettingsDialog roundtrip für local_llm_general_documents
    dlg_s = SettingsDialog(AppSettings(language="de", local_llm_general_documents=True), {})
    assert dlg_s.llm_general_docs_cb.isChecked() is True
    dlg_s.llm_general_docs_cb.setChecked(False)
    dlg_s._on_save()
    saved_s, _ = dlg_s.get_results()
    assert saved_s.local_llm_general_documents is False
    dlg_s.close()

    # 2) EditPaperDialog im Dokument-Modus blendet akademische Felder aus und zeigt Vorschau ohne Warnung
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    item = PaperItem(original_path=pdf)
    item.metadata = PaperMetadata(
        doc_type=DocumentType.DOCUMENT,
        year="",
        title="Anleitung-Kaffeemaschine",
        full_title="Anleitung-Kaffeemaschine",
        source="Qwen3.5-2B (Lokal)",
    )
    dlg_e = EditPaperDialog(item, AppSettings(language="de"))
    assert dlg_e.doc_type_combo.currentData() == DocumentType.DOCUMENT
    assert dlg_e.author_edit.isHidden() is True
    assert dlg_e.journal_container.isHidden() is True
    assert dlg_e.vol_pages_container.isHidden() is True
    assert dlg_e.edition_edit.isHidden() is True
    assert dlg_e.warning_banner.isHidden() is True
    assert dlg_e.preview_edit.text() == "Anleitung-Kaffeemaschine.pdf"

    dlg_e.year_edit.setText("2026_12")
    dlg_e.title_edit.setText("Rechnung-Röstmarket")
    assert dlg_e.preview_edit.text() == "2026_12-Rechnung-Röstmarket.pdf"
    dlg_e.close()

    # 3) MainWindow zeigt Dokument-Badge, Status Ready und trägt nichts in custom_journals ein
    store = ConfigStore(config_dir=tmp_path / "cfg")
    win = MainWindow(config_store=store)
    win.items.append(item)
    win.table.insertRow(0)
    win._on_analysis_finished(item.id, item.metadata, "Anleitung-Kaffeemaschine.pdf")
    assert item.status == RenameStatus.READY
    assert "Dokument" in item.status_message
    assert store.load_custom_journals() == {}
    win.close()


def test_db_online_ticket_and_seat_reservation_offline(tmp_path: Path):
    """DB Online-Tickets und reine Sitzplatzreservierungen werden rein offline (0 ms) erkannt."""
    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=False)

    # 1) DB Online-Ticket (wie echtes INFINICA-PDF: Buchungsdatum 20.01. darf Reisedatum 24.01. nie verdrängen!)
    ticket_pdf = tmp_path / "0NN60NK8.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Deutsche Bahn Online-Ticket"})
    p = doc.new_page(width=595, height=842)
    p.insert_text((44, 52), "CIV 1080", fontsize=8)
    p.insert_text((240, 56), "Online-Ticket", fontsize=16)
    p.insert_text((44, 80), "Fahrkarte", fontsize=10)
    p.insert_text((46, 96), "Fahrtantritt am 24.01.2026", fontsize=10)
    p.insert_text((46, 185), "Sie können Ihre Fahrkarte bis einschließlich 23.01.2026 kostenfrei stornieren.", fontsize=8)
    p.insert_text((44, 215), "Gesamtpreis 28,05 €. Gebucht am 20.01.2026 um 10:22 Uhr.", fontsize=8)
    p.insert_text((370, 285), "Auftragsnummer: 189011056831", fontsize=9)
    p.insert_text((43, 315), "Ihre Reiseverbindung und Reservierung - Einfache Fahrt am 24.01.2026", fontsize=10)
    p.insert_text((43, 330), "Halt", fontsize=8)
    p.insert_text((170, 330), "Datum", fontsize=8)
    p.insert_text((205, 330), "Zeit", fontsize=8)
    p.insert_text((249, 330), "Gleis", fontsize=8)
    p.insert_text((43, 344), "Kassel-Wilhelmshöhe", fontsize=9)
    p.insert_text((170, 344), "24.01.", fontsize=9)
    p.insert_text((205, 344), "ab 14:03", fontsize=9)
    p.insert_text((43, 355), "Dortmund Hbf", fontsize=9)
    p.insert_text((170, 355), "24.01.", fontsize=9)
    p.insert_text((205, 355), "an 16:19", fontsize=9)
    p.insert_text((43, 375), "Wichtige Nutzungshinweise:", fontsize=8)
    p.insert_text((43, 800), "Ticketcode: 0NN60NK8", fontsize=8)
    doc.save(ticket_pdf)
    doc.close()

    meta_t = extract_paper_metadata(ticket_pdf, settings)
    assert meta_t.doc_type == DocumentType.DOCUMENT
    assert meta_t.source == "DB-Ticket (Offline)"
    assert not meta_t.warnings
    assert build_filename(meta_t, settings) == "DB_2026-01-24_Kassel-Wilhelmshöhe_Dortmund Hbf.pdf"
    assert (
        build_filename(meta_t, AppSettings(use_underscores=True))
        == "DB_2026-01-24_Kassel-Wilhelmshöhe_Dortmund_Hbf.pdf"
    )

    # 2) Reine DB Sitzplatz-Reservierung -> _Sitzplatz (DE) bzw. _Seat (EN) + Live-Umschaltung per Sprachflagge
    res_pdf = tmp_path / "DR09JQYM.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Deutsche Bahn Reservierung"})
    p = doc.new_page(width=595, height=842)
    p.insert_text((44, 62), "CIV 1080", fontsize=8)
    p.insert_text((240, 68), "Reservierung", fontsize=16)
    p.insert_text((43, 98), "Ihre Reiseverbindung und Reservierung - Hinfahrt am 02.12.2025", fontsize=10)
    p.insert_text((43, 113), "Halt", fontsize=8)
    p.insert_text((170, 113), "Datum", fontsize=8)
    p.insert_text((205, 113), "Zeit", fontsize=8)
    p.insert_text((43, 127), "Hamburg Hbf", fontsize=9)
    p.insert_text((170, 127), "02.12.", fontsize=9)
    p.insert_text((205, 127), "ab 12:24", fontsize=9)
    p.insert_text((43, 138), "Kassel-Wilhelmshöhe", fontsize=9)
    p.insert_text((170, 138), "02.12.", fontsize=9)
    p.insert_text((205, 138), "an 14:35", fontsize=9)
    p.insert_text((43, 160), "Nutzungshinweise:", fontsize=8)
    p.insert_text((43, 795), "Ticketcode: DR09JQYM", fontsize=8)
    doc.save(res_pdf)
    doc.close()

    meta_r_de = extract_paper_metadata(res_pdf, AppSettings(language="de", online_doi_lookup=False, local_llm_enabled=False))
    assert meta_r_de.doc_type == DocumentType.DOCUMENT
    assert meta_r_de.source == "DB-Sitzplatzreservierung (Offline)"
    assert not meta_r_de.warnings
    assert build_filename(meta_r_de, settings) == "DB_2025-12-02_Hamburg Hbf_Kassel-Wilhelmshöhe_Sitzplatz.pdf"

    meta_r_en = extract_paper_metadata(res_pdf, AppSettings(language="en", online_doi_lookup=False, local_llm_enabled=False))
    assert build_filename(meta_r_en, AppSettings(language="en")) == "DB_2025-12-02_Hamburg Hbf_Kassel-Wilhelmshöhe_Seat.pdf"

    # Sprachwechsel in MainWindow aktualisiert Vorschau & Quelle live (_Sitzplatz <-> _Seat)
    _ensure_qapp()
    store = ConfigStore(config_dir=tmp_path / "cfg_db")
    win = MainWindow(config_store=store)
    it = PaperItem(original_path=res_pdf)
    win.items.append(it)
    win.table.insertRow(0)
    win._on_analysis_finished(it.id, meta_r_de, build_filename(meta_r_de, win.settings))
    assert it.target_filename == "DB_2025-12-02_Hamburg Hbf_Kassel-Wilhelmshöhe_Sitzplatz.pdf"
    assert "DB-Sitzplatzreservierung" in it.status_message
    win.lang_btn.click()
    assert it.target_filename == "DB_2025-12-02_Hamburg Hbf_Kassel-Wilhelmshöhe_Seat.pdf"
    assert "DB Seat Reservation" in it.status_message
    win.lang_btn.click()
    assert it.target_filename == "DB_2025-12-02_Hamburg Hbf_Kassel-Wilhelmshöhe_Sitzplatz.pdf"
    win.close()


def test_db_ticket_multileg_transfer_roundtrip_and_cancellation_guard(tmp_path: Path):
    """Umstiege nehmen Start -> Ziel; Hin-/Rückfahrt stoppt vor Rückfahrt; Storno wird nicht als Ticket fehlbenannt."""
    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=False)

    # 1) Umstieg (Kassel -> Hannover -> Hamburg) + Rückfahrt-Block auf derselben Seite
    rt_pdf = tmp_path / "roundtrip.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "Deutsche Bahn Online-Ticket"})
    p = doc.new_page(width=595, height=842)
    p.insert_text((44, 52), "CIV 1080\nOnline-Ticket\nFahrtantritt am 15.03.2026", fontsize=9)
    p.insert_text((43, 150), "Ihre Reiseverbindung und Reservierung - Hinfahrt am 15.03.2026", fontsize=10)
    p.insert_text((43, 165), "Halt", fontsize=8)
    p.insert_text((170, 165), "Datum", fontsize=8)
    p.insert_text((43, 178), "Kassel-Wilhelmshöhe", fontsize=9)
    p.insert_text((170, 178), "15.03.", fontsize=9)
    p.insert_text((43, 190), "Hannover Hbf", fontsize=9)
    p.insert_text((170, 190), "15.03.", fontsize=9)
    p.insert_text((43, 202), "Hannover Hbf", fontsize=9)
    p.insert_text((170, 202), "15.03.", fontsize=9)
    p.insert_text((43, 214), "Hamburg Hbf", fontsize=9)
    p.insert_text((170, 214), "15.03.", fontsize=9)
    p.insert_text((43, 240), "Ihre Reiseverbindung und Reservierung - Rückfahrt am 18.03.2026", fontsize=10)
    p.insert_text((43, 255), "Hamburg Hbf", fontsize=9)
    p.insert_text((43, 267), "Kassel-Wilhelmshöhe", fontsize=9)
    doc.save(rt_pdf)
    doc.close()

    meta_rt = extract_paper_metadata(rt_pdf, settings)
    assert meta_rt.doc_type == DocumentType.DOCUMENT
    assert build_filename(meta_rt, settings) == "DB_2026-03-15_Kassel-Wilhelmshöhe_Hamburg Hbf.pdf"

    # 2) Stornierungsbestätigung darf nicht als reguläres DB-Ticket benannt werden
    cancel_pdf = tmp_path / "storno.pdf"
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((50, 80), "Deutsche Bahn\nStornierungsbestätigung\nAuftragsnummer: 123456\nTicketcode: ABC123", fontsize=10)
    doc.save(cancel_pdf)
    doc.close()

    meta_c = extract_paper_metadata(cancel_pdf, settings)
    assert meta_c.source != "DB-Ticket (Offline)"
