"""Hybrid-Metadatenextraktor: Lokale PDF-Analyse (PyMuPDF) + Crossref DOI-Lookup + Offline-Fallback."""

from __future__ import annotations

from dataclasses import dataclass, field
import html
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote
import xml.etree.ElementTree as ET

import pymupdf
import requests

from .config import ConfigStore
from .journals import abbreviate_journal
from .models import AppSettings, PaperMetadata
from .title_shortener import clean_raw_title, summarize_title_detailed

USER_AGENT = "RenamePaper/1.0 (https://github.com/renamepaper; mailto:renamepaper@local.invalid)"

# DOI-Muster (inkl. Schutz vor abgeschnittenen Zeichen am Zeilenumbruch)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>\]\)}{,;]+)", re.I)
_DOI_BROKEN_LINE_RE = re.compile(
    r"\b(10\.\d{4,9}/[^\s\"'<>\]\)}{,;]+[\.\-/])\s*\r?\n\s*([0-9A-Za-z][^\s\"'<>\]\)}{,;]{0,25})",
    re.I,
)
_ARXIV_RE = re.compile(r"\barXiv\s*:\s*(\d{4}\.\d{4,5}(?:v\d+)?)\b", re.I)

# Abschnitte auf Deckblättern / Artikeln, ab denen keine eigenen Metadaten mehr gesucht werden
_CUTOFF_HEADINGS_RE = re.compile(
    r"(?:^|\n)\s*(?:Related Articles|Articles You May Be Interested In|"
    r"References|Bibliography|Cited by|Additional information)\b",
    re.I,
)

# Deckblatt-Indikatoren (AIP, APS, ScienceDirect, ResearchGate, JSTOR)
_COVER_PAGE_INDICATORS_RE = re.compile(
    r"(?:Related Articles|Articles You May Be Interested In|View Table of Contents|"
    r"Export\s*\n?\s*Citation|View\s*\n?\s*Online|Downloaded\s+\d+\s+[A-Za-z]+\s+\d{4}|"
    r"ADVERTISEMENT|See discussions, stats, and author profiles)",
    re.I,
)

# Zitierzeilen-Muster verschiedener Verlage
# 1) Elsevier: "Journal of Magnetism and Magnetic Materials 381 (2015) 292–296"
_CITE_ELSEVIER_RE = re.compile(
    r"(?P<journal>[A-Za-z][A-Za-z &.:'\-]{3,85}?)\s+(?P<vol>\d{1,5})\s*\(\s*(?P<year>(?:19|20)\d{2})\s*\)\s*"
    r"(?P<pages>\d{1,6}\s*[-\u2013\u2014\u2212\u00b7]\s*\d{1,6}|[A-Za-z]?\d{4,7})",
)

# 2) AIP / APS / Standard: "Appl. Phys. Lett. 100, 153504 (2012)" oder "J. Appl. Phys. 114, 013908 (2013)"
_CITE_AIP_RE = re.compile(
    r"(?:Citation\s*:\s*)?(?P<journal>[A-Za-z][A-Za-z &.:'\-]{2,75}?)\s+(?P<vol>\d{1,5})\s*,\s*"
    r"(?P<pages>\d{1,6}\s*[-\u2013\u2014\u2212\u00b7]\s*\d{1,6}|[A-Za-z]?\d{4,7})\s*\(\s*(?P<year>(?:19|20)\d{2})\s*\)",
)

# 3) ACS / Nature / Springer: "Adv. Mater. 2011, 23, 5568-5573" oder "J. Am. Chem. Soc. 2020, 142, 1234"
_CITE_YEAR_FIRST_RE = re.compile(
    r"(?P<journal>[A-Za-z][A-Za-z &.:'\-]{2,75}?)\s+(?P<year>(?:19|20)\d{2})\s*,\s*"
    r"(?P<vol>\d{1,5})\s*,\s*(?P<pages>\d{1,6}\s*[-\u2013\u2014\u2212\u00b7]\s*\d{1,6}|[A-Za-z]?\d{4,7})",
)

