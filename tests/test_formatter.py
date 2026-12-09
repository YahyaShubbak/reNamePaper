"""Tests für Dateinamen-Formatierung und Windows-Sanitization."""

from pathlib import Path

from renamepaper.formatter import build_filename, sanitize_filename
from renamepaper.models import AppSettings, PaperMetadata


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


def test_format_respects_windows_max_path():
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
