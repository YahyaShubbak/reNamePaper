"""Tests für Bücher (Jahr-Autor-Titel-Auflage), klassische 1960er-1980er Paper, PII->DOI und KI-Extraktion."""

from pathlib import Path
import pymupdf

from renamepaper.config import ConfigStore
from renamepaper.extractor import (
    _is_plausible_author,
    _is_plausible_title,
    _parse_dnb_oai_dc,
    extract_fast_stage,
    extract_paper_metadata,
    is_valid_isbn,
)
from renamepaper.formatter import build_filename
from renamepaper.local_llm import LocalTitleLLM, _parse_llm_metadata_json
from renamepaper.models import AppSettings, DocumentType, PaperMetadata, normalize_edition


def test_normalize_edition_variants():
    assert normalize_edition("2") == "Auf.2"
    assert normalize_edition("2. Auflage") == "Auf.2"
    assert normalize_edition("2nd edition") == "Auf.2"
    assert normalize_edition("Third Edition") == "Auf.3"
    assert normalize_edition("Auf. 4") == "Auf.4"
    assert normalize_edition("1st edition", include_first=False) == ""
    assert normalize_edition("1", include_first=True) == "Auf.1"


def test_book_filename_format_bergmann_schaefer():
    meta = PaperMetadata(
        doc_type=DocumentType.BOOK,
        year="2003",
        first_author="Bergmann-Schaefer",
        title="Lehrbuch der Experimentalphysik 4",
        edition="Auf.2",
    )
    meta.rebuild_warnings()
    assert not meta.warnings
    assert build_filename(meta, AppSettings()) == "2003-Bergmann-Schaefer-Lehrbuch der Experimentalphysik 4-Auf.2.pdf"


def test_book_filename_without_edition():
    meta = PaperMetadata(
        doc_type=DocumentType.BOOK,
        year="1987",
        first_author="Derjaguin",
        title="Surface Forces",
        edition="",
    )
    meta.rebuild_warnings()
    assert not meta.warnings
    assert build_filename(meta, AppSettings()) == "1987-Derjaguin-Surface Forces.pdf"


def test_classic_academic_press_paper_offline_and_pii_to_doi(tmp_path: Path):
    pdf = tmp_path / "1980-Gregory.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "PII: 0021-9797(81)90018-7"})
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((50, 100), "Approximate Expressions for Retarded van der Waals Interaction", fontsize=15)
    p1.insert_text((200, 130), "JOHN GREGORY", fontsize=11)
    p1.insert_text((50, 160), "Received September 29, 1980; accepted February 16, 1981", fontsize=9)
    p1.insert_text((50, 770), "138", fontsize=9)
    p1.insert_text((50, 790), "Journal of Colloid and Interface Science, Vol. 83, No. 1, September 1981", fontsize=9)
    for idx in range(2, 8):
        p = doc.new_page(width=595, height=842)
        p.insert_text((50, 40), str(137 + idx), fontsize=9)
    p8 = doc.new_page(width=595, height=842)
    p8.insert_text((50, 40), "145", fontsize=9)
    doc.save(pdf)
    doc.close()

    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=False)
    meta = extract_paper_metadata(pdf, settings)

    assert meta.doc_type == DocumentType.PAPER
    assert meta.doi == "10.1016/0021-9797(81)90018-7"
    assert meta.year == "1981"
    assert meta.first_author == "Gregory"
    assert meta.journal == "J. Colloid Interface Sci."
    assert meta.volume == "83"
    assert meta.pages == "138-145"
    assert "PII" not in meta.title
    assert "Retarded van der Waals" in meta.title


def test_book_detection_and_local_llm_metadata_fallback(tmp_path: Path, monkeypatch):
    pdf = tmp_path / "Bergmann_Schaefer_Bd4.pdf"
    doc = pymupdf.open()
    for i in range(55):
        p = doc.new_page(width=595, height=842)
        if i == 3:
            p.insert_text((50, 120), "Bergmann-Schaefer", fontsize=16)
            p.insert_text((50, 150), "Lehrbuch der Experimentalphysik Band 4", fontsize=14)
            p.insert_text((50, 180), "2. Auflage", fontsize=11)
        elif i == 4:
            p.insert_text((50, 120), "Walter de Gruyter, Berlin 2003", fontsize=10)
            p.insert_text((50, 140), "ISBN 978-3-11-016800-6", fontsize=10)
            p.insert_text((50, 160), "© 2003 Walter de Gruyter GmbH", fontsize=10)
    doc.save(pdf)
    doc.close()

    # Simuliere lokalen Qwen3.5-2B KI-Extraktions-Fallback
    monkeypatch.setattr("renamepaper.extractor.is_runtime_ready", lambda: True)
    monkeypatch.setattr("renamepaper.extractor.is_model_ready", lambda _p="": True)
    monkeypatch.setattr(
        LocalTitleLLM,
        "extract_metadata_from_text",
        classmethod(
            lambda cls, *a, **kw: {
                "doc_type": "book",
                "year": "2003",
                "author": "Bergmann-Schaefer",
                "journal": "",
                "volume": "",
                "pages": "",
                "edition": "2",
                "title": "Lehrbuch der Experimentalphysik 4",
            }
        ),
    )

    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=True, local_llm_extract_metadata=True)
    meta = extract_paper_metadata(pdf, settings)

    assert meta.doc_type == DocumentType.BOOK
    assert meta.language == "de"
    assert meta.year == "2003"
    assert meta.first_author == "Bergmann-Schaefer"
    assert meta.edition == "Auf.2"
    assert not meta.warnings
    assert build_filename(meta, settings) == "2003-Bergmann-Schaefer-Lehrbuch der Experimentalphysik 4-Auf.2.pdf"


