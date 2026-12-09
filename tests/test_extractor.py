"""Tests für lokale PDF-Extraktion und Hybrid-Modus (Crossref + Offline-Fallback)."""

from pathlib import Path

import pymupdf

from renamepaper.config import ConfigStore
from renamepaper.extractor import extract_paper_metadata, normalize_surname
from renamepaper.formatter import build_filename
from renamepaper.models import AppSettings


def _create_elsevier_pdf(path: Path) -> None:
    doc = pymupdf.open()
    page1 = doc.new_page(width=595, height=842)
    page1.insert_text((130, 40), "Journal of Magnetism and Magnetic Materials 381 (2015) 292–296", fontsize=9)
    page1.insert_text((50, 170), "Stray fields above artificial magnetic in-plane domains", fontsize=17)
    page1.insert_text((50, 200), "F. Ahrend a,*, D. Holzinger a, M. Fohler a,b, A. Ehresmann a", fontsize=11)
    page1.insert_text((50, 230), "a Department of Physics, University of Kassel, Germany", fontsize=8)
    page1.insert_text((50, 310), "ABSTRACT", fontsize=10)
    page1.insert_text((50, 330), "The out-of-plane component of the magnetic stray field...", fontsize=9)
    page1.insert_text((50, 790), "http://dx.doi.org/10.1016/j.jmmm.2015.01.003", fontsize=8)

    page2 = doc.new_page(width=595, height=842)
    page2.insert_text((120, 40), "F. Ahrend et al. / Journal of Magnetism and Magnetic Materials 381 (2015) 292–296", fontsize=9)
    doc.save(path)
    doc.close()


def _create_aip_cover_pdf(path: Path) -> None:
    doc = pymupdf.open()
    # Seite 1: Deckblatt mit Related Articles (anderes Paper!)
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((50, 90), "RESEARCH ARTICLE | JULY 01 2013", fontsize=9)
    p1.insert_text(
        (50, 120),
        "Tailored domain wall charges by individually set in-plane",
        fontsize=15,
    )
    p1.insert_text(
        (50, 140),
        "magnetic domains for magnetic field landscape design",
        fontsize=15,
    )
    p1.insert_text((50, 165), "Dennis Holzinger; Norbert Zingsem; Iris Koch; Arno Ehresmann", fontsize=10)
    p1.insert_text((50, 195), "J. Appl. Phys. 114, 013908 (2013)", fontsize=9)
    p1.insert_text((50, 210), "https://doi.org/10.1063/1.4812576", fontsize=9)
    p1.insert_text((50, 310), "Articles You May Be Interested In", fontsize=11)
    p1.insert_text((50, 335), "Unrelated other article title", fontsize=10)
    p1.insert_text((50, 350), "Biomicrofluidics 6, 021901 (2012) doi: 10.1063/1.9999999", fontsize=9)

    # Seite 2: Artikel-Startseite
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((180, 40), "JOURNAL OF APPLIED PHYSICS 114, 013908 (2013)", fontsize=9)
    p2.insert_text((50, 85), "Tailored domain wall charges by individually set in-plane magnetic domains", fontsize=14)
    p2.insert_text((50, 105), "for magnetic field landscape design", fontsize=14)
    p2.insert_text((70, 130), "Dennis Holzinger, Norbert Zingsem, Iris Koch, and Arno Ehresmann", fontsize=10)
    p2.insert_text((50, 220), "I. INTRODUCTION", fontsize=10)
    p2.insert_text((50, 240), "Although the structure of domain walls... [http://dx.doi.org/10.1063/1.4812576]", fontsize=9)
    doc.save(path)
    doc.close()


def _create_incomplete_pdf(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 120), "Unpublished Notes on Magnetic Stray Fields", fontsize=16)
    page.insert_text((50, 150), "Max Mustermann", fontsize=11)
    page.insert_text((50, 220), "Internal draft created in 2024 without journal or volume.", fontsize=10)
    doc.save(path)
    doc.close()


def test_offline_elsevier_extraction(tmp_path: Path):
    pdf = tmp_path / "1-s2.0-S0304885315000128-main.pdf"
    _create_elsevier_pdf(pdf)

    settings = AppSettings(online_doi_lookup=False, max_title_length=70)
    meta = extract_paper_metadata(pdf, settings)

    assert meta.doi == "10.1016/j.jmmm.2015.01.003"
    assert meta.year == "2015"
    assert meta.first_author == "Ahrend"
    assert meta.journal == "J. Magn. Magn. Mater."
    assert meta.volume == "381"
    assert meta.pages == "292-296"
    assert meta.title == "Stray fields above artificial magnetic in-plane domains"
    assert not meta.warnings

    filename = build_filename(meta, settings)
    assert (
        filename
        == "2015-Ahrend-J. Magn. Magn. Mater.-381-292-296-Stray fields above artificial magnetic in-plane domains.pdf"
    )