# 4) Running Header mit Erstautor: "F. Ahrend et al. / Journal ..." oder "153504-2 Holzinger et al. Appl. Phys. Lett."
_RUNNING_AUTHOR_RE = re.compile(
    r"(?:^|\s)(?:[A-Z]\.\s*)*([A-Z][A-Za-z\u00C0-\u017F'\-]{1,30})\s+et\s+al\.",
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
    r"physical\s+review(?:\s+[a-z]+)?|available\s+online|open\s+access|advertisement)$",
    re.I,
)


@dataclass
class _PdfRawInfo:
    pdf_info: dict[str, str] = field(default_factory=dict)
    xmp: dict[str, str] = field(default_factory=dict)
    page_texts: list[str] = field(default_factory=list)
    page_dicts: list[dict[str, Any]] = field(default_factory=list)
    page_links: list[list[dict[str, Any]]] = field(default_factory=list)
    is_cover_page: bool = False


def clean_doi(raw_doi: str) -> str:
    """Normalisiert eine DOI und entfernt URL-Präfixe sowie Satzzeichen am Ende."""
    if not raw_doi:
        return ""
    doi = raw_doi.strip()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi, flags=re.I)
    doi = re.sub(r"^doi\s*:\s*", "", doi, flags=re.I)
    # Häufige angehängte Satzzeichen abschneiden
    doi = doi.rstrip(".,;:) ]}>'\"")
    # Balancierte Klammern prüfen (manche DOIs enthalten Klammern, z.B. S0003-6951(99)...)
    while doi.endswith(")") and doi.count(")") > doi.count("("):
        doi = doi[:-1]
    return doi.strip()


def normalize_surname(raw_name: str) -> str:
    """Extrahiert und normalisiert den Nachnamen des Erstautors."""
    if not raw_name:
        return ""
    name = html.unescape(raw_name)
    # Nachgestellte Affiliations-Marker (z.B. "F. Ahrend a,*", "F. Ahrend a,n", "M. Fohler a,b") zuerst entfernen
    name = re.sub(r"\s+[a-z](?:\s*,\s*[a-z*n\u2020\u2021]+)*\s*$", "", name)
    # Fußnoten-/Affiliationszeichen entfernen (z.B. "Dennis Holzinger1,2")
    name = re.sub(r"[\*\u2020\u2021\u00a7#]", "", name)
    name = re.sub(r"(?<=\w)\d+(?:,\d+)*", "", name)
    name = re.sub(r"\s+", " ", name).strip(" ,;.")
    name = re.sub(r"\s+[a-z]\s*$", "", name).strip(" ,;.")
    if not name:
        return ""

    # Format "Nachname, Vorname"
    if "," in name:
        candidate = name.split(",", 1)[0].strip()
    else:
        tokens = name.split()
        if not tokens:
            return ""
        # Suffixe wie Jr., Sr., III ignorieren
        while len(tokens) > 1 and tokens[-1].rstrip(".").lower() in {"jr", "sr", "ii", "iii", "iv", "phd", "md"}:
            tokens.pop()
        # Namenspartikel wie "van der Waals" erfassen
        surname_parts = [tokens[-1]]
        idx = len(tokens) - 2
        while idx >= 1 and tokens[idx].lower() in _SURNAME_PARTICLES:
            surname_parts.insert(0, tokens[idx])
            idx -= 1
        candidate = " ".join(surname_parts)

    candidate = candidate.strip(" ,;.")
    # ALL-CAPS Namen wie "AHREND" -> "Ahrend", gemischte wie "DeKieviet" oder "McCord" beibehalten
    if candidate.isupper() and len(candidate) > 2:
        candidate = "-".join(p.capitalize() for p in candidate.split("-"))
    return candidate


def _extract_first_author_from_line(author_line: str) -> str:
    """Extrahiert den Nachnamen des Erstautors aus einer Autorenzeile."""
    if not author_line:
        return ""
    line = re.sub(r"\s+", " ", author_line).strip()
    # Vor erstem Trenner splitten (Semikolon oder Komma nach Namen, nicht nach Affiliations-Superscript)
    # Zuerst Affiliations-Marker wie "a,*" oder "a,b" entfernen
    cleaned = re.sub(r"\s+[a-z](?:,[a-z*n]+)+", "", line)
    cleaned = re.sub(r"\s+[a-z]\b(?=\s*[,;])", "", cleaned)
    cleaned = re.sub(r"[\*\u2020\u2021\u00a7]", "", cleaned)
    cleaned = re.sub(r"(?<=[A-Za-z\u00C0-\u017F])\d+(?:,\d+)*", "", cleaned)

    # Nach Semikolon, Komma oder " and " splitten
    parts = re.split(r"\s*;\s*|\s*,\s*|\s+and\s+|\s*&\s*", cleaned)
    for part in parts:
        p = part.strip()
        # Muss mindestens ein Wort mit >= 2 Buchstaben enthalten (nicht nur "a" oder "1")
        if re.search(r"[A-Za-z\u00C0-\u017F]{2,}", p):
            surname = normalize_surname(p)
            if surname and len(surname) >= 2:
                return surname
    return ""