def test_parse_llm_metadata_json_strips_think_and_markdown():
    raw = '<think>checking...</think>\n```json\n{"doc_type":"book","year":"1996","author":"Stumm-Morgan","journal":"","volume":"","pages":"","edition":"3","title":"Aquatic Chemistry"}\n```'
    parsed = _parse_llm_metadata_json(raw)
    assert parsed is not None
    assert parsed["doc_type"] == "book"
    assert parsed["year"] == "1996"
    assert parsed["author"] == "Stumm-Morgan"
    assert parsed["edition"] == "3"
    assert parsed["title"] == "Aquatic Chemistry"


def test_isbn_checksum_validation_and_garbage_filters():
    assert is_valid_isbn("978-3-527-34165-8") is True
    assert is_valid_isbn("0815511531") is True
    assert is_valid_isbn("364222976X") is True
    # OCR-Zahlendreher werden durch die Prüfziffer abgefangen
    assert is_valid_isbn("978-3-527-34165-9") is False
    assert is_valid_isbn("0815511532") is False

    # Autoren-Plausibilitätsfilter
    assert _is_plausible_author("48=8ab@0b@") is False
    assert _is_plausible_author("in") is False
    assert _is_plausible_author("Principles") is False
    assert _is_plausible_author("Administrator") is False
    assert _is_plausible_author("ebrary") is False
    assert _is_plausible_author("Wiley-VCH") is False
    assert _is_plausible_author("Butt-Kappl") is True
    assert _is_plausible_author("van der Ziel") is True
    assert _is_plausible_author("Schuegraf") is True
    assert _is_plausible_author("Seshan") is True
    assert _is_plausible_author("Timm") is True

    # Titel-Plausibilitätsfilter (fängt OCR-Verlagslogos wie "WI LEY•VCH" ab)
    assert _is_plausible_title("WI LEY•VCH") is False
    assert _is_plausible_title("WI LEY-VCH") is False
    assert _is_plausible_title("Fundamental Constants") is False
    assert _is_plausible_title("~~ ~~ ~ Fg ee, bad tJ = a4 oa") is False
    assert _is_plausible_title("Surface and Interfacial Forces") is True
    assert _is_plausible_title("Magnetism") is True


