"""Tests für lokale PDF-Extraktion und Hybrid-Modus (Crossref + Offline-Fallback)."""

from pathlib import Path

import pymupdf

from renamepaper.config import ConfigStore
from renamepaper.extractor import (
    _parse_arxiv_atom_xml,
    extract_paper_metadata,
    format_arxiv_article_id,
    normalize_surname,
)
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

    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=False, max_title_length=70)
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
        headers: dict[str, str] = {}

        def iter_content(self, _size):
            return iter(())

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

    def fake_get(url, headers=None, timeout=None, **_kw):
        calls["count"] += 1
        assert "10.1016%2Fj.jmmm.2015.01.003" in url
        return FakeResp()

    monkeypatch.setattr("renamepaper.extractor.requests.get", fake_get)

    settings = AppSettings(online_doi_lookup=True, local_llm_enabled=False, max_title_length=70)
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

    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=False)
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


def test_arxiv_classic_and_new_ids_option_b_api_and_no_volume_warning(tmp_path: Path, monkeypatch):
    # 1) Kompakte Artikel-IDs
    assert format_arxiv_article_id("cond-mat/0110442v1") == "0110442"
    assert format_arxiv_article_id("2401.12345v2") == "2401.12345"

    # DTD-Schutz beim arXiv-XML-Parser
    assert _parse_arxiv_atom_xml('<!DOCTYPE a [<!ENTITY x "1">]><feed/>', "2401.12345") is None

    # 2) Klassisches arXiv-PDF (wie 0110442v1.pdf) mit Randstempel als PDF-Titel und 16 Seiten
    pdf = tmp_path / "0110442v1.pdf"
    doc = pymupdf.open()
    doc.set_metadata({"title": "arXiv:cond-mat/0110442v1  [cond-mat.stat-mech]  21 Oct 2001"})
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((30, 110), "arXiv:cond-mat/0110442v1  [cond-mat.stat-mech]  21 Oct 2001", fontsize=18)
    p1.insert_text((50, 180), "Kineti Equations for Di usion", fontsize=10)
    p1.insert_text((50, 210), "D. Reguera and J. M. Rubi", fontsize=10)
    p1.insert_text((280, 780), "1", fontsize=9)
    for idx in range(2, 17):
        p = doc.new_page(width=595, height=842)
        p.insert_text((280, 780), str(idx), fontsize=9)
    doc.save(pdf)
    doc.close()

    store = ConfigStore(config_dir=tmp_path / "cfg")
    calls = {"arxiv": 0, "crossref": 0}

    atom_xml = """<?xml version='1.0' encoding='UTF-8'?>
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
      <entry>
        <id>http://arxiv.org/abs/cond-mat/0110442v1</id>
        <title>Kinetic Equations for Diffusion in the Presence of Entropic Barriers</title>
        <published>2001-10-21T17:50:11Z</published>
        <summary>We derive the general kinetic equation in the presence of entropic barriers.</summary>
        <author><name>D. Reguera</name></author>
        <author><name>J. M. Rubí</name></author>
        <arxiv:doi>10.1103/PhysRevE.64.061106</arxiv:doi>
      </entry>
    </feed>"""

    class FakeResp:
        headers: dict[str, str] = {}

        def iter_content(self, _size):
            return iter(())

        status_code = 200
        text = atom_xml

    def fake_get(url, params=None, headers=None, timeout=None, **_kw):
        if "export.arxiv.org" in url:
            calls["arxiv"] += 1
            assert params["id_list"] == "cond-mat/0110442v1"
            return FakeResp()
        calls["crossref"] += 1
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr("renamepaper.extractor.requests.get", fake_get)

    settings = AppSettings(online_doi_lookup=True, local_llm_enabled=False, max_title_length=80)
    meta1 = extract_paper_metadata(pdf, settings, config_store=store)
    meta2 = extract_paper_metadata(pdf, settings, config_store=store)

    # Option B: Immer als arXiv ohne Volume und ohne Volume-Warnung!
    assert meta1.source == "arXiv (API)"
    assert meta1.year == "2001"
    assert meta1.first_author == "Reguera"
    assert meta1.journal == "arXiv"
    assert meta1.volume == ""
    assert meta1.pages == "0110442"
    assert meta1.full_title == "Kinetic Equations for Diffusion in the Presence of Entropic Barriers"
    assert "entropic barriers" in meta1.abstract
    assert not meta1.warnings
    assert not meta1.missing_fields
    assert (
        build_filename(meta1, settings)
        == "2001-Reguera-arXiv-0110442-Kinetic Equations for Diffusion in the Presence of Entropic Barriers.pdf"
    )
    assert meta2.full_title == meta1.full_title
    assert calls["arxiv"] == 1  # Zweiter Aufruf aus lokalem Cache
    assert calls["crossref"] == 0

    # 3) Offline-Check: arXiv-Stempel darf NIEMALS als Titel akzeptiert werden und arXiv hat keine Volume-Warnung
    offline_meta = extract_paper_metadata(pdf, AppSettings(online_doi_lookup=False, local_llm_enabled=False))
    assert offline_meta.journal == "arXiv"
    assert offline_meta.pages == "0110442"
    assert "arXiv:" not in offline_meta.title
    assert "volume" not in offline_meta.missing_fields