def _parse_xmp_xml(xml_str: str) -> dict[str, str]:
    """Parst gängige PRISM / Dublin Core / PDFX Felder aus XMP-Metadaten."""
    if not xml_str or not xml_str.strip():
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
        # Attribute prüfen (oft prism:doi="..." direkt am rdf:Description)
        for attr_k, attr_v in elem.attrib.items():
            alname = _local_name(attr_k)
            val = (attr_v or "").strip()
            if val and alname in {
                "doi", "publicationname", "volume", "startingpage", "endingpage",
                "pagerange", "coverdate", "publicationdate", "issn",
            }:
                result.setdefault(alname, val)

        # Text-Inhalte und rdf:Seq / rdf:Alt Listen prüfen
        text = (elem.text or "").strip()
        if lname in {
            "doi", "publicationname", "volume", "startingpage", "endingpage",
            "pagerange", "coverdate", "publicationdate", "identifier",
        } and text:
            if lname == "identifier":
                if "10." in text:
                    result.setdefault("doi", text)
            else:
                result.setdefault(lname, text)
        elif lname in {"title", "creator"}:
            # Ersten <li>-Eintrag suchen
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
    """Liest Metadaten, XMP, Text, Layout und Links der ersten 2 Seiten lokal aus."""
    raw = _PdfRawInfo()
    with pymupdf.open(pdf_path) as doc:
        meta = doc.metadata or {}
        raw.pdf_info = {str(k).lower(): str(v).strip() for k, v in meta.items() if v}
        try:
            xml_meta = doc.get_xml_metadata()
            if xml_meta:
                raw.xmp = _parse_xmp_xml(xml_meta)
        except Exception:
            pass

        max_pages = min(len(doc), 3)
        for idx in range(max_pages):
            page = doc[idx]
            raw.page_texts.append(page.get_text("text") or "")
            raw.page_dicts.append(page.get_text("dict") or {})
            try:
                raw.page_links.append(page.get_links() or [])
            except Exception:
                raw.page_links.append([])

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


def extract_doi(raw: _PdfRawInfo) -> str:
    """Sucht gezielt die eigene DOI des Artikels (ohne DOIs aus Related Articles / Referenzen)."""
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

    # 3. Hyperlinks auf Seite 1 und 2 (vermeidet umbrochene DOIs im Text!)
    link_dois_by_page: list[list[str]] = []
    for p_idx in range(min(2, len(raw.page_links))):
        page_dois: list[str] = []
        # Bei Deckblättern (Seite 1) nur obere Hälfte bevorzugen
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
            # Bei Cover-Page auf Seite 1 Links im unteren Bereich (Related Articles) ignorieren
            if raw.is_cover_page and p_idx == 0:
                rect = link.get("from")
                if rect is not None and getattr(rect, "y0", 0) > page_height * 0.45:
                    continue
            if doi not in page_dois:
                page_dois.append(doi)
        link_dois_by_page.append(page_dois)

    # Wenn dieselbe DOI sowohl auf Seite 1 als auch Seite 2 verlinkt ist -> höchste Sicherheit!
    if len(link_dois_by_page) >= 2:
        common = [d for d in link_dois_by_page[0] if d in link_dois_by_page[1]]
        if common:
            return common[0]
    for page_dois in link_dois_by_page:
        if page_dois:
            return page_dois[0]

    # 4. Textsuche auf Seite 1 (vor Related Articles/References) und Seite 2
    for p_idx in range(min(2, len(raw.page_texts))):
        snippet = _slice_before_cutoff(raw.page_texts[p_idx])
        # Zuerst nach umbrochener DOI schauen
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

    return ""


