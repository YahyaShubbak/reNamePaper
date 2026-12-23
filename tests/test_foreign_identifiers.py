"""DOI oder arXiv-ID einer zitierten Arbeit darf die PDF nicht umbenennen."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote

import pymupdf
import pytest

from renamepaper import extractor
from renamepaper.extractor import (
    _author_in_tokens,
    _find_arxiv_id,
    _match_tokens,
    _PdfRawInfo,
    _title_in_tokens,
    extract_paper_metadata,
)
from renamepaper.formatter import build_filename
from renamepaper.models import AppSettings

TITLE = "Magnetic domain walls in cobalt nanowires"
BODY = (
    "We investigate the motion of transverse structures under pulsed fields and compare the measured velocities with "
    "micromagnetic simulations over a wide range of temperatures and wire widths in several samples."
)
OWN = {"title": TITLE, "family": "Schneider", "journal": "Physical Review B", "volume": "99", "page": "10-20", "year": 2019}
FOREIGN = {
    "title": "A completely different cited work",
    "family": "Fremd",
    "journal": "Physical Review B",
    "volume": "60",
    "page": "1-5",
    "year": 1999,
}


def _pdf(path: Path, *, title: str = TITLE, extra: str = "", link: str = "", author: str = "Anna Schneider") -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 80), title, fontsize=17)
    page.insert_text((50, 110), author, fontsize=11)
    page.insert_textbox(pymupdf.Rect(50, 140, 540, 400), f"Abstract\n{BODY}\n{extra}", fontsize=10)
    if link:
        page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(50, 300, 200, 320), "uri": link})
    doc.new_page(width=595, height=842)
    doc.save(path)
    doc.close()
    return path


@pytest.fixture
def online(monkeypatch):
    """Simuliert Crossref und arXiv; `records` ordnet DOIs Datensätzen zu."""
    records: dict[str, dict] = {}
    asked: list[str] = []

    class Resp:
        headers: dict[str, str] = {}

        def iter_content(self, _size):
            return iter(())

        def __init__(self, status: int, body: dict | None = None, text: str = "") -> None:
            self.status_code = status
            self._body = body
            self.text = text

        def json(self):
            return self._body

    def fake_get(url, params=None, headers=None, timeout=None, **_kw):
        if "arxiv.org" in url:
            asked.append(params["id_list"])
            return Resp(
                200,
                text=f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/{params["id_list"]}</id>
                <title>Attention Is All You Need</title><published>2017-06-12T17:57:34Z</published>
                <summary>x</summary><author><name>Ashish Vaswani</name></author></entry></feed>""",
            )
        doi = unquote(url.rsplit("/works/", 1)[1])
        asked.append(doi)
        rec = records.get(doi)
        if rec is None:
            return Resp(404)
        return Resp(
            200,
            {
                "message": {
                    "type": "journal-article",
                    "published-print": {"date-parts": [[rec["year"]]]},
                    "author": [{"given": "X.", "family": rec["family"]}],
                    "container-title": [rec["journal"]],
                    "volume": rec["volume"],
                    "page": rec["page"],
                    "title": [rec["title"]],
                }
            },
        )

    monkeypatch.setattr(extractor.requests, "get", fake_get)
    return records, asked


SETTINGS = AppSettings(online_doi_lookup=True, local_llm_enabled=False)


@pytest.mark.parametrize("where", ["text", "link"])
def test_foreign_doi_does_not_replace_local_metadata(tmp_path, online, where):
    records, _ = online
    records["10.1103/PhysRevB.60.1"] = FOREIGN
    kwargs = (
        {"extra": "This extends doi:10.1103/PhysRevB.60.1 considerably."}
        if where == "text"
        else {"link": "https://doi.org/10.1103/PhysRevB.60.1"}
    )
    meta = extract_paper_metadata(_pdf(tmp_path / "a.pdf", **kwargs), SETTINGS)
    assert meta.first_author == "Schneider"
    assert meta.full_title == TITLE
    assert meta.doi == ""
    assert "Fremd" not in build_filename(meta, SETTINGS)
    assert "anderer Arbeit" in meta.source