def test_offline_aip_cover_page_ignores_related_articles(tmp_path: Path):
    pdf = tmp_path / "1.4812576.pdf"
    _create_aip_cover_pdf(pdf)

    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=False, max_title_length=70)
    meta = extract_paper_metadata(pdf, settings)

    assert meta.doi == "10.1063/1.4812576"
    assert meta.year == "2013"
    assert meta.first_author == "Holzinger"
    assert meta.journal == "J. Appl. Phys."
    assert meta.volume == "114"
    assert meta.pages == "013908"
    assert meta.title_was_shortened is True
    assert len(meta.title) <= 70
    assert not meta.warnings


def test_hybrid_crossref_lookup_uses_api_and_caches(tmp_path: Path, monkeypatch):
    pdf = tmp_path / "1-s2.0-main.pdf"
    _create_elsevier_pdf(pdf)
    store = ConfigStore(config_dir=tmp_path / "cfg")

    calls = {"count": 0}

    class FakeResp:
        status_code = 200

        def json(self):
            return {
                "message": {
                    "published-print": {"date-parts": [[2015, 5]]},
                    "author": [{"given": "F.", "family": "Ahrend"}],
                    "container-title": ["Journal of Magnetism and Magnetic Materials"],
                    "short-container-title": ["Journal of Magnetism and Magnetic Materials"],
                    "volume": "381",
                    "page": "292-296",
                    "title": ["Stray fields above artificial magnetic in-plane domains"],
                }
            }

    def fake_get(url, headers=None, timeout=None):
        calls["count"] += 1
        assert "10.1016%2Fj.jmmm.2015.01.003" in url
        return FakeResp()

    monkeypatch.setattr("renamepaper.extractor.requests.get", fake_get)

    settings = AppSettings(online_doi_lookup=True, max_title_length=70)
    meta1 = extract_paper_metadata(pdf, settings, config_store=store)
    meta2 = extract_paper_metadata(pdf, settings, config_store=store)

    assert meta1.source == "Crossref (DOI)"
    assert meta1.journal == "J. Magn. Magn. Mater."
    assert meta2.journal == "J. Magn. Magn. Mater."
    # Zweiter Aufruf kam aus dem lokalen DOI-Cache
    assert calls["count"] == 1


def test_incomplete_pdf_triggers_missing_field_warnings(tmp_path: Path):
    pdf = tmp_path / "draft.pdf"
    _create_incomplete_pdf(pdf)

    settings = AppSettings(online_doi_lookup=False)
    meta = extract_paper_metadata(pdf, settings)

    assert meta.year == "2024"
    assert meta.first_author == "Mustermann"
    assert "journal" in meta.missing_fields
    assert "volume" in meta.missing_fields
    assert "pages" in meta.missing_fields
    assert meta.has_unresolved_warnings is True


def test_herbig_abstract_and_keywords_extraction(tmp_path: Path):
    pdf = tmp_path / "1-s2.0-S1438463926000696-main.pdf"
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    p.insert_text((110, 35), "International Journal of Hygiene and Environmental Health 275 (2026) 114809", fontsize=9)
    p.insert_text((45, 130), "Do carbon dioxide, volatile organic compounds and atmospheric pressure", fontsize=14)
    p.insert_text((45, 148), "affect the cognitive performance of occupants in indoor environments?", fontsize=14)
    p.insert_text((45, 166), "Results of a large-scale experiment with simulated flights", fontsize=14)
    p.insert_text((45, 195), "Britta Herbig a,*, Florian Mayer b, Victor Norrefeldt b, Pawel Wargocki c", fontsize=10)
    p.insert_text((45, 250), "Keywords:", fontsize=9)
    p.insert_text((45, 264), "Indoor air quality", fontsize=8)
    p.insert_text((45, 276), "Carbon dioxide", fontsize=8)
    p.insert_text((45, 288), "Atmospheric pressure", fontsize=8)
    p.insert_text((45, 315), "ABSTRACT", fontsize=9)
    p.insert_text(
        (45, 330),
        "Background: Indoor air quality has been linked to cognitive impairment in previous studies.",
        fontsize=8,
    )
    p.insert_text(
        (45, 344),
        "Conclusion: Short-term exposure to CO2, TVOCs and cabin pressure showed no systematic negative effects.",
        fontsize=8,
    )
    p.insert_text((45, 420), "1. Introduction", fontsize=10)
    p.insert_text((45, 780), "https://doi.org/10.1016/j.ijheh.2026.114809", fontsize=8)
    doc.save(pdf)
    doc.close()

    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=False, max_title_length=70)
    meta = extract_paper_metadata(pdf, settings)

    assert meta.doi == "10.1016/j.ijheh.2026.114809"
    assert meta.year == "2026"
    assert meta.first_author == "Herbig"
    assert meta.journal == "Int. J. Hyg. Environ. Health"
    assert meta.volume == "275"
    assert meta.pages == "114809"
    assert "no systematic negative effects" in meta.abstract
    assert "Carbon dioxide" in meta.keywords
    assert len(meta.title) <= 70
    assert "CO2" in meta.title


def test_surname_normalization_variants():
    assert normalize_surname("F. Ahrend a,*") == "Ahrend"
    assert normalize_surname("Dennis Holzinger1,2") == "Holzinger"
    assert normalize_surname("J. van der Ziel") == "van der Ziel"
    assert normalize_surname("AHREND") == "Ahrend"
    assert normalize_surname("DeKieviet, M.") == "DeKieviet"