def fetch_crossref_metadata(
    doi: str,
    timeout: float = 8.0,
    config_store: ConfigStore | None = None,
) -> dict[str, Any] | None:
    """Fragt Metadaten für genau eine DOI bei der Crossref-API ab (mit lokalem Cache)."""
    norm_doi = clean_doi(doi)
    if not norm_doi:
        return None

    cache_key = norm_doi.lower()
    if config_store is not None:
        cached = config_store.load_doi_cache().get(cache_key)
        if isinstance(cached, dict) and cached:
            return cached

    url = f"https://api.crossref.org/works/{quote(norm_doi, safe='')}"
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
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
    """Wandelt eine Crossref-API-Antwort in kompakte, saubere Felder um."""
    # Jahr (bevorzugt Druckveröffentlichung -> issued -> online -> created)
    year = ""
    for date_key in ("published-print", "issued", "published-online", "published", "created"):
        part = msg.get(date_key)
        if isinstance(part, dict):
            dp = part.get("date-parts")
            if isinstance(dp, list) and dp and isinstance(dp[0], list) and dp[0]:
                y = str(dp[0][0])
                if re.fullmatch(r"(?:19|20)\d{2}", y):
                    year = y
                    break

    # Erstautor
    first_author = ""
    authors = msg.get("author")
    if isinstance(authors, list) and authors:
        a0 = authors[0]
        if isinstance(a0, dict):
            if a0.get("family"):
                first_author = normalize_surname(str(a0["family"]))
            elif a0.get("name"):
                first_author = normalize_surname(str(a0["name"]))
            elif a0.get("literal"):
                first_author = normalize_surname(str(a0["literal"]))

    # Journal & Kurzform
    container = msg.get("container-title") or []
    short_container = msg.get("short-container-title") or []
    journal_full = clean_raw_title(str(container[0])) if isinstance(container, list) and container else ""
    journal_short = clean_raw_title(str(short_container[0])) if isinstance(short_container, list) and short_container else ""

    # Volume & Pages / Article-Number
    volume = str(msg.get("volume") or "").strip()
    pages = str(msg.get("page") or msg.get("article-number") or "").strip()
    pages = re.sub(r"\s*[-\u2013\u2014]\s*", "-", pages)

    # Titel
    titles = msg.get("title") or []
    full_title = clean_raw_title(str(titles[0])) if isinstance(titles, list) and titles else ""

    # Abstract (falls von Crossref als JATS-XML geliefert)
    raw_abstract = str(msg.get("abstract") or "").strip()
    abstract = ""
    if raw_abstract:
        abstract = re.sub(r"<[^>]+>", " ", raw_abstract)
        abstract = html.unescape(abstract)
        abstract = re.sub(r"^\s*Abstract\s*[:.]?\s*", "", abstract, flags=re.I)
        abstract = re.sub(r"\s+", " ", abstract).strip()[:1200]

    return {
        "doi": doi,
        "year": year,
        "first_author": first_author,
        "journal_full": journal_full,
        "journal_short": journal_short,
        "volume": volume,
        "pages": pages,
        "full_title": full_title,
        "abstract": abstract,
    }


def _clean_journal_candidate(raw_j: str) -> str:
    """Bereinigt Rauschen am Anfang einer erkannten Journal-Zeile (z.B. 'F. Ahrend et al. / ...')."""
    j = raw_j.strip(" /|;:,.-")
    # Running Header wie "F. Ahrend et al. / Journal of ..." abtrennen
    if "/" in j:
        j = j.rsplit("/", 1)[-1].strip()
    j = re.sub(r"^.*?\bet\s+al\.\s*", "", j, flags=re.I).strip(" /|;:,.-")
    j = re.sub(r"^(?:Citation|Published in|Journal)\s*:\s*", "", j, flags=re.I).strip()
    # Führende Seitenzahl-Reste wie "296 " entfernen
    j = re.sub(r"^\d+(?:-\d+)?\s+", "", j).strip()
    # Großgeschriebene Header wie "APPLIED PHYSICS LETTERS" -> Title Case für sauberes Matching
    if j.isupper() and len(j) > 5:
        j = j.title()
    return j


