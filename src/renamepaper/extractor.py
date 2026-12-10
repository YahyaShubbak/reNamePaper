"""Hybrid-Metadatenextraktor für Paper & Bücher:
Lokale PDF-Analyse (PyMuPDF) + PII/DOI-Erkennung + Crossref + Qwen3.5-2B KI-Fallback + Offline-Heuristik.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import html
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import quote
import xml.etree.ElementTree as ET

import pymupdf
import requests

from . import __version__
from .config import ConfigStore
from .journals import abbreviate_journal
from .local_llm import LocalTitleLLM, is_model_ready, is_runtime_ready
from .models import AppSettings, DocumentType, PaperMetadata, normalize_edition
from .title_shortener import clean_raw_title, summarize_title_detailed

USER_AGENT = f"ReNamePaper/{__version__} (https://github.com/YahyaShubbak/reNamePaper)"
_MAX_XMP_BYTES = 512 * 1024


class _CrossrefRateLimiter:
    """Höfliches Rate-Limiting für uncached Crossref-API-Aufrufe bei großen Ordner-Batches."""

    def __init__(self, min_interval_sec: float = 0.12) -> None:
        self._lock = threading.Lock()
        self._min_interval = min_interval_sec
        self._next_allowed = 0.0

    def wait(self) -> None:
        sleep_for = 0.0
        with self._lock:
            now = time.monotonic()
            if now < self._next_allowed:
                sleep_for = self._next_allowed - now
                self._next_allowed += self._min_interval
            else:
                self._next_allowed = now + self._min_interval
        if sleep_for > 0.0:
            time.sleep(min(sleep_for, 5.0))

    def backoff(self, seconds: float) -> None:
        with self._lock:
            target = time.monotonic() + min(max(0.5, seconds), 10.0)
            if target > self._next_allowed:
                self._next_allowed = target


_CROSSREF_LIMITER = _CrossrefRateLimiter()


@dataclass
class FastExtractionResult:
    """Zwischenergebnis aus Stufe 1 (schnelle PyMuPDF- & Crossref-Analyse ohne lokale KI)."""

    metadata: PaperMetadata
    needs_ai_metadata: bool = False
    needs_ai_title: bool = False
    front_matter_text: str = ""
    has_local_journal_cite: bool = False
    from_crossref: bool = False

    @property
    def needs_ai(self) -> bool:
        return self.needs_ai_metadata or self.needs_ai_title

# DOI-Muster (inkl. Schutz vor OCR-Tippfehler "DOl:" und umbrochenen DOIs)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>\]\)}{,;]+)", re.I)
_DOI_BROKEN_LINE_RE = re.compile(
    r"\b(10\.\d{4,9}/[^\s\"'<>\]\)}{,;]+[\.\-/])\s*\r?\n\s*([0-9A-Za-z][^\s\"'<>\]\)}{,;]{0,25})",
    re.I,
)
# Ältere Elsevier / Academic Press PIIs wie "PII: 0021-9797(81)90018-7" -> DOI "10.1016/0021-9797(81)90018-7"
_ELSEVIER_OLD_PII_RE = re.compile(
    r"\b(?:PII\s*:\s*)?S?(\d{4}-\d{3}[\dX]\(\d{2}\)\d{5}-[\dX])\b",
    re.I,
)
_ARXIV_RE = re.compile(r"\barXiv\s*:\s*(\d{4}\.\d{4,5}(?:v\d+)?)\b", re.I)
_ISBN_RE = re.compile(
    r"\b(?:e-?ISBN(?:-1[03])?|ISBN(?:-1[03])?)\s*[:#]?\s*((?:97[89][-\s]?)?(?:\d[-\s]?){9}[\dX])\b",
    re.I,
)

# Ungültige Platzhalter-Titel in alten PDF-Metadaten
_JUNK_PDF_TITLE_RE = re.compile(
    r"^(?:pii\s*:.*|doi\s*:.*|untitled.*|no\s+job\s+name.*|microsoft\s+word.*|document\d*|"
    r"main|1-s2\.0-.*|layout-.*|slide\s*\d*|powerpoint.*|\d{5,}|.*\.(?:tif|tiff|dvi|doc|docx|ps|tex|pdf))$",
    re.I,
)

# Abschnitte auf Deckblättern / Artikeln, ab denen keine eigenen Metadaten mehr gesucht werden
_CUTOFF_HEADINGS_RE = re.compile(
    r"(?:^|\n)\s*(?:Related Articles|Articles You May Be Interested In|"
    r"References|Bibliography|Cited by|Additional information)\b",
    re.I,
)

# Deckblatt-Indikatoren (AIP, APS, ScienceDirect, ResearchGate, JSTOR, HAL)
_COVER_PAGE_INDICATORS_RE = re.compile(
    r"(?:Related Articles|Articles You May Be Interested In|View Table of Contents|"
    r"Export\s*\n?\s*Citation|View\s*\n?\s*Online|Downloaded\s+\d+\s+[A-Za-z]+\s+\d{4}|"
    r"ADVERTISEMENT|See discussions, stats, and author profiles|HAL\s+Id\s*:)",
    re.I,
)

# Zitierzeilen-Muster verschiedener Verlage
# 1) Elsevier: "Journal of Magnetism and Magnetic Materials 381 (2015) 292–296" oder ", 27 (1987) 189-209"
_CITE_ELSEVIER_RE = re.compile(
    r"(?P<journal>[A-Za-z][A-Za-z &.:'\-/]{3,85}?)[,]?\s+(?P<vol>\d{1,5})\s*\(\s*(?P<year>(?:18|19|20)\d{2})\s*\)\s*"
    r"(?P<pages>\d{1,6}\s*[-\u2013\u2014\u2212\u00b7]\s*\d{1,6}|[A-Za-z]?\d{4,7})",
)

# 2) AIP / APS / Standard: "Appl. Phys. Lett. 100, 153504 (2012)" oder "J. Appl. Phys. 114, 013908 (2013)"
_CITE_AIP_RE = re.compile(
    r"(?:Citation\s*:\s*)?(?P<journal>[A-Za-z][A-Za-z &.:'\-]{2,75}?)\s+(?P<vol>\d{1,5})\s*,\s*"
    r"(?P<pages>\d{1,6}\s*[-\u2013\u2014\u2212\u00b7]\s*\d{1,6}|[A-Za-z]?\d{4,7})\s*\(\s*(?P<year>(?:18|19|20)\d{2})\s*\)",
)

# 3) Pergamon / ältere Chemie-/Physik-Journals: "Chemical Engineering Science, 1967, Vol. 22, pp. 637-651"
_CITE_PERGAMON_RE = re.compile(
    r"(?P<journal>[A-Za-z][A-Za-z &.:'\-/]{3,85}?),\s*(?P<year>(?:18|19|20)\d{2}),\s*Vol\.?\s*(?P<vol>\d{1,5})"
    r"(?:,\s*pp?\.?\s*(?P<pages>\d{1,6}(?:\s*[-\u2013\u2014\u2212\u00b7]\s*\d{1,6})?))?",
    re.I,
)

# 4) Klassischer Academic Press / Elsevier Footer:
#    "Journal of Colloid and Interface Science, Vol. 83, No. 1, September 1981"
#    "Journal of Materials Science Research; Vol. 2, No. 1; 2013"
_CITE_VOL_NO_YEAR_RE = re.compile(
    r"(?P<journal>[A-Za-z][A-Za-z &.:'\-/]{3,85}?)[,;]\s*Vol\.?\s*(?P<vol>\d{1,5})"
    r"(?:[,;\s]+(?:No\.?|Iss\.?|Issue)\s*[A-Za-z0-9\-]+)?"
    r"[,;\s]+(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+)?"
    r"(?P<year>(?:18|19|20)\d{2})\b",
    re.I,
)

# 5) ACS / Nature / Springer: "Adv. Mater. 2011, 23, 5568-5573"
_CITE_YEAR_FIRST_RE = re.compile(
    r"(?P<journal>[A-Za-z][A-Za-z &.:'\-]{2,75}?)\s+(?P<year>(?:18|19|20)\d{2})\s*,\s*"
    r"(?P<vol>\d{1,5})\s*,\s*(?P<pages>\d{1,6}\s*[-\u2013\u2014\u2212\u00b7]\s*\d{1,6}|[A-Za-z]?\d{4,7})",
)

# 6) Running Header mit Erstautor: "F. Ahrend et al. / Journal ..." oder "153504-2 Holzinger et al."
_RUNNING_AUTHOR_RE = re.compile(
    r"(?:^|\s)(?:[A-Z]\.\s*)*([A-Z][A-Za-z\u00C0-\u017F'\-]{1,30})\s+et\s+al\.",
)

# Buch-Indikatoren & Auflagenmuster
_BOOK_PUBLISHER_RE = re.compile(
    r"\b(?:Springer|John\s+Wiley|Wiley-?Interscience|Cambridge\s+University\s+Press|"
    r"Oxford\s+University\s+Press|de\s+Gruyter|Walter\s+de\s+Gruyter|Academic\s+Press|"
    r"Kluwer\s+Academic|Martinus\s+Nijhoff|Prentice\s+Hall|McGraw-?Hill|Elsevier|"
    r"Oldenbourg|Teubner|Vieweg|Hanser|Spektrum\s+Akademischer\s+Verlag|"
    r"Library\s+of\s+Congress\s+Cataloging)\b",
    re.I,
)

_EDITION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(\d{1,2})\s*\.\s*(?:[a-zäöüß\-,\s]{0,28})?Aufl(?:age|\.)\b", re.I),
    re.compile(r"\b(\d{1,2}(?:st|nd|rd|th))\s+(?:[a-z\-,\s]{0,20})?edition\b", re.I),
    re.compile(
        r"\b(second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|eleventh|twelfth|"
        r"zweite|dritte|vierte|fünfte|fuenfte|sechste)\s+(?:[a-zäöüß\-,\s]{0,20})?(?:edition|auflage)\b",
        re.I,
    ),
)

_BOOK_COPYRIGHT_YEAR_RE = re.compile(
    r"(?:©|\u00a9|Copyright\s*[@©c(]?\s*(?:\(c\))?|First\s+paperback\s+edition|"
    r"Published\s+in|All\s+rights\s+reserved[^\n]{0,40})\s*(?:by\s+[^\n\d]{0,50})?\b((?:18|19|20)\d{2})\b",
    re.I,
)

# Namenspartikel, die zum Nachnamen gehören
_SURNAME_PARTICLES: set[str] = {
    "van", "von", "der", "den", "de", "del", "della", "di", "da", "dos", "das",
    "du", "la", "le", "ter", "ten", "al", "el", "st.", "st", "ben",
}

# Banner-/Nicht-Titel-Begriffe bei der Schriftgrößen-Analyse
_NON_TITLE_PATTERNS = re.compile(
    r"^(?:elsevier|springer|wiley|aip|aps|nature|science|ieee|crossmark|"
    r"research\s+article|original\s+article|review\s+article|letter|brief\s+report|"
    r"contents\s+lists\s+available|journal\s+homepage|applied\s+physics\s+letters|"
    r"journal\s+of\s+applied\s+physics|journal\s+of\s+magnetism\s+and\s+magnetic\s+materials|"
    r"physical\s+review(?:\s+[a-z]+)?|available\s+online|open\s+access|advertisement|"
    r"contents|table\s+of\s+contents|preface|foreword|index)$",
    re.I,
)

_CROSSREF_BOOK_TYPES: set[str] = {
    "book",
    "monograph",
    "edited-book",
    "reference-book",
}


@dataclass
class _PdfRawInfo:
    pdf_info: dict[str, str] = field(default_factory=dict)
    xmp: dict[str, str] = field(default_factory=dict)
    page_texts: list[str] = field(default_factory=list)
    page_dicts: list[dict[str, Any]] = field(default_factory=list)
    page_links: list[list[dict[str, Any]]] = field(default_factory=list)
    last_page_text: str = ""
    page_count: int = 0
    is_cover_page: bool = False


def clean_doi(raw_doi: str) -> str:
    """Normalisiert eine DOI und entfernt URL-Präfixe sowie Satzzeichen am Ende."""
    if not raw_doi:
        return ""
    doi = raw_doi.strip()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi, flags=re.I)
    doi = re.sub(r"^do[il]\s*:\s*", "", doi, flags=re.I)
    doi = doi.rstrip(".,;:) ]}>'\"")
    while doi.endswith(")") and doi.count(")") > doi.count("("):
        doi = doi[:-1]
    return doi.strip()


def normalize_surname(raw_name: str) -> str:
    """Extrahiert und normalisiert den Nachnamen des Erstautors."""
    if not raw_name:
        return ""
    name = html.unescape(raw_name)
    # Führendes "By " / "Von " (bei älteren Artikeln wie "BY R. HOGG") entfernen
    name = re.sub(r"^(?:by|von)\s+", "", name.strip(), flags=re.I)
    # Nachgestellte Affiliations-Marker (z.B. "F. Ahrend a,*", "F. Ahrend a,n", "M. Fohler a,b") zuerst entfernen
    name = re.sub(r"\s+[a-z](?:\s*,\s*[a-z*n\u2020\u2021]+)*\s*$", "", name)
    name = re.sub(r"[\*\u2020\u2021\u00a7#~$']", "", name)
    name = re.sub(r"(?<=\w)\d+(?:,\d+)*", "", name)
    name = re.sub(r"\s+", " ", name).strip(" ,;.")
    name = re.sub(r"\s+[a-z]\s*$", "", name).strip(" ,;.")
    if not name:
        return ""

    if "," in name:
        candidate = name.split(",", 1)[0].strip()
    else:
        tokens = name.split()
        if not tokens:
            return ""
        while len(tokens) > 1 and tokens[-1].rstrip(".").lower() in {"jr", "sr", "ii", "iii", "iv", "phd", "md"}:
            tokens.pop()
        surname_parts = [tokens[-1]]
        idx = len(tokens) - 2
        while idx >= 1 and tokens[idx].lower() in _SURNAME_PARTICLES:
            surname_parts.insert(0, tokens[idx])
            idx -= 1
        candidate = " ".join(surname_parts)

    candidate = candidate.strip(" ,;.")
    if candidate.isupper() and len(candidate) > 2:
        candidate = "-".join(p.capitalize() for p in candidate.split("-"))
    return candidate


def _format_book_authors(author_surnames: list[str]) -> str:
    """Formatiert Buchautoren: bei genau 2 Autoren 'Autor1-Autor2' (z.B. Bergmann-Schaefer), sonst Erstautor."""
    cleaned = [normalize_surname(a) for a in author_surnames if normalize_surname(a)]
    if not cleaned:
        return ""
    if len(cleaned) == 2 and cleaned[0].lower() != cleaned[1].lower():
        return f"{cleaned[0]}-{cleaned[1]}"
    return cleaned[0]


def _extract_first_author_from_line(author_line: str) -> str:
    """Extrahiert den Nachnamen des Erstautors aus einer Autorenzeile."""
    if not author_line:
        return ""
    line = re.sub(r"\s+", " ", author_line).strip()
    line = re.sub(r"^(?:by|von)\s+", "", line, flags=re.I)
    cleaned = re.sub(r"\s+[a-z](?:,[a-z*n]+)+", "", line)
    cleaned = re.sub(r"\s+[a-z]\b(?=\s*[,;])", "", cleaned)
    cleaned = re.sub(r"[\*\u2020\u2021\u00a7~$']", "", cleaned)
    cleaned = re.sub(r"(?<=[A-Za-z\u00C0-\u017F])\d+(?:,\d+)*", "", cleaned)

    parts = re.split(r"\s*;\s*|\s*,\s*|\s+and\s+|\s*&\s*", cleaned)
    for part in parts:
        p = part.strip()
        if re.search(r"[A-Za-z\u00C0-\u017F]{2,}", p):
            surname = normalize_surname(p)
            if surname and len(surname) >= 2:
                return surname
    return ""


def _extract_all_authors_from_line(author_line: str) -> list[str]:
    """Extrahiert alle Nachnamen aus einer Autorenliste (nützlich für 2-Autoren-Bücher)."""
    if not author_line:
        return []
    line = re.sub(r"\s+", " ", author_line).strip()
    parts = re.split(r"\s*;\s*|\s*,\s*|\s+and\s+|\s*&\s*|\s*·\s*", line)
    surnames: list[str] = []
    for p in parts:
        if re.search(r"[A-Za-z\u00C0-\u017F]{2,}", p):
            s = normalize_surname(p)
            if s and len(s) >= 2 and s not in surnames:
                surnames.append(s)
    return surnames


def _parse_xmp_xml(xml_str: str) -> dict[str, str]:
    """Parst gängige PRISM / Dublin Core / PDFX Felder aus XMP-Metadaten (mit Größen- & DTD-Schutz)."""
    if not xml_str or not xml_str.strip():
        return {}
    if len(xml_str) > _MAX_XMP_BYTES or "<!DOCTYPE" in xml_str.upper() or "<!ENTITY" in xml_str.upper():
        return {}
    result: dict[str, str] = {}
    try:
        root = ET.fromstring(xml_str)
    except ET.ParseError:
        return {}

    def _local_name(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()

    for elem in root.iter():
        lname = _local_name(elem.tag)
        for attr_k, attr_v in elem.attrib.items():
            alname = _local_name(attr_k)
            val = (attr_v or "").strip()
            if val and alname in {
                "doi", "publicationname", "volume", "startingpage", "endingpage",
                "pagerange", "coverdate", "publicationdate", "issn", "isbn",
            }:
                result.setdefault(alname, val)

        text = (elem.text or "").strip()
        if lname in {
            "doi", "publicationname", "volume", "startingpage", "endingpage",
            "pagerange", "coverdate", "publicationdate", "identifier", "isbn",
        } and text:
            if lname == "identifier":
                if "10." in text:
                    result.setdefault("doi", text)
            else:
                result.setdefault(lname, text)
        elif lname in {"title", "creator"}:
            li_texts = [
                (li.text or "").strip()
                for li in elem.iter()
                if _local_name(li.tag) == "li" and (li.text or "").strip()
            ]
            if li_texts:
                result.setdefault(lname, li_texts[0])
            elif text:
                result.setdefault(lname, text)

    return result


def _read_pdf_raw(pdf_path: Path) -> _PdfRawInfo:
    """Liest Metadaten, XMP, Front-Seiten (bei Büchern/Scans bis zu 8 Seiten) und letzte Seite lokal aus."""
    raw = _PdfRawInfo()
    with pymupdf.open(pdf_path) as doc:
        raw.page_count = len(doc)
        meta = doc.metadata or {}
        raw.pdf_info = {str(k).lower(): str(v).strip() for k, v in meta.items() if v}
        try:
            xml_meta = doc.get_xml_metadata()
            if xml_meta:
                raw.xmp = _parse_xmp_xml(xml_meta)
        except Exception:
            pass

        # Bei Büchern (>= 40 Seiten) oder gescannten leeren Titelseiten bis zu 8 Front-Seiten lesen
        initial_pages = min(raw.page_count, 3)
        for idx in range(initial_pages):
            page = doc[idx]
            raw.page_texts.append(page.get_text("text") or "")
            raw.page_dicts.append(page.get_text("dict") or {})
            try:
                raw.page_links.append(page.get_links() or [])
            except Exception:
                raw.page_links.append([])

        low_front_text = sum(len(t.strip()) for t in raw.page_texts[:2]) < 250
        if raw.page_count >= 40 or low_front_text:
            extra_limit = min(raw.page_count, 8)
            for idx in range(initial_pages, extra_limit):
                page = doc[idx]
                raw.page_texts.append(page.get_text("text") or "")
                raw.page_dicts.append(page.get_text("dict") or {})
                try:
                    raw.page_links.append(page.get_links() or [])
                except Exception:
                    raw.page_links.append([])

        if raw.page_count >= 2:
            raw.last_page_text = doc[raw.page_count - 1].get_text("text") or ""

    if raw.page_texts:
        p1 = raw.page_texts[0]
        has_cover_signals = bool(_COVER_PAGE_INDICATORS_RE.search(p1))
        has_body_signals = bool(re.search(r"\b(?:1\.\s*Introduction|I\.\s*INTRODUCTION|Abstract)\b", p1, re.I))
        raw.is_cover_page = has_cover_signals and not has_body_signals and len(raw.page_texts) >= 2

    return raw


def _slice_before_cutoff(text: str) -> str:
    """Schneidet Abschnitte wie 'Related Articles' oder 'References' ab."""
    m = _CUTOFF_HEADINGS_RE.search(text)
    if m and m.start() > 40:
        return text[: m.start()]
    return text


def _extract_elsevier_pii_as_doi(raw: _PdfRawInfo) -> str:
    """Wandelt klassische Elsevier/Academic-Press PIIs (z. B. 'PII: 0021-9797(81)90018-7') in echte DOIs um."""
    for field_name in ("title", "subject", "keywords"):
        val = raw.pdf_info.get(field_name, "")
        if val:
            m = _ELSEVIER_OLD_PII_RE.search(val)
            if m:
                return f"10.1016/{m.group(1)}"
    for txt in raw.page_texts[:2]:
        m = _ELSEVIER_OLD_PII_RE.search(_slice_before_cutoff(txt))
        if m:
            return f"10.1016/{m.group(1)}"
    return ""


def extract_isbn(raw: _PdfRawInfo) -> str:
    """Extrahiert eine ISBN-13 oder ISBN-10 aus PDF-Metadaten oder den Front-Seiten."""
    if raw.xmp.get("isbn"):
        return raw.xmp["isbn"].strip()
    for field_name in ("keywords", "subject", "title"):
        val = raw.pdf_info.get(field_name, "")
        if val:
            m = _ISBN_RE.search(val)
            if m:
                return re.sub(r"\s+", "", m.group(1))
    for txt in raw.page_texts[:8]:
        m = _ISBN_RE.search(txt)
        if m:
            return re.sub(r"\s+", "", m.group(1))
    return ""


def extract_doi(raw: _PdfRawInfo) -> str:
    """Sucht gezielt die eigene DOI des Artikels oder Buchs (inkl. Elsevier-PII-Konvertierung)."""
    # 1. XMP-Metadaten
    if raw.xmp.get("doi"):
        m = _DOI_RE.search(raw.xmp["doi"])
        if m:
            return clean_doi(m.group(1))

    # 2. PDF-Info-Felder (subject, keywords, title)
    for field_name in ("subject", "keywords", "title"):
        val = raw.pdf_info.get(field_name, "")
        if val:
            m = _DOI_RE.search(val)
            if m:
                return clean_doi(m.group(1))

    # 3. Hyperlinks auf Front-Seiten
    link_dois_by_page: list[list[str]] = []
    scan_pages = min(len(raw.page_links), 6 if raw.page_count >= 40 else 2)
    for p_idx in range(scan_pages):
        page_dois: list[str] = []
        page_height = float(raw.page_dicts[p_idx].get("height", 800)) if p_idx < len(raw.page_dicts) else 800.0
        for link in raw.page_links[p_idx]:
            uri = str(link.get("uri", ""))
            if "doi.org/" not in uri.lower() and not re.search(r"\b10\.\d{4,9}/", uri):
                continue
            m = _DOI_RE.search(uri)
            if not m:
                continue
            doi = clean_doi(m.group(1))
            if not doi:
                continue
            if raw.is_cover_page and p_idx == 0:
                rect = link.get("from")
                if rect is not None and getattr(rect, "y0", 0) > page_height * 0.45:
                    continue
            if doi not in page_dois:
                page_dois.append(doi)
        link_dois_by_page.append(page_dois)

    if len(link_dois_by_page) >= 2:
        common = [d for d in link_dois_by_page[0] if d in link_dois_by_page[1]]
        if common:
            return common[0]
    for page_dois in link_dois_by_page:
        if page_dois:
            return page_dois[0]

    # 4. Textsuche auf Front-Seiten (bei Büchern bis Seite 7 inkl. Impressum!)
    text_scan_pages = min(len(raw.page_texts), 7 if raw.page_count >= 40 else 2)
    for p_idx in range(text_scan_pages):
        snippet = _slice_before_cutoff(raw.page_texts[p_idx])
        m_broken = _DOI_BROKEN_LINE_RE.search(snippet)
        if m_broken:
            candidate = clean_doi(m_broken.group(1) + m_broken.group(2))
            if candidate:
                return candidate
        m = _DOI_RE.search(snippet)
        if m:
            candidate = clean_doi(m.group(1))
            if candidate:
                return candidate

    # 5. Klassische Elsevier/Academic-Press PII (z.B. 'PII: 0021-9797(81)90018-7' -> '10.1016/...')
    pii_doi = _extract_elsevier_pii_as_doi(raw)
    if pii_doi:
        return pii_doi

    return ""


def fetch_crossref_metadata(
    doi: str,
    timeout: float = 8.0,
    config_store: ConfigStore | None = None,
) -> dict[str, Any] | None:
    """Fragt Metadaten für genau eine DOI bei der Crossref-API ab (mit lokalem Cache)."""
    norm_doi = clean_doi(doi)
    if not norm_doi or not norm_doi.startswith("10.") or any(ch.isspace() for ch in norm_doi):
        return None

    cache_key = norm_doi.lower()
    if config_store is not None:
        cached = config_store.load_doi_cache().get(cache_key)
        if isinstance(cached, dict) and cached:
            return cached

    url = f"https://api.crossref.org/works/{quote(norm_doi, safe='')}"
    try:
        _CROSSREF_LIMITER.wait()
        resp = requests.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After", "2")
            try:
                _CROSSREF_LIMITER.backoff(float(retry_after))
            except ValueError:
                _CROSSREF_LIMITER.backoff(2.0)
            return None
        if resp.status_code != 200:
            return None
        data = resp.json()
        msg = data.get("message")
        if not isinstance(msg, dict):
            return None
    except Exception:
        return None

    parsed = _parse_crossref_message(msg, norm_doi)
    if config_store is not None and parsed:
        try:
            config_store.save_doi_cache_entry(cache_key, parsed)
        except OSError:
            pass
    return parsed


def _parse_crossref_message(msg: dict[str, Any], doi: str) -> dict[str, Any]:
    """Wandelt eine Crossref-API-Antwort in kompakte, saubere Felder um (Paper & Buch)."""
    cr_type = str(msg.get("type") or "").lower()
    is_book = cr_type in _CROSSREF_BOOK_TYPES

    year = ""
    for date_key in ("published-print", "issued", "published-online", "published", "created"):
        part = msg.get(date_key)
        if isinstance(part, dict):
            dp = part.get("date-parts")
            if isinstance(dp, list) and dp and isinstance(dp[0], list) and dp[0]:
                y = str(dp[0][0])
                if re.fullmatch(r"(?:18|19|20)\d{2}", y):
                    year = y
                    break

    author_surnames: list[str] = []
    authors = msg.get("author") or msg.get("editor") or []
    if isinstance(authors, list):
        for a in authors[:4]:
            if not isinstance(a, dict):
                continue
            raw_a = str(a.get("family") or a.get("name") or a.get("literal") or "")
            s = normalize_surname(raw_a)
            if s:
                author_surnames.append(s)

    first_author = _format_book_authors(author_surnames) if is_book else (author_surnames[0] if author_surnames else "")

    container = msg.get("container-title") or []
    short_container = msg.get("short-container-title") or []
    journal_full = clean_raw_title(str(container[0])) if isinstance(container, list) and container else ""
    journal_short = clean_raw_title(str(short_container[0])) if isinstance(short_container, list) and short_container else ""

    volume = str(msg.get("volume") or "").strip()
    pages = str(msg.get("page") or msg.get("article-number") or "").strip()
    pages = re.sub(r"\s*[-\u2013\u2014]\s*", "-", pages)
    edition = normalize_edition(str(msg.get("edition-number") or ""))

    titles = msg.get("title") or []
    full_title = clean_raw_title(str(titles[0])) if isinstance(titles, list) and titles else ""

    raw_abstract = str(msg.get("abstract") or "").strip()
    abstract = ""
    if raw_abstract:
        abstract = re.sub(r"<[^>]+>", " ", raw_abstract)
        abstract = html.unescape(abstract)
        abstract = re.sub(r"^\s*Abstract\s*[:.]?\s*", "", abstract, flags=re.I)
        abstract = re.sub(r"\s+", " ", abstract).strip()[:1200]

    return {
        "doi": doi,
        "doc_type": "book" if is_book else "paper",
        "year": year,
        "first_author": first_author,
        "journal_full": "" if is_book else journal_full,
        "journal_short": "" if is_book else journal_short,
        "volume": "" if is_book else volume,
        "pages": "" if is_book else pages,
        "edition": edition,
        "full_title": full_title,
        "abstract": abstract,
    }


def _clean_journal_candidate(raw_j: str) -> str:
    """Bereinigt Rauschen und häufige OCR-Artefakte in erkannten Journal-Zeilen."""
    j = raw_j.strip(" /|;:,.-")
    # Typischer OCR-Fehler "Inter/ace" -> "Interface" vor Slash-Split reparieren
    j = re.sub(r"(?<=[A-Za-z])/(?=[a-z])", "f", j)
    if "/" in j:
        j = j.rsplit("/", 1)[-1].strip()
    j = re.sub(r"^.*?\bet\s+al\.\s*", "", j, flags=re.I).strip(" /|;:,.-")
    j = re.sub(r"^(?:Citation|Published in|Journal)\s*:\s*", "", j, flags=re.I).strip()
    j = re.sub(r"^\d+(?:-\d+)?\s+", "", j).strip()
    if j.isupper() and len(j) > 5:
        j = j.title()
    return j


def _fix_ocr_pages(raw_pages: str) -> str:
    """Bereinigt Seitenzahlen (inkl. fehlendem Bindestrich wie '637651' -> '637-651')."""
    p = re.sub(r"\s*[-\u2013\u2014\u2212\u00b7]\s*", "-", (raw_pages or "").strip())
    # OCR-Artefakt bei 6-stelligen Pergamon-Seitenbereichen wie "pp. 637651"
    if re.fullmatch(r"\d{6}", p):
        a, b = int(p[:3]), int(p[3:])
        if 100 <= a < b <= a + 80:
            return f"{a}-{b}"
    return p


def _extract_citation_from_text(text: str) -> dict[str, str]:
    """Sucht Journal, Volume, Jahr und Pages aus Zitierzeilen (Elsevier, AIP, Academic Press, Pergamon, ACS...)."""
    snippet = _slice_before_cutoff(text)
    patterns = (
        _CITE_ELSEVIER_RE,
        _CITE_AIP_RE,
        _CITE_PERGAMON_RE,
        _CITE_VOL_NO_YEAR_RE,
        _CITE_YEAR_FIRST_RE,
    )
    for pattern in patterns:
        for m in pattern.finditer(snippet):
            journal = _clean_journal_candidate(m.group("journal"))
            if len(journal) < 3 or re.search(
                r"\b(?:received|accepted|available|downloaded|fig\.|table|equation|copyright|printed|chapter)\b",
                journal,
                re.I,
            ):
                continue
            pages_raw = m.groupdict().get("pages") or ""
            return {
                "journal": journal,
                "volume": (m.group("vol") or "").strip(),
                "year": (m.group("year") or "").strip(),
                "pages": _fix_ocr_pages(pages_raw),
            }
    return {}


def _infer_page_range_from_document(raw: _PdfRawInfo, doi: str = "") -> str:
    """Ermittelt Seitenbereich (z.B. '138-145' oder '23-33') aus Start-/Endseite oder DOI."""
    if not raw.page_texts or raw.page_count <= 0 or raw.page_count >= 50:
        return ""

    # 1. Startseite aus Seite 1 (standalone Zahl nahe Anfang oder direkt über Footer)
    p1_lines = [ln.strip() for ln in raw.page_texts[0].splitlines() if ln.strip()]
    start_candidates: list[int] = []
    for ln in p1_lines[:6] + p1_lines[-6:]:
        if re.fullmatch(r"\d{1,5}", ln):
            val = int(ln)
            if 1 <= val <= 50000:
                start_candidates.append(val)

    # 2. Endseite aus letzter Seite
    if raw.last_page_text and start_candidates:
        last_lines = [ln.strip() for ln in raw.last_page_text.splitlines() if ln.strip()]
        end_candidates: list[int] = []
        for ln in last_lines[:6] + last_lines[-6:]:
            if re.fullmatch(r"\d{1,5}", ln):
                end_candidates.append(int(ln))
        for sp in start_candidates:
            expected_end = sp + raw.page_count - 1
            if expected_end in end_candidates:
                return f"{sp}-{expected_end}" if raw.page_count > 1 else str(sp)

    # 3. Fallback: DOI enthält explizite Startseite wie "...p23" (z.B. 10.5539/jmsr.v2n1p23)
    if doi:
        m_p = re.search(r"v\d+n\d+p(\d{1,5})$", doi, re.I)
        if m_p:
            sp = int(m_p.group(1))
            if raw.page_count > 1:
                return f"{sp}-{sp + raw.page_count - 1}"
            return str(sp)

    return ""


def _extract_title_and_author_by_layout(page_dict: dict[str, Any]) -> tuple[str, str]:
    """Extrahiert Titel (größte Schrift im oberen Seitenbereich) und Erstautor direkt darunter."""
    blocks = page_dict.get("blocks") or []
    page_height = float(page_dict.get("height") or 800.0)

    lines_info: list[tuple[float, float, float, str]] = []
    for b in blocks:
        if b.get("type") != 0:
            continue
        for line in b.get("lines") or []:
            spans = line.get("spans") or []
            if not spans:
                continue
            text = "".join(str(s.get("text", "")) for s in spans).strip()
            text = re.sub(r"\s+", " ", text)
            if not text:
                continue
            bbox = line.get("bbox") or (0, 0, 0, 0)
            y0, y1 = float(bbox[1]), float(bbox[3])
            sizes = [float(s.get("size", 0)) for s in spans if str(s.get("text", "")).strip()]
            max_size = max(sizes) if sizes else 0.0
            lines_info.append((y0, y1, max_size, text))

    if not lines_info:
        return "", ""

    upper = [ln for ln in lines_info if ln[0] < page_height * 0.55]
    title_candidates = [
        ln for ln in upper
        if len(ln[3]) >= 10
        and not _NON_TITLE_PATTERNS.match(ln[3].strip())
        and not re.match(r"^(?:http|doi:|www\.|\d+$)", ln[3], re.I)
    ]
    if not title_candidates:
        return "", ""

    plausible = [ln for ln in title_candidates if 10.5 <= ln[2] <= 28.0]
    pool = plausible or title_candidates
    best_size = max(ln[2] for ln in pool)

    title_lines = [ln for ln in pool if ln[2] >= best_size - 1.2]
    title_lines.sort(key=lambda x: x[0])

    grouped: list[tuple[float, float, float, str]] = []
    for ln in title_lines:
        if not grouped:
            grouped.append(ln)
        elif ln[0] - grouped[-1][1] <= max(best_size * 1.8, 24.0):
            grouped.append(ln)
        else:
            break

    title_text = clean_raw_title(" ".join(ln[3] for ln in grouped))
    title_bottom = grouped[-1][1] if grouped else 0.0

    author_surname = ""
    below = [
        ln for ln in lines_info
        if title_bottom - 2.0 <= ln[0] <= title_bottom + 75.0
        and ln[2] < best_size
        and len(ln[3]) >= 4
    ]
    below.sort(key=lambda x: x[0])
    for ln in below[:4]:
        txt = ln[3]
        if re.search(
            r"\b(?:Department|Deportment|Institute|University|Center|Centre|Received|Accepted|Abstract|http|doi:|@|Printed|Elsevier|Pergamon)\b",
            txt,
            re.I,
        ):
            continue
        candidate = _extract_first_author_from_line(txt)
        if candidate:
            author_surname = candidate
            break

    return title_text, author_surname


def _extract_edition_from_texts(texts: list[str]) -> str:
    """Sucht eine Auflagenangabe (z. B. 'Third Edition', '2. Auflage') in Buch-Frontseiten."""
    best_num = 0
    for txt in texts:
        for pat in _EDITION_PATTERNS:
            for m in pat.finditer(txt):
                norm = normalize_edition(m.group(0), include_first=False)
                if norm:
                    num = int(norm.split(".")[1])
                    if num > best_num:
                        best_num = num
    return f"Auf.{best_num}" if best_num >= 2 else ""


def _extract_book_year(texts: list[str]) -> str:
    """Extrahiert das Publikations-/Copyright-Jahr aus Buch-Impressum/Titelseiten."""
    years: list[int] = []
    for txt in texts:
        for m in _BOOK_COPYRIGHT_YEAR_RE.finditer(txt):
            y = int(m.group(1))
            if 1850 <= y <= 2099:
                years.append(y)
        # Library of Congress Zeile wie "QD506.04213 1987"
        for m_loc in re.finditer(r"\b[A-Z]{1,3}\d{2,4}\.\S+\s+((?:19|20)\d{2})\b", txt):
            years.append(int(m_loc.group(1)))
    if years:
        # Neuestes explizites Copyright-/Auflagenjahr aus dem Buch (z.B. 1983 bei 1963/1973/1983)
        return str(max(years))
    return ""


def _detect_is_book(
    raw: _PdfRawInfo,
    isbn: str,
    has_journal_citation: bool,
    crossref_data: dict[str, Any] | None,
) -> bool:
    """Erkennt zuverlässig, ob eine PDF ein Buch/Lehrbuch/Monographie statt eines Journal-Papers ist."""
    if crossref_data and crossref_data.get("doc_type") == "book":
        return True
    if crossref_data and crossref_data.get("journal_full"):
        return False
    if has_journal_citation:
        return False
    if raw.page_count >= 50:
        return True
    if isbn and raw.page_count >= 15:
        return True
    front_combined = "\n".join(raw.page_texts[:6])
    if raw.page_count >= 25 and _BOOK_PUBLISHER_RE.search(front_combined) and _extract_edition_from_texts(raw.page_texts[:6]):
        return True
    return False


def _is_valid_pdf_info_title(raw_title: str) -> bool:
    t = clean_raw_title(raw_title)
    if len(t) < 6:
        return False
    return not bool(_JUNK_PDF_TITLE_RE.match(t))


def extract_local_metadata(
    raw: _PdfRawInfo,
    custom_journals: dict[str, str] | None = None,
    doi: str = "",
) -> dict[str, str]:
    """Extrahiert Metadaten rein lokal (XMP -> PDF Info -> Zitierzeilen -> Layout -> Buch-Impressum)."""
    year = ""
    first_author = ""
    journal_full = ""
    journal_short = ""
    volume = ""
    pages = ""
    edition = ""
    full_title = ""

    # 1. XMP-Metadaten
    xmp = raw.xmp
    if xmp.get("title") and _is_valid_pdf_info_title(xmp["title"]):
        full_title = clean_raw_title(xmp["title"])
    if xmp.get("creator"):
        first_author = _extract_first_author_from_line(xmp["creator"])
    if xmp.get("publicationname"):
        journal_full = xmp["publicationname"]
    if xmp.get("volume"):
        volume = xmp["volume"]
    if xmp.get("pagerange"):
        pages = _fix_ocr_pages(xmp["pagerange"])
    elif xmp.get("startingpage"):
        sp = xmp["startingpage"]
        ep = xmp.get("endingpage", "")
        pages = f"{sp}-{ep}" if ep and ep != sp else sp
    for dkey in ("coverdate", "publicationdate"):
        if xmp.get(dkey):
            ym = re.search(r"\b((?:18|19|20)\d{2})\b", xmp[dkey])
            if ym:
                year = ym.group(1)
                break

    # 2. PDF Info-Dictionary
    info = raw.pdf_info
    if info.get("subject"):
        subj_cite = _extract_citation_from_text(info["subject"])
        journal_full = journal_full or subj_cite.get("journal", "")
        volume = volume or subj_cite.get("volume", "")
        year = year or subj_cite.get("year", "")
        pages = pages or subj_cite.get("pages", "")
    if not full_title and info.get("title") and _is_valid_pdf_info_title(info["title"]):
        full_title = clean_raw_title(info["title"])
    if not first_author and info.get("author"):
        auth_val = info["author"]
        if auth_val.lower() not in {"administrator", "admin", "user", "owner"}:
            first_author = _extract_first_author_from_line(auth_val)

    # 3. Zitierzeilen aus Front-Seiten (inkl. Footer auf Seite 1!)
    for p_idx in range(min(3, len(raw.page_texts))):
        cite = _extract_citation_from_text(raw.page_texts[p_idx])
        if cite:
            journal_full = journal_full or cite.get("journal", "")
            volume = volume or cite.get("volume", "")
            year = year or cite.get("year", "")
            pages = pages or cite.get("pages", "")
            if journal_full and volume and year and pages:
                break

    # Seitenbereich aus Seite 1 + letzter Seite ableiten, falls noch leer (z.B. Gregory 1981: 138-145)
    if not pages and raw.page_count < 50:
        pages = _infer_page_range_from_document(raw, doi=doi)

    # 4. Layout-Analyse (Schriftgrößen) auf der eigentlichen Artikel-Startseite
    article_page_idx = 1 if (raw.is_cover_page and len(raw.page_dicts) >= 2) else 0
    if article_page_idx < len(raw.page_dicts):
        layout_title, layout_author = _extract_title_and_author_by_layout(raw.page_dicts[article_page_idx])
        if not full_title and layout_title:
            full_title = layout_title
        if not first_author and layout_author:
            first_author = layout_author

    if (not full_title or not first_author) and raw.is_cover_page and raw.page_dicts:
        cov_title, cov_author = _extract_title_and_author_by_layout(raw.page_dicts[0])
        full_title = full_title or cov_title
        first_author = first_author or cov_author

    # 5. Running Header "Ahrend et al." / "Holzinger et al." als Fallback für Erstautor
    if not first_author:
        for p_idx in range(1, min(3, len(raw.page_texts))):
            m_auth = _RUNNING_AUTHOR_RE.search(raw.page_texts[p_idx])
            if m_auth:
                first_author = normalize_surname(m_auth.group(1))
                break

    # 6. arXiv-Erkennung
    if not journal_full:
        for p_idx in range(min(2, len(raw.page_texts))):
            m_arxiv = _ARXIV_RE.search(raw.page_texts[p_idx])
            if m_arxiv:
                journal_full = "arXiv"
                pages = pages or m_arxiv.group(1)
                if not year:
                    year = f"20{m_arxiv.group(1)[:2]}"
                break

    # 7. Buch-Spezifika (Auflage + Copyright-Jahr auf Seiten 1–8)
    isbn = extract_isbn(raw)
    edition = _extract_edition_from_texts(raw.page_texts[:8])
    if raw.page_count >= 40 or isbn:
        book_year = _extract_book_year(raw.page_texts[:8])
        if book_year:
            year = year or book_year
        # Bei 2-Autoren-Buch aus PDF-Info beide Nachnamen übernehmen (z.B. "Happel-Brenner")
        if info.get("author") and info["author"].lower() not in {"administrator", "admin", "user"}:
            all_auths = _extract_all_authors_from_line(info["author"])
            if len(all_auths) == 2:
                first_author = _format_book_authors(all_auths)

    # 8. Jahr-Fallback aus Text (accepted/published/Copyright VOR Received bevorzugen!)
    if not year and raw.page_texts:
        head_text = _slice_before_cutoff(raw.page_texts[article_page_idx])
        for ypat in (
            r"(?:published\s+online|available\s+online|published|accepted)[^\n]{0,45}\b((?:18|19|20)\d{2})\b",
            r"(?:\u00a9|copyright|\(c\))[^\n]{0,30}\b((?:18|19|20)\d{2})\b",
            r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+((?:18|19|20)\d{2})\b",
        ):
            ym = re.search(ypat, head_text, re.I)
            if ym:
                year = ym.group(1)
                break
    # PDF creationDate NUR für Nicht-Bücher und als allerletzter Notanker (bei Scans oft Jahrzehnte neuer!)
    if not year and raw.page_count < 40 and info.get("creationdate"):
        ym = re.search(r"D:((?:19|20)\d{2})", info["creationdate"])
        if ym:
            year = ym.group(1)

    journal_abbr = abbreviate_journal(journal_full, short_hint=journal_short, custom_overrides=custom_journals)

    return {
        "year": year,
        "first_author": first_author,
        "journal": journal_abbr,
        "journal_full": journal_full,
        "volume": volume,
        "pages": pages,
        "edition": edition,
        "isbn": isbn,
        "full_title": full_title,
    }


def _clean_extracted_prose(text: str) -> str:
    """Bereinigt Zeilenumbrüche und Worttrennungen im extrahierten Abstract."""
    if not text:
        return ""
    cleaned = re.sub(r"[-\u00ad\ufffd]\s*\r?\n\s*", "", text)
    cleaned = re.sub(r"\r?\n+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def extract_abstract_and_keywords(raw: _PdfRawInfo) -> tuple[str, list[str]]:
    """Extrahiert Abstract und Keywords aus der Artikel-Startseite der PDF."""
    if not raw.page_texts or raw.page_count >= 50:
        return "", []

    article_page_idx = 1 if (raw.is_cover_page and len(raw.page_texts) >= 2) else 0
    page_text = raw.page_texts[article_page_idx]
    abstract = ""
    keywords: list[str] = []

    kw_match = re.search(
        r"(?:^|\n)\s*Keywords?\s*:?\s*\n?([\s\S]{5,450}?)(?=\n\s*(?:A\s*B\s*S\s*T\s*R\s*A\s*C\s*T|Abstract|"
        r"1\.?\s*Introduction|I\.?\s*INTRODUCTION|Article\s+info|©|\u00a9|\n\s*\n))",
        page_text,
        re.I,
    )
    if kw_match:
        kw_block = kw_match.group(1).strip()
        raw_kws = re.split(r"[\n;,•·]+", kw_block)
        for k in raw_kws:
            k_clean = re.sub(r"\s+", " ", k).strip(" .-")
            if 2 <= len(k_clean) <= 60 and not re.search(r"(?:@|http|doi:|received|accepted)", k_clean, re.I):
                keywords.append(k_clean)
        keywords = keywords[:8]

    abs_match = re.search(
        r"(?:^|\n)\s*(?:A\s*B\s*S\s*T\s*R\s*A\s*C\s*T|Abstract|Summary|Zusammenfassung)\s*[:.]?\s*\n?"
        r"([\s\S]{60,2600}?)"
        r"(?=\n\s*(?:1\.?\s+Introduction|I\.?\s+INTRODUCTION|Keywords?\s*:?|©|\u00a9|&\s*20\d{2}|"
        r"Contents\s+lists|Corresponding\s+author|Abbreviations\s*:|https?://(?:dx\.)?doi\.org))",
        page_text,
        re.I,
    )
    if abs_match:
        abstract = _clean_extracted_prose(abs_match.group(1))

    if not abstract:
        aip_match = re.search(
            r"\([^)\n]{10,120}(?:published\s+online|accepted)[^)\n]{0,60}\)\s*\n"
            r"([\s\S]{60,2200}?)"
            r"(?=(?:©|\u00a9|VC\s*20\d{2}|\[https?://(?:dx\.)?doi\.org|\n\s*(?:1\.?\s+Introduction|I\.?\s+INTRODUCTION)))",
            page_text,
            re.I,
        )
        if aip_match:
            abstract = _clean_extracted_prose(aip_match.group(1))

    if len(abstract) > 1200:
        abstract = abstract[:1200].rsplit(" ", 1)[0]

    return abstract, keywords


def _build_llm_front_matter_text(raw: _PdfRawInfo, is_book: bool) -> str:
    """Stellt kompakten Text (Kopf-/Fußzeilen + Titelseite + Impressum) für die KI-Extraktion zusammen."""
    chunks: list[str] = []
    if is_book or raw.page_count >= 40:
        for idx, txt in enumerate(raw.page_texts[:8]):
            cleaned = txt.strip()
            if not cleaned:
                continue
            chunks.append(f"--- Page {idx + 1} ---\n{cleaned[:700]}")
            if sum(len(c) for c in chunks) >= 2100:
                break
    else:
        if raw.page_texts:
            p1 = raw.page_texts[0].strip()
            if len(p1) > 1300:
                # Kopf (Titel/Autoren) UND Fußzeile (Journal/Vol/Jahr/Seitenzahl!) behalten
                chunks.append(f"--- Page 1 (top) ---\n{p1[:850]}\n--- Page 1 (bottom) ---\n{p1[-450:]}")
            elif p1:
                chunks.append(f"--- Page 1 ---\n{p1}")
        if len(raw.page_texts) >= 2 and raw.page_texts[1].strip():
            chunks.append(f"--- Page 2 (top) ---\n{raw.page_texts[1].strip()[:450]}")
        if raw.last_page_text.strip():
            lp = raw.last_page_text.strip()
            chunks.append(f"--- Last page ({raw.page_count}) ---\n{lp[:180]}\n...\n{lp[-180:]}")
    return "\n".join(chunks)


def extract_fast_stage(
    pdf_path: Path,
    settings: AppSettings,
    custom_journals: dict[str, str] | None = None,
    config_store: ConfigStore | None = None,
) -> FastExtractionResult:
    """Stufe 1 (Fast Lane): Lokales PyMuPDF-Parsing, Crossref-DOI-Abfrage und sofortiger Regel-Titel.

    Blockiert nie auf der lokalen KI – Dateien ohne KI-Bedarf sind sofort fertig, und Dateien mit
    KI-Bedarf liefern sofort eine nutzbare Vorschau + kompakten Front-Matter-Text (~2 KB) für Stufe 2.
    """
    raw = _read_pdf_raw(pdf_path)
    doi = extract_doi(raw)

    crossref_data: dict[str, Any] | None = None
    if doi and settings.online_doi_lookup:
        crossref_data = fetch_crossref_metadata(
            doi,
            timeout=settings.crossref_timeout,
            config_store=config_store,
        )

    local_data = extract_local_metadata(raw, custom_journals=custom_journals, doi=doi)
    has_local_journal_cite = bool(local_data["journal_full"] and local_data["volume"])
    is_book = _detect_is_book(raw, local_data["isbn"], has_local_journal_cite, crossref_data)

    pdf_abstract, pdf_keywords = ("", []) if is_book else extract_abstract_and_keywords(raw)

    if crossref_data:
        year = crossref_data.get("year") or local_data["year"]
        first_author = crossref_data.get("first_author") or local_data["first_author"]
        journal_full = "" if is_book else (crossref_data.get("journal_full") or local_data["journal_full"])
        journal_short_hint = "" if is_book else (crossref_data.get("journal_short") or "")
        journal = (
            ""
            if is_book
            else (
                abbreviate_journal(
                    journal_full,
                    short_hint=journal_short_hint,
                    custom_overrides=custom_journals,
                )
                or local_data["journal"]
            )
        )
        volume = "" if is_book else (crossref_data.get("volume") or local_data["volume"])
        pages = "" if is_book else (crossref_data.get("pages") or local_data["pages"])
        edition = crossref_data.get("edition") or local_data["edition"]
        full_title = crossref_data.get("full_title") or local_data["full_title"]
        abstract = pdf_abstract or crossref_data.get("abstract", "")
        source = "Crossref (DOI)"
    else:
        year = local_data["year"]
        first_author = local_data["first_author"]
        journal_full = "" if is_book else local_data["journal_full"]
        journal = "" if is_book else local_data["journal"]
        volume = "" if is_book else local_data["volume"]
        pages = "" if is_book else local_data["pages"]
        edition = local_data["edition"]
        full_title = local_data["full_title"]
        abstract = pdf_abstract
        if raw.xmp:
            source = "PDF-Metadaten (Offline)"
        elif doi and settings.online_doi_lookup:
            source = "Heuristik (Crossref nicht erreichbar)"
        else:
            source = "Heuristik (Offline)"

    # Schneller regelbasierter Titel für sofortige Vorschau (0 ms, 0 MB RAM)
    rule_title, was_shortened, summarized_by = summarize_title_detailed(
        full_title,
        max_length=settings.max_title_length,
        abstract=abstract,
        keywords=pdf_keywords,
        local_llm_enabled=False,
    )

    meta = PaperMetadata(
        doc_type=DocumentType.BOOK if is_book else DocumentType.PAPER,
        year=year,
        first_author=first_author,
        journal=journal,
        journal_full=journal_full,
        volume=volume,
        pages=pages,
        edition=edition,
        isbn=local_data["isbn"],
        page_count=raw.page_count,
        title=rule_title,
        full_title=full_title,
        abstract=abstract,
        keywords=pdf_keywords,
        doi=doi,
        source=source,
        title_was_shortened=was_shortened,
        title_summarized_by=summarized_by,
    )
    meta.rebuild_warnings(settings=settings)

    ai_available = (
        settings.local_llm_enabled
        and is_runtime_ready()
        and is_model_ready(settings.local_llm_model_path)
    )
    needs_ai_extract = (
        ai_available
        and settings.local_llm_extract_metadata
        and (
            (not year or not first_author or not full_title)
            or (not is_book and (not journal or not volume or not pages))
            or (is_book and not edition and not crossref_data)
        )
    )
    needs_ai_title = ai_available and (
        (settings.always_summarize_from_abstract and bool(abstract.strip()))
        or (bool(full_title) and len(full_title) > settings.max_title_length)
    )
    front_text = _build_llm_front_matter_text(raw, is_book=is_book) if needs_ai_extract else ""

    return FastExtractionResult(
        metadata=meta,
        needs_ai_metadata=needs_ai_extract,
        needs_ai_title=needs_ai_title,
        front_matter_text=front_text,
        has_local_journal_cite=has_local_journal_cite,
        from_crossref=bool(crossref_data),
    )


def enrich_with_ai_stage(
    fast_result: FastExtractionResult,
    settings: AppSettings,
    custom_journals: dict[str, str] | None = None,
    *,
    allow_ai: bool = True,
) -> PaperMetadata:
    """Stufe 2 (AI Lane): Ergänzt fehlende Metadaten und/oder fasst lange Titel per Qwen3.5-2B zusammen."""
    meta = deepcopy(fast_result.metadata)
    if not allow_ai or not settings.local_llm_enabled:
        meta.rebuild_warnings(settings=settings)
        return meta

    is_book = meta.doc_type == DocumentType.BOOK

    if fast_result.needs_ai_metadata and fast_result.front_matter_text:
        ai_meta = LocalTitleLLM.extract_metadata_from_text(
            fast_result.front_matter_text,
            page_count=meta.page_count,
            hint_doc_type="book" if is_book else "paper",
            custom_model_path=settings.local_llm_model_path,
        )
        if ai_meta:
            filled_by_ai = False
            if (
                ai_meta.get("doc_type") == "book"
                and not fast_result.from_crossref
                and not fast_result.has_local_journal_cite
            ):
                is_book = True
                meta.doc_type = DocumentType.BOOK
            if not meta.year and ai_meta.get("year"):
                meta.year = ai_meta["year"]
                filled_by_ai = True
            if not meta.first_author and ai_meta.get("author"):
                raw_a = ai_meta["author"]
                meta.first_author = (
                    _format_book_authors(re.split(r"\s*[-,&/]\s*|\s+and\s+", raw_a))
                    if is_book
                    else normalize_surname(raw_a)
                )
                filled_by_ai = True
            if not meta.full_title and ai_meta.get("title"):
                meta.full_title = clean_raw_title(ai_meta["title"])
                meta.title = meta.full_title
                filled_by_ai = True
            if is_book:
                if not meta.edition and ai_meta.get("edition"):
                    ed = normalize_edition(ai_meta["edition"], include_first=False)
                    if ed:
                        meta.edition = ed
                        filled_by_ai = True
                meta.journal = ""
                meta.journal_full = ""
                meta.volume = ""
                meta.pages = ""
            else:
                if not meta.journal and ai_meta.get("journal"):
                    meta.journal_full = ai_meta["journal"]
                    meta.journal = abbreviate_journal(meta.journal_full, custom_overrides=custom_journals)
                    filled_by_ai = True
                if not meta.volume and ai_meta.get("volume"):
                    meta.volume = re.sub(r"[^0-9A-Za-z\-]", "", ai_meta["volume"])
                    filled_by_ai = True
                if not meta.pages and ai_meta.get("pages"):
                    meta.pages = _fix_ocr_pages(ai_meta["pages"])
                    filled_by_ai = True
            if filled_by_ai:
                meta.source = (
                    f"{meta.source} + Qwen3.5-2B" if fast_result.from_crossref else "Qwen3.5-2B (Lokal)"
                )

    wants_abstract_title = settings.always_summarize_from_abstract and bool(meta.abstract.strip())
    if wants_abstract_title or (
        meta.full_title and (fast_result.needs_ai_title or len(meta.full_title) > settings.max_title_length)
    ):
        short_title, was_shortened, summarized_by = summarize_title_detailed(
            meta.full_title,
            max_length=settings.max_title_length,
            abstract=meta.abstract,
            keywords=meta.keywords,
            local_llm_enabled=True,
            local_llm_use_abstract=settings.local_llm_use_abstract or wants_abstract_title,
            local_llm_model_path=settings.local_llm_model_path,
            always_use_abstract=wants_abstract_title,
        )
        meta.title = short_title
        meta.title_was_shortened = was_shortened
        meta.title_summarized_by = summarized_by

    meta.rebuild_warnings(settings=settings)
    return meta


def extract_paper_metadata(
    pdf_path: Path,
    settings: AppSettings,
    custom_journals: dict[str, str] | None = None,
    config_store: ConfigStore | None = None,
) -> PaperMetadata:
    """Vollständige Hybrid-Analyse einer PDF-Datei (Paper oder Buch) inkl. lokalem KI-Fallback."""
    fast = extract_fast_stage(
        pdf_path,
        settings=settings,
        custom_journals=custom_journals,
        config_store=config_store,
    )
    if not fast.needs_ai:
        return fast.metadata
    return enrich_with_ai_stage(fast, settings=settings, custom_journals=custom_journals, allow_ai=True)
