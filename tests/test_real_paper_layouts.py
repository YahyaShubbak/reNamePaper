"""Layouts, die bei echten Papern aufgefallen sind (Texte nachgebaut)."""

from __future__ import annotations

import pytest

from renamepaper.extractor import _compare_online_record, _extract_citation_from_text, _PdfRawInfo
from renamepaper.title_shortener import summarize_title_detailed

ACS_FIRST_PAGE = """Sample Forces Measured with a Sample Instrument
Anna Muster,* Bernd Beispiel, and Carla Probe
Received October 26, 1998. In Final Form: January 8, 1999
(1) Adams, S. S.; Baker, M. Annu. Rev. Phys. Chem. 1989, 40, 597-
635.
(2) Clark, D. Surfaces and Colloids: Principles; VCH: Weinheim, 1991.
(3) Evans, J.; Frank, P. F. Macromolecules 1984, 17, 1041-1048.
(4) Green, B. D.; Hall, M. T.; Irwin, M. D.; Jones, L. M.
J. Phys. Chem. 1995, 99, 10960-10965.
(5) In accordance with common rules, the group is called here
by its systematic name.
2559
Langmuir 1999, 15, 2559-2565
"""


def test_own_citation_wins_over_numbered_references():
    assert _extract_citation_from_text(ACS_FIRST_PAGE) == {
        "journal": "Langmuir",
        "volume": "15",
        "year": "1999",
        "pages": "2559-2565",
    }


def test_only_references_give_no_citation():
    text = ACS_FIRST_PAGE.replace("Langmuir 1999, 15, 2559-2565\n", "")
    assert _extract_citation_from_text(text) == {}


@pytest.mark.parametrize(
    "line",
    [
        "Langmuir 1999, 15, 2559-2565",
        "A. Muster et al. / Journal of Samples 321 (2009) 1021-1025",
        "1. Introduction\nCitation: Appl. Phys. Lett. 100, 153504 (2012)",
    ],
)
def test_plain_citation_lines_still_work(line):
    assert _extract_citation_from_text(f"Some Title\n{line}\nText")["volume"]


def _raw(text: str) -> _PdfRawInfo:
    raw = _PdfRawInfo()
    raw.page_texts = [text]
    raw.total_front_chars = len(text)
    raw.page_count = 8
    return raw


def test_short_book_title_alone_is_no_match():
    text = "Measurement of surface forces between coated plates\nAnna Muster\n" + "Plain body text. " * 30
    record = {"full_title": "Surface Forces", "first_author": "Beispiel", "doc_type": "book"}
    assert _compare_online_record(record, _raw(text)) == "partial"
    assert _compare_online_record({**record, "first_author": "Muster"}, _raw(text)) == "match"


def test_long_book_title_matches_without_author():
    title = "Handbook of Colloidal Dispersions and Interfacial Rheology"
    text = f"{title}\nEdited by several people\n" + "Plain body text. " * 30
    record = {"full_title": title, "first_author": "Beispiel", "doc_type": "book"}
    assert _compare_online_record(record, _raw(text)) == "match"


def test_rule_based_title_keeps_enough_words():
    title = (
        "Über die von der molekularkinetischen Theorie der Wärme geforderte Bewegung von in ruhenden "
        "Flüssigkeiten suspendierten Teilchen"
    )
    short, shortened, _ = summarize_title_detailed(title, max_length=70, local_llm_enabled=False)
    assert shortened and len(short) <= 70
    assert "molekularkinetischen Theorie" in short