def _extract_citation_from_text(text: str) -> dict[str, str]:
    """Sucht Journal, Volume, Jahr und Pages aus Zitierzeilen (Elsevier, AIP, APS, ACS...)."""
    snippet = _slice_before_cutoff(text)
    for pattern in (_CITE_ELSEVIER_RE, _CITE_AIP_RE, _CITE_YEAR_FIRST_RE):
        for m in pattern.finditer(snippet):
            journal = _clean_journal_candidate(m.group("journal"))
            if len(journal) < 3 or re.search(r"\b(?:received|accepted|available|downloaded|fig\.|table|equation)\b", journal, re.I):
                continue
            pages = re.sub(r"\s*[-\u2013\u2014\u2212\u00b7]\s*", "-", m.group("pages").strip())
            return {
                "journal": journal,
                "volume": m.group("vol").strip(),
                "year": m.group("year").strip(),
                "pages": pages,
            }
    return {}


def _extract_title_and_author_by_layout(page_dict: dict[str, Any]) -> tuple[str, str]:
    """Extrahiert Titel (größte Schrift im oberen Seitenbereich) und Erstautor direkt darunter."""
    blocks = page_dict.get("blocks") or []
    page_height = float(page_dict.get("height") or 800.0)

    lines_info: list[tuple[float, float, float, str]] = []  # (y0, y1, max_font_size, text)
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
            # Haupt-Schriftgröße (gewichteter Durchschnitt / Maximum nicht-leerer Spans)
            sizes = [float(s.get("size", 0)) for s in spans if str(s.get("text", "")).strip()]
            max_size = max(sizes) if sizes else 0.0
            lines_info.append((y0, y1, max_size, text))

    if not lines_info:
        return "", ""

    # Kandidaten in den oberen 55% der Seite suchen
    upper = [ln for ln in lines_info if ln[0] < page_height * 0.55]
    title_candidates = [
        ln for ln in upper
        if len(ln[3]) >= 12
        and not _NON_TITLE_PATTERNS.match(ln[3].strip())
        and not re.match(r"^(?:http|doi:|www\.|\d+$)", ln[3], re.I)
    ]
    if not title_candidates:
        return "", ""

    # Größte Schriftgröße finden (aber extreme Logo-Riesenschrift > 28pt wie "AIP" ignorieren)
    plausible = [ln for ln in title_candidates if 10.5 <= ln[2] <= 26.0]
    pool = plausible or title_candidates
    best_size = max(ln[2] for ln in pool)

    # Alle aufeinanderfolgenden Zeilen mit nahezu gleicher Schriftgröße zusammenfassen
    title_lines = [ln for ln in pool if ln[2] >= best_size - 1.2]
    title_lines.sort(key=lambda x: x[0])

    grouped: list[tuple[float, float, float, str]] = []
    for ln in title_lines:
        if not grouped:
            grouped.append(ln)
        elif ln[0] - grouped[-1][1] <= max(best_size * 1.6, 22.0):
            grouped.append(ln)
        else:
            break

    title_text = clean_raw_title(" ".join(ln[3] for ln in grouped))
    title_bottom = grouped[-1][1] if grouped else 0.0

    # Erstautor in den Zeilen direkt unter dem Titel suchen (max. ~75pt Abstand)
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
        if re.search(r"\b(?:Department|Institute|University|Center|Centre|Received|Accepted|Abstract|http|doi:|@)\b", txt, re.I):
            continue
        candidate = _extract_first_author_from_line(txt)
        if candidate:
            author_surname = candidate
            break

    return title_text, author_surname