def test_foreign_arxiv_id_in_text_is_ignored(tmp_path, online):
    pdf = _pdf(tmp_path / "a.pdf", extra="We use the architecture of arXiv:1706.03762 here.")
    meta = extract_paper_metadata(pdf, SETTINGS)
    assert meta.first_author == "Schneider"
    assert meta.journal != "arXiv"
    assert "1706" not in build_filename(meta, SETTINGS)

    # Offline lässt sich die ID nicht prüfen -> Warnung statt stiller Übernahme
    offline = extract_paper_metadata(pdf, AppSettings(online_doi_lookup=False, local_llm_enabled=False))
    assert offline.online_match_unsure
    assert offline.has_unresolved_warnings


def test_own_doi_is_found_behind_a_cited_one(tmp_path, online):
    records, asked = online
    records["10.1103/PhysRevB.60.1"] = FOREIGN
    records["10.1103/PhysRevB.99.10"] = OWN
    pdf = _pdf(tmp_path / "a.pdf", extra="See doi:10.1103/PhysRevB.60.1 for details.\nDOI: 10.1103/PhysRevB.99.10")
    meta = extract_paper_metadata(pdf, SETTINGS)
    assert meta.doi == "10.1103/PhysRevB.99.10"
    assert (meta.first_author, meta.year, meta.volume) == ("Schneider", "2019", "99")
    assert not meta.warnings
    assert len(asked) == 2


@pytest.mark.parametrize(
    "online_title",
    [
        TITLE,
        "MAGNETIC DOMAIN WALLS IN COBALT NANOWIRES",
        "Magnetic domain-walls in cobalt nano-wires",
        "Magnetic <i>domain</i> walls in cobalt (Co) nanowires: an overview",
    ],
)
def test_own_doi_with_different_spelling_stays_ready(tmp_path, online, online_title):
    records, _ = online
    records["10.1103/PhysRevB.99.10"] = {**OWN, "title": online_title}
    meta = extract_paper_metadata(_pdf(tmp_path / "a.pdf", extra="DOI: 10.1103/PhysRevB.99.10"), SETTINGS)
    assert meta.source == "Crossref (DOI)"
    assert not meta.warnings


def test_self_citation_keeps_online_data_but_warns(tmp_path, online):
    records, _ = online
    records["10.1103/PhysRevB.60.1"] = {**FOREIGN, "family": "Schneider"}
    meta = extract_paper_metadata(_pdf(tmp_path / "a.pdf", extra="see doi:10.1103/PhysRevB.60.1"), SETTINGS)
    assert meta.online_match_unsure
    assert meta.has_unresolved_warnings


def test_comment_on_a_paper_is_not_mistaken_for_the_paper(tmp_path, online):
    records, _ = online
    records["10.1103/PhysRevB.99.10"] = OWN
    pdf = _pdf(
        tmp_path / "a.pdf",
        title=f'Comment on "{TITLE}"',
        author="Peter Kritiker",
        extra="In a recent paper, Schneider reported (doi:10.1103/PhysRevB.99.10) a velocity.",
    )
    assert extract_paper_metadata(pdf, SETTINGS).has_unresolved_warnings


def test_title_and_author_comparison_tolerates_pdf_text_quirks():
    text = _match_tokens("Eﬃcient growth of Fe 3 O 4 nano-\nparticles on Si\nJ. M¨uller and K. Łuk\nintroduction to many other things")
    assert _title_in_tokens("Efficient growth of Fe3O4 nanoparticles on Si", text)
    assert not _title_in_tokens("Slow etching of many oxide layers on glass", text)
    assert _author_in_tokens("Müller", text)
    assert _author_in_tokens("Luk", text)
    assert not _author_in_tokens("Li", text)


def test_arxiv_stamp_wins_over_cited_ids():
    raw = _PdfRawInfo(page_texts=["As in arXiv:1706.03762, we ...\narXiv:2401.12345v2  [cs.CL]  3 Jan 2024"])
    assert _find_arxiv_id(raw) == ("2401.12345v2", True)
    assert _find_arxiv_id(_PdfRawInfo(page_texts=["As in arXiv:1706.03762, we"])) == ("1706.03762", False)