def test_dnb_oai_dc_parser_blocks_dtd_and_extracts_two_authors():
    malicious = '<!DOCTYPE foo [<!ENTITY xxe "bad">]><dc:title>&xxe;</dc:title>'
    assert _parse_dnb_oai_dc(malicious, "9783527341658") is None

    valid_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <searchRetrieveResponse xmlns:dc="http://purl.org/dc/elements/1.1/">
      <record>
        <dc:title>Surface and interfacial forces / Hans-Jürgen Butt and Michael Kappl</dc:title>
        <dc:creator>Butt, Hans-Jürgen [Verfasser]</dc:creator>
        <dc:creator>Kappl, Michael [Verfasser]</dc:creator>
        <dc:date>2018</dc:date>
      </record>
    </searchRetrieveResponse>"""
    parsed = _parse_dnb_oai_dc(valid_xml, "9783527341658")
    assert parsed is not None
    assert parsed["year"] == "2018"
    assert parsed["first_author"] == "Butt-Kappl"
    assert parsed["full_title"] == "Surface and interfacial forces"
    assert parsed["source"] == "DNB (ISBN)"


def test_isbn_cascade_uses_dnb_and_openlibrary_with_cache_and_skips_ai(tmp_path: Path, monkeypatch):
    store = ConfigStore(config_dir=tmp_path / "cfg")

    # 1) DACH-Buch mit gescanntem Verlagslogo auf S. 1 (wie Butt 2018)
    butt_pdf = tmp_path / "butt.pdf"
    doc = pymupdf.open()
    for i in range(52):
        p = doc.new_page(width=595, height=842)
        if i == 0:
            p.insert_text((50, 80), "WI LEY•VCH", fontsize=22)
            p.insert_text((50, 120), "Hans-Jurgen Butt and ~11chael Kappl", fontsize=12)
        elif i == 2:
            p.insert_text((50, 120), "Surface and Interfacial Forces", fontsize=18)
            p.insert_text((50, 160), "Second Edition", fontsize=12)
        elif i == 3:
            p.insert_text((50, 120), "Print ISBN: 978-3-527-34165-8\nePDF ISBN: 978-3-527-80434-4", fontsize=10)
            p.insert_text((50, 160), "© 2018 Wiley-VCH Verlag GmbH", fontsize=10)
    doc.save(butt_pdf)
    doc.close()

    # 2) Internationales Buch mit kaputtem PDF-Info-Autor (wie Seshan 2012)
    seshan_pdf = tmp_path / "seshan.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"author": " 4<8=8AB@0B>@"})
    for i in range(52):
        p = doc.new_page(width=595, height=842)
        if i == 0:
            p.insert_text((50, 120), "Handbook of Thin Film Deposition", fontsize=18)
            p.insert_text((50, 150), "Third Edition", fontsize=12)
            p.insert_text((50, 180), "Edited by Krishna Seshan", fontsize=11)
        elif i == 1:
            p.insert_text((50, 120), "ISBN: 978-1-4377-7873-1\nCopyright 2012 Elsevier Inc.", fontsize=10)
    doc.save(seshan_pdf)
    doc.close()

    calls = {"dnb": 0, "ol": 0, "ai": 0}

    class FakeResp:
        headers: dict[str, str] = {}

        def iter_content(self, _size):
            return iter(())

        def __init__(self, status_code=200, text="", json_data=None):
            self.status_code = status_code
            self.text = text
            self._json = json_data or {}

        def json(self):
            return self._json

    def fake_get(url, params=None, headers=None, timeout=None, **_kw):
        if "services.dnb.de" in url:
            calls["dnb"] += 1
            return FakeResp(
                200,
                text=(
                    '<resp xmlns:dc="http://purl.org/dc/elements/1.1/">'
                    "<dc:title>Surface and interfacial forces / Hans-Jürgen Butt and Michael Kappl</dc:title>"
                    "<dc:creator>Butt, Hans-Jürgen [Verfasser]</dc:creator>"
                    "<dc:creator>Kappl, Michael [Verfasser]</dc:creator>"
                    "<dc:date>2018</dc:date></resp>"
                ),
            )
        if "openlibrary.org" in url:
            calls["ol"] += 1
            return FakeResp(
                200,
                json_data={
                    "ISBN:9781437778731": {
                        "title": "Handbook of Thin Film Deposition",
                        "authors": [{"name": "Krishna Seshan"}],
                        "publish_date": "2012",
                    }
                },
            )
        return FakeResp(404)

    monkeypatch.setattr("renamepaper.extractor.requests.get", fake_get)
    monkeypatch.setattr("renamepaper.extractor.is_runtime_ready", lambda: True)
    monkeypatch.setattr("renamepaper.extractor.is_model_ready", lambda _p="": True)
    monkeypatch.setattr(
        LocalTitleLLM,
        "extract_metadata_from_text",
        classmethod(lambda cls, *a, **kw: (calls.__setitem__("ai", calls["ai"] + 1) or {})),
    )

    settings = AppSettings(online_doi_lookup=True, local_llm_enabled=True, local_llm_extract_metadata=True)
    m_butt = extract_paper_metadata(butt_pdf, settings, config_store=store)
    m_butt_cached = extract_paper_metadata(butt_pdf, settings, config_store=store)
    m_seshan = extract_paper_metadata(seshan_pdf, settings, config_store=store)

    assert m_butt.source == "DNB (ISBN)"
    assert m_butt.language == "en"
    assert m_butt.first_author == "Butt-Kappl"
    assert m_butt.edition == "Auf.2"
    assert build_filename(m_butt, settings) == "2018-Butt-Kappl-Surface and interfacial forces-Ed.2.pdf"
    assert m_butt_cached.first_author == "Butt-Kappl"
    assert calls["dnb"] == 1  # Zweiter Aufruf kam aus dem Cache

    assert m_seshan.source == "Open Library (ISBN)"
    assert m_seshan.language == "en"
    assert m_seshan.first_author == "Seshan"
    assert m_seshan.edition == "Auf.3"
    assert build_filename(m_seshan, settings) == "2012-Seshan-Handbook of Thin Film Deposition-Ed.3.pdf"
    assert calls["ol"] == 1
    assert calls["ai"] == 0  # Kein einziger KI-Aufruf nötig!


def test_book_edited_by_and_lecture_notes_offline_and_ai_override(tmp_path: Path, monkeypatch):
    # 1) Offline-Handbuch mit Untertitel "Principles, Methods..." und "Edited by Klaus K. Schuegraf"
    schuegraf_pdf = tmp_path / "schuegraf.pdf"
    doc = pymupdf.open()
    for i in range(55):
        p = doc.new_page(width=595, height=842)
        if i == 0:
            p.insert_text((50, 100), "HANDBOOK OF THIN-FILM DEPOSITION PROCESSES", fontsize=16)
            p.insert_text((50, 130), "Principles, Methods, Equipment and Applications", fontsize=12)
            p.insert_text((50, 160), "Edited by Klaus K. Schuegraf", fontsize=11)
            p.insert_text((50, 200), "NOYES PUBLICATIONS", fontsize=10)
        elif i == 1:
            p.insert_text((50, 100), "Copyright © 1988 by Noyes Publications", fontsize=10)
    doc.save(schuegraf_pdf)
    doc.close()

    offline_settings = AppSettings(online_doi_lookup=False, local_llm_enabled=False)
    m_schue = extract_paper_metadata(schuegraf_pdf, offline_settings)
    assert m_schue.doc_type == DocumentType.BOOK
    assert m_schue.year == "1988"
    assert m_schue.first_author == "Schuegraf"  # Nicht "Principles"!

    # 2) Vorlesungsskript ohne ISBN (wie Magnetism Theory.pdf) -> KI überspringt TOC und korrigiert Buchfelder
    notes_pdf = tmp_path / "magnetism_theory.pdf"
    doc = pymupdf.open()
    for i in range(60):
        p = doc.new_page(width=595, height=842)
        if i == 0:
            p.insert_text((50, 100), "Theory of Magnetism", fontsize=18)
            p.insert_text((50, 130), "International Max Planck Research School for Dynamical Processes in", fontsize=11)
            p.insert_text((50, 148), "Atoms, Molecules and Solids", fontsize=11)
            p.insert_text((50, 185), "Carsten Timm", fontsize=12)
            p.insert_text((50, 210), "April 1, 2010", fontsize=10)
        elif i == 1:
            p.insert_text(
                (50, 80),
                "Contents\n1.1 Intro ........ 3\n1.2 Spin ........ 4\n2.1 Atoms ........ 8\n2.2 Shells ........ 12\n",
                fontsize=9,
            )
    doc.save(notes_pdf)
    doc.close()

    # Offline darf NICHT "in" als Autor herauskommen
    fast = extract_fast_stage(notes_pdf, offline_settings)
    assert fast.metadata.first_author != "in"

    # Mit lokaler KI wird das Inhaltsverzeichnis übersprungen und sauber extrahiert
    captured_front = {}
    monkeypatch.setattr("renamepaper.extractor.is_runtime_ready", lambda: True)
    monkeypatch.setattr("renamepaper.extractor.is_model_ready", lambda _p="": True)

    def fake_extract(cls, front_text, **kwargs):
        captured_front["text"] = front_text
        return {
            "doc_type": "book",
            "year": "2010",
            "author": "Timm",
            "journal": "",
            "volume": "",
            "pages": "",
            "edition": "",
            "title": "Theory of Magnetism",
        }

    monkeypatch.setattr(LocalTitleLLM, "extract_metadata_from_text", classmethod(fake_extract))
    ai_settings = AppSettings(online_doi_lookup=False, local_llm_enabled=True, local_llm_extract_metadata=True)
    m_notes = extract_paper_metadata(notes_pdf, ai_settings)

    assert "Carsten Timm" in captured_front["text"]
    assert "1.2 Spin" not in captured_front["text"]  # TOC übersprungen
    assert m_notes.year == "2010"
    assert m_notes.first_author == "Timm"
    assert m_notes.title == "Theory of Magnetism"
    assert build_filename(m_notes, ai_settings) == "2010-Timm-Theory of Magnetism.pdf"


def test_scanned_pdf_without_text_layer_warns_cleanly_and_skips_ai(tmp_path: Path, monkeypatch):
    scan_pdf = tmp_path / "pure_image_scan.pdf"
    doc = pymupdf.open()
    for _ in range(60):
        doc.new_page(width=595, height=842)
    doc.save(scan_pdf)
    doc.close()

    monkeypatch.setattr("renamepaper.extractor.is_runtime_ready", lambda: True)
    monkeypatch.setattr("renamepaper.extractor.is_model_ready", lambda _p="": True)

    fast = extract_fast_stage(
        scan_pdf,
        AppSettings(online_doi_lookup=False, local_llm_enabled=True, local_llm_extract_metadata=True),
    )
    assert fast.metadata.no_text_layer is True
    assert fast.needs_ai_metadata is False
    assert any("OCR" in w for w in fast.metadata.warnings)