def extract_local_metadata(
    raw: _PdfRawInfo,
    custom_journals: dict[str, str] | None = None,
) -> dict[str, str]:
    """Extrahiert Metadaten rein lokal (XMP -> PDF Info -> Zitierzeilen -> Layout)."""
    year = ""
    first_author = ""
    journal_full = ""
    journal_short = ""
    volume = ""
    pages = ""
    full_title = ""

    # 1. XMP-Metadaten
    xmp = raw.xmp
    if xmp.get("title"):
        full_title = clean_raw_title(xmp["title"])
    if xmp.get("creator"):
        first_author = _extract_first_author_from_line(xmp["creator"])
    if xmp.get("publicationname"):
        journal_full = xmp["publicationname"]
    if xmp.get("volume"):
        volume = xmp["volume"]
    if xmp.get("pagerange"):
        pages = re.sub(r"\s*[-\u2013\u2014]\s*", "-", xmp["pagerange"])
    elif xmp.get("startingpage"):
        sp = xmp["startingpage"]
        ep = xmp.get("endingpage", "")
        pages = f"{sp}-{ep}" if ep and ep != sp else sp
    for dkey in ("coverdate", "publicationdate"):
        if xmp.get(dkey):
            ym = re.search(r"\b((?:19|20)\d{2})\b", xmp[dkey])
            if ym:
                year = ym.group(1)
                break

    # 2. PDF Info-Dictionary (z. B. Elsevier-Subject enthält Journal, Vol, Jahr, Seiten!)
    info = raw.pdf_info
    if info.get("subject"):
        subj_cite = _extract_citation_from_text(info["subject"])
        journal_full = journal_full or subj_cite.get("journal", "")
        volume = volume or subj_cite.get("volume", "")
        year = year or subj_cite.get("year", "")
        pages = pages or subj_cite.get("pages", "")
    if not full_title and info.get("title"):
        t = clean_raw_title(info["title"])
        if len(t) >= 8 and not re.match(r"^(?:untitled|microsoft\s+word|document|main|1-s2\.0-)", t, re.I):
            full_title = t
    if not first_author and info.get("author"):
        first_author = _extract_first_author_from_line(info["author"])

    # 3. Zitierzeilen aus Seite 1 und Seite 2 (Deckblatt + Artikelkopf/-fußzeile)
    for p_idx in range(min(3, len(raw.page_texts))):
        cite = _extract_citation_from_text(raw.page_texts[p_idx])
        if cite:
            journal_full = journal_full or cite.get("journal", "")
            volume = volume or cite.get("volume", "")
            year = year or cite.get("year", "")
            pages = pages or cite.get("pages", "")
            if journal_full and volume and year and pages:
                break

    # 4. Layout-Analyse (Schriftgrößen) auf der eigentlichen Artikel-Startseite
    article_page_idx = 1 if (raw.is_cover_page and len(raw.page_dicts) >= 2) else 0
    if article_page_idx < len(raw.page_dicts):
        layout_title, layout_author = _extract_title_and_author_by_layout(raw.page_dicts[article_page_idx])
        if not full_title and layout_title:
            full_title = layout_title
        if not first_author and layout_author:
            first_author = layout_author

    # Falls Deckblatt-Titel sauberer war und Artikel-Seite nichts lieferte
    if (not full_title or not first_author) and raw.is_cover_page and raw.page_dicts:
        cov_title, cov_author = _extract_title_and_author_by_layout(raw.page_dicts[0])
        full_title = full_title or cov_title
        first_author = first_author or cov_author

    # 5. Running Header "Ahrend et al." / "Holzinger et al." als starker Fallback für Erstautor
    if not first_author:
        for p_idx in range(1, min(3, len(raw.page_texts))):
            m_auth = _RUNNING_AUTHOR_RE.search(raw.page_texts[p_idx])
            if m_auth:
                first_author = normalize_surname(m_auth.group(1))
                break

    # 6. arXiv-Erkennung als Journal-Fallback für Preprints
    if not journal_full:
        for p_idx in range(min(2, len(raw.page_texts))):
            m_arxiv = _ARXIV_RE.search(raw.page_texts[p_idx])
            if m_arxiv:
                journal_full = "arXiv"
                pages = pages or m_arxiv.group(1)
                if not year:
                    y2 = m_arxiv.group(1)[:2]
                    year = f"20{y2}"
                break

    # 7. Jahr-Fallback aus Text (Copyright / Published online / CreationDate)
    if not year and raw.page_texts:
        head_text = _slice_before_cutoff(raw.page_texts[article_page_idx])
        for ypat in (
            r"(?:published\s+online|available\s+online|accepted)[^\n]{0,40}\b((?:19|20)\d{2})\b",
            r"(?:\u00a9|copyright|\(c\))\s*((?:19|20)\d{2})\b",
            r"\b((?:19|20)\d{2})\b",
        ):
            ym = re.search(ypat, head_text, re.I)
            if ym:
                year = ym.group(1)
                break
    if not year and info.get("creationdate"):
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
        "full_title": full_title,
    }


