"""Tests für Dateinamen-Formatierung und Windows-Sanitization."""

from pathlib import Path

from renamepaper.formatter import (
    build_filename,
    detect_document_language,
    format_pages,
    format_pattern_summary,
    sanitize_filename,
)
from renamepaper.models import AppSettings, DocumentType, PaperMetadata


def test_format_standard_elsevier_paper():
    meta = PaperMetadata(
        year="2015",
        first_author="Ahrend",
        journal="J. Magn. Magn. Mater.",
        volume="381",
        pages="292–296",
        title="Stray fields above artificial magnetic in-plane domains",
    )
    name = build_filename(meta, AppSettings())
    assert (
        name
        == "2015-Ahrend-J. Magn. Magn. Mater.-381-292-296-Stray fields above artificial magnetic in-plane domains.pdf"
    )


def test_format_missing_fields_omitted_without_double_dashes():
    meta = PaperMetadata(
        year="2024",
        first_author="Müller",
        journal="arXiv",
        volume="",
        pages="",
        title="Magnetic domain walls in thin films",
    )
    name = build_filename(meta, AppSettings())
    assert name == "2024-Müller-arXiv-Magnetic domain walls in thin films.pdf"
    assert "--" not in name


def test_format_sanitizes_windows_forbidden_chars():
    meta = PaperMetadata(
        year="2020",
        first_author="Doe",
        journal="J. Phys.: Condens. Matter",
        volume="32",
        pages="10/11",
        title='Magnetism: A "new" look? <test> *yes*',
    )
    name = build_filename(meta, AppSettings())
    for bad in '<>:"/\\|?*':
        assert bad not in name
    assert name.endswith(".pdf")


def test_format_underscores_option():
    meta = PaperMetadata(
        year="2013",
        first_author="Holzinger",
        journal="J. Appl. Phys.",
        volume="114",
        pages="013908",
        title="Tailored domain wall charges",
    )
    settings = AppSettings(use_underscores=True)
    name = build_filename(meta, settings)
    assert name == "2013-Holzinger-J._Appl._Phys.-114-013908-Tailored_domain_wall_charges.pdf"


def test_format_respects_windows_max_path(monkeypatch):
    monkeypatch.setattr("renamepaper.formatter.sys.platform", "win32")
    meta = PaperMetadata(
        year="2025",
        first_author="Ahrend",
        journal="J. Magn. Magn. Mater.",
        volume="500",
        pages="100-115",
        title="A very long scientific paper title that should be trimmed for very deep folders",
    )
    deep_dir = Path("C:/" + "/".join(["very_long_folder_name"] * 8))
    name = build_filename(meta, AppSettings(), parent_dir=deep_dir)
    assert len(str(deep_dir)) + 1 + len(name) <= 245
    assert name.endswith(".pdf")


def test_custom_filename_override():
    meta = PaperMetadata(custom_filename="2020-Custom-Name")
    assert build_filename(meta, AppSettings()) == "2020-Custom-Name.pdf"
    assert sanitize_filename("CON") == "CON_paper.pdf"


def test_pages_format_full_vs_first_page():
    assert format_pages("16525-16528", "full") == "16525-16528"
    assert format_pages("16525-16528", "first") == "16525"
    assert format_pages("292–296", "first") == "292"
    assert format_pages("S12 - S18", "first") == "S12"
    assert format_pages("153504", "first") == "153504"

    meta = PaperMetadata(
        year="2021",
        first_author="Ahrend",
        journal="J. Appl. Phys.",
        volume="129",
        pages="16525-16528",
        title="Stray fields",
    )
    assert build_filename(meta, AppSettings(pages_format="full")) == "2021-Ahrend-J. Appl. Phys.-129-16525-16528-Stray fields.pdf"
    assert build_filename(meta, AppSettings(pages_format="first")) == "2021-Ahrend-J. Appl. Phys.-129-16525-Stray fields.pdf"


def test_personalization_separator_order_dots_and_field_toggles():
    meta = PaperMetadata(
        year="2021",
        first_author="Ahrend",
        journal="J. Appl. Phys.",
        volume="129",
        pages="16525-16528",
        title="Stray fields",
    )
    settings = AppSettings(
        field_order="author_first",
        field_separator="_",
        pages_format="first",
        journal_strip_dots=True,
        include_volume=False,
    )
    assert build_filename(meta, settings) == "Ahrend_2021_J Appl Phys_16525_Stray fields.pdf"
    # Deaktiviertes Feld (volume) löst keine Warnung aus
    meta.volume = ""
    meta.rebuild_warnings(settings=settings)
    assert "volume" not in meta.missing_fields
    assert not meta.warnings

    # Reihenfolge Titel vor Journal + Leerzeichen-Bindestrich (ohne doppelten Punkt vor .pdf)
    s2 = AppSettings(field_order="title_before_journal", field_separator=" - ", include_pages=False)
    assert build_filename(meta, s2) == "2021 - Ahrend - Stray fields - J. Appl. Phys.pdf"
    assert "Seite" not in format_pattern_summary(s2, "de")

    # Beliebige benutzerdefinierte Feldreihenfolge (per Drag-&-Drop-Kacheln gespeichert)
    meta.volume = "129"
    s3 = AppSettings(
        field_order="year,volume,journal,first_author,pages,title",
        pages_format="first",
    )
    assert build_filename(meta, s3) == "2021-129-J. Appl. Phys.-Ahrend-16525-Stray fields.pdf"
    assert format_pattern_summary(s3, "en").startswith("Paper: Year-Vol-Journal-Author-Page-Title")

    # Bücher übernehmen die relative Reihenfolge von Jahr / Autor / Titel aus der benutzerdefinierten Reihenfolge
    book = PaperMetadata(
        doc_type=DocumentType.BOOK,
        year="2003",
        first_author="Bergmann-Schaefer",
        title="Experimentalphysik 4",
        edition="Auf.2",
        language="de",
    )
    s_book_custom = AppSettings(field_order="first_author,title,year,journal,volume,pages")
    assert build_filename(book, s_book_custom) == "Bergmann-Schaefer-Experimentalphysik 4-2003-Auf.2.pdf"