def test_long_review_paper_with_aip_cover_and_pua_icons(tmp_path: Path, monkeypatch):
    """Ein 60+ Seiten langes AIP-Review-Paper darf nicht als Buch geblockt werden oder PUA-Icons als Titel übernehmen."""
    pdf = tmp_path / "231_1_online.pdf"
    doc = pymupdf.open()
    # Seite 1: AIP-Cover mit PUA-Icon-Glyph (\ue929) + "View Online" in großer Schrift
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((440, 200), "\ue929 Online", fontsize=26)
    p1.insert_text((130, 80), "RESEARCH ARTICLE | APRIL 24 2002", fontsize=9)
    p1.insert_text((130, 105), "Thermodynamic Quantities for the Ionization Reactions of Buffers", fontsize=14)
    p1.insert_text((130, 130), "Robert N. Goldberg; Nand Kishore; Rebecca M. Lennen", fontsize=10)
    p1.insert_text((130, 165), "J. Phys. Chem. Ref. Data 31, 231–370 (2002)", fontsize=9)
    p1.insert_text((130, 180), "https://doi.org/10.1063/1.1416902", fontsize=9)
    # CrossMark-Hyperlink mit Query-Parametern (&domain=pdf&date_stamp=...) darf DOI nicht verunreinigen
    p1.insert_link(
        {
            "kind": pymupdf.LINK_URI,
            "from": pymupdf.Rect(100, 170, 300, 190),
            "uri": "https://crossmark.crossref.org/dialog/?doi=10.1063/1.1416902&domain=pdf&date_stamp=2002-04-24",
        }
    )
    p1.insert_text((130, 290), "Articles You May Be Interested In", fontsize=11)
    # Seite 2: Echte Artikel-Startseite
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((50, 60), "Thermodynamic Quantities for the Ionization Reactions of Buffers", fontsize=15)
    p2.insert_text((120, 95), "Robert N. Goldberg, Nand Kishore, and Rebecca M. Lennen", fontsize=10)
    # Weitere Seiten bis >= 60 (Review-Paper!)
    for _ in range(58):
        doc.new_page(width=595, height=842)
    doc.save(pdf)
    doc.close()

    # 1) Offline: Seite 2 wird sauber als Artikel-Startseite genommen, kein "Online ▯"!
    offline = extract_paper_metadata(pdf, AppSettings(online_doi_lookup=False, local_llm_enabled=False))
    assert offline.doc_type.value == "paper"
    assert offline.year == "2002"
    assert offline.first_author == "Goldberg"
    assert offline.journal == "J. Phys. Chem. Ref. Data"
    assert offline.volume == "31"
    assert offline.pages == "231-370"
    assert "\ue929" not in offline.title
    assert "Thermodynamic Quantities" in offline.title
    assert "\ue929" not in build_filename(offline, AppSettings())

    # 2) Online: Crossref-Treffer für das 60-Seiten-Review-Paper wird NICHT verworfen!
    class FakeResp:
        headers: dict[str, str] = {}

        def iter_content(self, _size):
            return iter(())

        status_code = 200

        def json(self):
            return {
                "message": {
                    "type": "journal-article",
                    "published-print": {"date-parts": [[2002, 6]]},
                    "author": [{"given": "Robert N.", "family": "Goldberg"}],
                    "container-title": ["Journal of Physical and Chemical Reference Data"],
                    "short-container-title": ["J. Phys. Chem. Ref. Data"],
                    "volume": "31",
                    "page": "231-370",
                    "title": ["Thermodynamic Quantities for the Ionization Reactions of Buffers"],
                }
            }

    seen_urls: list[str] = []

    def fake_get(url, *a, **kw):
        seen_urls.append(url)
        return FakeResp()

    monkeypatch.setattr("renamepaper.extractor.requests.get", fake_get)
    online = extract_paper_metadata(pdf, AppSettings(online_doi_lookup=True, local_llm_enabled=False))
    assert online.doi == "10.1063/1.1416902"
    assert seen_urls == ["https://api.crossref.org/works/10.1063%2F1.1416902"]
    assert online.source == "Crossref (DOI)"
    assert online.doc_type.value == "paper"
    assert (
        build_filename(online, AppSettings())
        == "2002-Goldberg-J. Phys. Chem. Ref. Data-31-231-370-Thermodynamic Quantities for the Ionization Reactions of Buffers.pdf"
    )


