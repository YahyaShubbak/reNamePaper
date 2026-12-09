"""Tests für Bücher (Jahr-Autor-Titel-Auflage), klassische 1960er-1980er Paper, PII->DOI und KI-Extraktion."""

from pathlib import Path
import pymupdf

from renamepaper.extractor import extract_paper_metadata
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