def _clean_extracted_prose(text: str) -> str:
    """Bereinigt Zeilenumbrüche und Worttrennungen im extrahierten Abstract."""
    if not text:
        return ""
    # Silbentrennung am Zeilenende wieder zusammenfügen ("perfor-\nmance" oder "perfor\ufffd\nmance")
    cleaned = re.sub(r"[-\u00ad\ufffd]\s*\r?\n\s*", "", text)
    cleaned = re.sub(r"\r?\n+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def extract_abstract_and_keywords(raw: _PdfRawInfo) -> tuple[str, list[str]]:
    """Extrahiert Abstract und Keywords aus der Artikel-Startseite der PDF."""
    if not raw.page_texts:
        return "", []

    article_page_idx = 1 if (raw.is_cover_page and len(raw.page_texts) >= 2) else 0
    page_text = raw.page_texts[article_page_idx]
    abstract = ""
    keywords: list[str] = []

    # 1. Keywords extrahieren (z. B. Elsevier "Keywords:\nIndoor air quality\nCarbon dioxide...")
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

    # 2. Expliziter Abstract-Block ("ABSTRACT", "Abstract", "Summary", "Zusammenfassung")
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

    # 3. Unmarkierter Abstract (typisch für AIP / APS / Nature: zwischen "(Received ... published online ...)" und Copyright/Introduction)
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


def extract_paper_metadata(
    pdf_path: Path,
    settings: AppSettings,
    custom_journals: dict[str, str] | None = None,
    config_store: ConfigStore | None = None,
) -> PaperMetadata:
    """Vollständige Hybrid-Analyse einer PDF-Datei inkl. Abstract-Extraktion und lokalem KI-Titelkürzer."""
    raw = _read_pdf_raw(pdf_path)
    doi = extract_doi(raw)

    crossref_data: dict[str, Any] | None = None
    if doi and settings.online_doi_lookup:
        crossref_data = fetch_crossref_metadata(
            doi,
            timeout=settings.crossref_timeout,
            config_store=config_store,
        )

    local_data = extract_local_metadata(raw, custom_journals=custom_journals)
    pdf_abstract, pdf_keywords = extract_abstract_and_keywords(raw)

    if crossref_data:
        year = crossref_data.get("year") or local_data["year"]
        first_author = crossref_data.get("first_author") or local_data["first_author"]
        journal_full = crossref_data.get("journal_full") or local_data["journal_full"]
        journal_short_hint = crossref_data.get("journal_short") or ""
        journal = abbreviate_journal(
            journal_full,
            short_hint=journal_short_hint,
            custom_overrides=custom_journals,
        ) or local_data["journal"]
        volume = crossref_data.get("volume") or local_data["volume"]
        pages = crossref_data.get("pages") or local_data["pages"]
        full_title = crossref_data.get("full_title") or local_data["full_title"]
        abstract = pdf_abstract or crossref_data.get("abstract", "")
        source = "Crossref (DOI)"
    else:
        year = local_data["year"]
        first_author = local_data["first_author"]
        journal_full = local_data["journal_full"]
        journal = local_data["journal"]
        volume = local_data["volume"]
        pages = local_data["pages"]
        full_title = local_data["full_title"]
        abstract = pdf_abstract
        if raw.xmp:
            source = "PDF-Metadaten (Offline)"
        elif doi and settings.online_doi_lookup:
            source = "Heuristik (Crossref nicht erreichbar)"
        else:
            source = "Heuristik (Offline)"

    short_title, was_shortened, summarized_by = summarize_title_detailed(
        full_title,
        max_length=settings.max_title_length,
        abstract=abstract,
        keywords=pdf_keywords,
        local_llm_enabled=settings.local_llm_enabled,
        local_llm_use_abstract=settings.local_llm_use_abstract,
        local_llm_model_path=settings.local_llm_model_path,
    )

    meta = PaperMetadata(
        year=year,
        first_author=first_author,
        journal=journal,
        journal_full=journal_full,
        volume=volume,
        pages=pages,
        title=short_title,
        full_title=full_title,
        abstract=abstract,
        keywords=pdf_keywords,
        doi=doi,
        source=source,
        title_was_shortened=was_shortened,
        title_summarized_by=summarized_by,
    )
    meta.rebuild_warnings()
    return meta