def test_supplemental_info_detection_sibling_pairing_and_unpaired_guard(tmp_path: Path, monkeypatch):
    """Prüft SI-Erkennung, automatische Ordner-Kopplung (Dateiname & Inhalt) sowie Schutz vor Template-Müll."""
    from renamepaper.extractor import is_si_filename

    # 1) Dateinamen-Erkennung schützt Chemie-Elemente ("of Si", "on Sm")
    assert is_si_filename("2013-Li-RSC-13-4400-Beads_supl.pdf") is True
    assert is_si_filename("2013-Li-Lab Chip-13-4400-Beads_SI.pdf") is True
    assert is_si_filename("1-s2.0-S1438463926000696-mmc1.pdf") is True
    assert is_si_filename("2020-Mueller-APL-116-012401-Growth of Si.pdf") is False
    assert is_si_filename("2020-Mueller-APL-116-012401-Thin films on Sm.pdf") is False

    def _make_main_pdf(path: Path) -> None:
        doc = pymupdf.open()
        p = doc.new_page(width=595, height=842)
        p.insert_text((50, 60), "Lab on a Chip  PAPER  DOI: 10.1039/c3lc50816a", fontsize=10)
        p.insert_text((50, 100), "Flow enhanced non-linear magnetophoretic separation of beads", fontsize=15)
        p.insert_text((50, 125), "Peng Li, Devrim Kilinc, Ying-Fen Ran and Gil U. Lee", fontsize=10)
        p.insert_text(
            (50, 160),
            "Introduction\nSuperparamagnetic Dynabeads magnetization velocity in magnetophoretic microfluidic chambers "
            "using fluorescent microspheres and hydrochloric oxidation.",
            fontsize=10,
        )
        p.insert_text((50, 740), "Electronic supplementary information (ESI) available. See DOI: 10.1039/c3lc50816a", fontsize=8)
        p.insert_text((50, 770), "Lab Chip, 2013, 13, 4400-4408", fontsize=9)
        doc.save(path)
        doc.close()

    def _make_rsc_si_pdf(path: Path) -> None:
        doc = pymupdf.open()
        doc.set_metadata({"title": "RSC Article Template (Version 3.2)", "author": "peng"})
        p = doc.new_page(width=595, height=842)
        p.insert_text((50, 50), "Electronic Supplementary Material (ESI) for Lab on a Chip", fontsize=10)
        p.insert_text((50, 65), "This journal is © The Royal Society of Chemistry 2013", fontsize=10)
        p.insert_text((50, 100), "Supplementary Information", fontsize=12)
        p.insert_text(
            (50, 130),
            "S1. Synthesis of low magnetization beads.\nDynabeads magnetization velocity in magnetophoretic microfluidic "
            "chambers with fluorescent microspheres and hydrochloric oxidation.",
            fontsize=10,
        )
        doc.save(path)
        doc.close()

    class FakeResp:
        headers: dict[str, str] = {}

        def iter_content(self, _size):
            return iter(())

        status_code = 200

        def json(self):
            return {
                "message": {
                    "type": "journal-article",
                    "published-print": {"date-parts": [[2013, 10]]},
                    "author": [{"given": "Peng", "family": "Li"}],
                    "container-title": ["Lab on a Chip"],
                    "short-container-title": ["Lab Chip"],
                    "volume": "13",
                    "page": "4400-4408",
                    "title": ["Flow enhanced non-linear magnetophoretic separation of beads"],
                }
            }

    monkeypatch.setattr("renamepaper.extractor.requests.get", lambda *a, **kw: FakeResp())
    settings = AppSettings(online_doi_lookup=True, local_llm_enabled=False, si_suffix="_SI")

    # 2) Dateinamen-Kopplung im selben Ordner (Hauptpaper mit Fußnote "ESI available" bleibt normales Paper!)
    dir_a = tmp_path / "pair_name"
    dir_a.mkdir()
    main_a = dir_a / "2013-Li-RSC-13-4400-Beads.pdf"
    si_a = dir_a / "2013-Li-RSC-13-4400-Beads_supl.pdf"
    _make_main_pdf(main_a)
    _make_rsc_si_pdf(si_a)

    meta_main = extract_paper_metadata(main_a, settings)
    meta_si = extract_paper_metadata(si_a, settings)
    assert meta_main.is_supplemental is False
    assert meta_si.is_supplemental is True
    assert Path(meta_si.paired_main_path).resolve() == main_a.resolve()
    assert not meta_si.warnings
    assert build_filename(meta_main, settings) == "2013-Li-Lab Chip-13-4400-4408-Flow enhanced non-linear magnetophoretic separation of beads.pdf"
    assert build_filename(meta_si, settings) == "2013-Li-Lab Chip-13-4400-4408-Flow enhanced non-linear magnetophoretic separation of beads_SI.pdf"

    # 3) Inhalts-Kopplung bei völlig abweichenden Dateinamen im selben Ordner
    dir_b = tmp_path / "pair_content"
    dir_b.mkdir()
    main_b = dir_b / "article_orig.pdf"
    si_b = dir_b / "download_99.pdf"
    _make_main_pdf(main_b)
    _make_rsc_si_pdf(si_b)

    meta_si_b = extract_paper_metadata(si_b, settings)
    assert meta_si_b.is_supplemental is True
    assert Path(meta_si_b.paired_main_path).resolve() == main_b.resolve()
    assert build_filename(meta_si_b, settings).endswith("_SI.pdf")

    # 4) Ungekoppelte SI-PDF allein im leeren Ordner: kein Template-Titel / kein "Information" / kein "peng"
    dir_c = tmp_path / "unpaired"
    dir_c.mkdir()
    si_c = dir_c / "alone_supl.pdf"
    _make_rsc_si_pdf(si_c)

    meta_si_c = extract_paper_metadata(si_c, settings)
    assert meta_si_c.is_supplemental is True
    assert meta_si_c.paired_main_path == ""
    assert meta_si_c.first_author == ""
    assert "Template" not in meta_si_c.title
    assert "Royal Society" not in meta_si_c.title
    assert meta_si_c.journal == "Lab Chip"
    assert "first_author" in meta_si_c.missing_fields
    assert "title" in meta_si_c.missing_fields