def test_book_edition_format_personalizations():
    book = PaperMetadata(
        doc_type=DocumentType.BOOK,
        year="2003",
        first_author="Bergmann-Schaefer",
        title="Lehrbuch der Experimentalphysik 4",
        edition="Auf.2",
    )
    assert build_filename(book, AppSettings(edition_format="Auf.")) == "2003-Bergmann-Schaefer-Lehrbuch der Experimentalphysik 4-Auf.2.pdf"
    assert build_filename(book, AppSettings(edition_format="Aufl.")) == "2003-Bergmann-Schaefer-Lehrbuch der Experimentalphysik 4-Aufl.2.pdf"
    assert build_filename(book, AppSettings(edition_format="Ed.")) == "2003-Bergmann-Schaefer-Lehrbuch der Experimentalphysik 4-Ed.2.pdf"
    assert build_filename(book, AppSettings(edition_format="omit")) == "2003-Bergmann-Schaefer-Lehrbuch der Experimentalphysik 4.pdf"
    assert (
        build_filename(book, AppSettings(field_order="author_first", edition_format="Ed."))
        == "Bergmann-Schaefer-2003-Lehrbuch der Experimentalphysik 4-Ed.2.pdf"
    )


def test_bilingual_book_edition_auto_language_detection():
    # Sprache aus Titel (Umlaut im Autor wie "Hans-Jürgen Butt" darf englisches Buch NICHT zu Deutsch machen)
    assert detect_document_language("Lehrbuch der Experimentalphysik 4") == "de"
    assert detect_document_language("Grundlagen der Strömungsmechanik") == "de"
    assert detect_document_language("Surface and Interfacial Forces") == "en"
    assert detect_document_language("Handbook of Thin Film Deposition") == "en"
    # Neutraler Ein-Wort-Titel nutzt Front-Text
    assert detect_document_language("Magnetism", front_text="All rights reserved. Second Edition. Contents.") == "en"
    assert detect_document_language("Optik", front_text="Alle Rechte vorbehalten. 4. Auflage. Inhaltsverzeichnis.") == "de"

    de_book = PaperMetadata(
        doc_type=DocumentType.BOOK,
        year="2003",
        first_author="Bergmann-Schaefer",
        title="Lehrbuch der Experimentalphysik 4",
        edition="Auf.2",
    )
    en_book = PaperMetadata(
        doc_type=DocumentType.BOOK,
        year="2018",
        first_author="Butt-Kappl",
        title="Surface and Interfacial Forces",
        edition="Auf.2",
    )

    # Standard-Defaults: DE -> Auf.2, EN -> Ed.2
    defaults = AppSettings()
    assert build_filename(de_book, defaults) == "2003-Bergmann-Schaefer-Lehrbuch der Experimentalphysik 4-Auf.2.pdf"
    assert build_filename(en_book, defaults) == "2018-Butt-Kappl-Surface and Interfacial Forces-Ed.2.pdf"

    # Individuelle DE/EN-Kombination (z. B. DE Aufl.2, EN weglassen)
    custom = AppSettings(edition_format="Aufl.", edition_format_en="omit")
    assert build_filename(de_book, custom) == "2003-Bergmann-Schaefer-Lehrbuch der Experimentalphysik 4-Aufl.2.pdf"
    assert build_filename(en_book, custom) == "2018-Butt-Kappl-Surface and Interfacial Forces.pdf"


def test_supplemental_info_suffix_default_and_custom():
    from renamepaper.formatter import format_si_suffix

    si_paper = PaperMetadata(
        year="2013",
        first_author="Li",
        journal="Lab Chip",
        volume="13",
        pages="4400-4408",
        title="Flow enhanced magnetophoretic separation",
        is_supplemental=True,
    )
    # Standard-Suffix: _SI
    assert (
        build_filename(si_paper, AppSettings())
        == "2013-Li-Lab Chip-13-4400-4408-Flow enhanced magnetophoretic separation_SI.pdf"
    )
    # Anpassbare Suffixe inkl. Leerzeichen und Sanitizing
    assert (
        build_filename(si_paper, AppSettings(si_suffix="-Supp"))
        == "2013-Li-Lab Chip-13-4400-4408-Flow enhanced magnetophoretic separation-Supp.pdf"
    )
    assert (
        build_filename(si_paper, AppSettings(si_suffix=" (SI)"))
        == "2013-Li-Lab Chip-13-4400-4408-Flow enhanced magnetophoretic separation (SI).pdf"
    )
    assert format_si_suffix(" _ESI*.pdf ") == "_ESI"
    assert format_si_suffix("") == "_SI"
