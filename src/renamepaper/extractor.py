"""Hybrid-Metadatenextraktor für Paper & Bücher:
Lokale PDF-Analyse (PyMuPDF) + DOI/PII (Crossref) + arXiv-API + ISBN (DNB / Open Library) + lokaler KI-Fallback.
"""

from __future__ import annotations

from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass, field
import html
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any
import unicodedata
from urllib.parse import parse_qs, quote, unquote, urlparse
import xml.etree.ElementTree as ET

import pymupdf
import requests

from . import __version__
from .applog import describe_error, log
from .config import ConfigStore
from .errors import PdfReadError
from .file_lock import win_io_path
from .formatter import detect_document_language
from .journals import abbreviate_journal
from .local_llm import (
    DEFAULT_MODEL_KEY,
    LocalTitleLLM,
    get_default_model_path,
    infer_model_short_name,
    is_model_ready,
    is_runtime_ready,
    normalize_model_key,
    take_ai_failure,
    take_token_limit_state,
)
from .models import AppSettings, DocumentType, PaperMetadata, normalize_document_date, normalize_edition
from .title_shortener import clean_raw_title, summarize_title_detailed

USER_AGENT = f"ReNamePaper/{__version__} (https://github.com/YahyaShubbak/reNamePaper)"
_MAX_XMP_BYTES = 512 * 1024
_MAX_DNB_XML_BYTES = 256 * 1024
_MAX_ARXIV_XML_BYTES = 256 * 1024


class _RateLimiter:
    """Hält Mindestabstand und Pausen eines Online-Dienstes ein, auch über mehrere Analysen hinweg."""

    def __init__(self, min_interval_sec: float, *, slot_timeout: float | None = None) -> None:
        self._lock = threading.Lock()
        self._min_interval = min_interval_sec
        self._next_allowed = 0.0
        self._paused_until = 0.0
        self._blocked_until = 0.0
        # Höchstens eine gleichzeitige Verbindung; nach slot_timeout geht es auch ohne freien Platz weiter
        self.slot = threading.Semaphore(1)
        self.slot_timeout = slot_timeout

    def _reserve(self, earliest: float) -> float:
        turn = max(earliest, self._next_allowed)
        self._next_allowed = turn + self._min_interval
        return turn

    def wait(self) -> None:
        with self._lock:
            turn = self._reserve(time.monotonic())
        while True:
            remaining = turn - time.monotonic()
            if remaining > 0:
                _ensure_online_allowed()
                time.sleep(min(remaining, 0.5))
                continue
            with self._lock:
                if time.monotonic() >= self._paused_until:
                    return
                # Während des Wartens kam eine Pause dazu: neu anstellen
                turn = self._reserve(self._paused_until)

    def backoff(self, seconds: float) -> None:
        with self._lock:
            self._paused_until = max(self._paused_until, time.monotonic() + max(0.5, seconds))

    def block(self, seconds: float) -> None:
        """Der Dienst lehnt weiter ab: bis dahin gar nicht mehr fragen, statt jede Datei warten zu lassen."""
        with self._lock:
            self._blocked_until = time.monotonic() + min(max(30.0, seconds), 600.0)

    @property
    def is_blocked(self) -> bool:
        with self._lock:
            return time.monotonic() < self._blocked_until


# Crossref erlaubt 5 Anfragen pro Sekunde und eine gleichzeitig (Antwort-Header x-rate-limit-limit, x-concurrency-limit)
_CROSSREF_LIMITER = _RateLimiter(0.22, slot_timeout=2.0)
_DNB_LIMITER = _RateLimiter(0.3, slot_timeout=2.0)
_OPENLIBRARY_LIMITER = _RateLimiter(0.3, slot_timeout=2.0)
# Nutzungsregeln (info.arxiv.org/help/api/tou.html): eine Anfrage alle drei Sekunden, eine Verbindung gleichzeitig
_ARXIV_LIMITER = _RateLimiter(3.0)
_ONLINE_ATTEMPTS = 3
_MAX_RETRY_WAIT_SEC = 30.0
_MAX_JSON_BYTES = 5 * 1024 * 1024  # Crossref liefert bei Übersichtsartikeln Tausende Literaturangaben mit
_CACHE_RETRY_AFTER_SEC = 7 * 24 * 3600.0  # Unvollständige Angaben (z. B. „online first“) nach einer Woche neu abfragen
# PyMuPDF / MuPDF ist nicht thread-sicher (paralleles fitz.open führt bei mehreren Threads zu C-Crashes)
_PYMUPDF_LOCK = threading.Lock()

# Ohne eingebettete Bilder: Sie werden nicht gebraucht, kosten bei Scans aber Sekunden und blockieren die Oberfläche
_TEXT_DICT_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES

# Einstellungen der Analyse, die im aktuellen Thread läuft
_current_analysis = threading.local()


class _OnlineDisabledError(requests.RequestException):
    """Die Online-Abfrage wurde während der Analyse abgeschaltet."""


class _OnlineUnavailableError(requests.RequestException):
    """Der Dienst nimmt gerade keine Anfragen an oder liefert unbrauchbar viel."""


def _ensure_online_allowed() -> None:
    settings = getattr(_current_analysis, "settings", None)
    if settings is not None and not settings.online_doi_lookup:
        raise _OnlineDisabledError("online lookup disabled")


def _http_get(url: str, *, max_bytes: int = _MAX_JSON_BYTES, **kwargs: Any) -> requests.Response:
    """Wie requests.get, aber mit Größenlimit und nicht mehr, sobald der Nutzer „Online“ abschaltet."""
    _ensure_online_allowed()
    host = urlparse(url).netloc
    try:
        resp = requests.get(url, stream=True, **kwargs)
        # Erst lesen, dann prüfen hieße: eine fehlerhafte Antwort füllt den Speicher
        body = bytearray()
        for chunk in resp.iter_content(64 * 1024):
            body += chunk
            if len(body) > max_bytes:
                resp.close()
                raise _OnlineUnavailableError(f"response larger than {max_bytes} bytes")
        resp._content = bytes(body)
    except requests.RequestException as exc:
        log.warning("Online-Abfrage bei %s fehlgeschlagen: %s", host, describe_error(exc))
        _current_analysis.online_failed = True
        raise
    # 404 heißt nur: dort nicht verzeichnet
    if resp.status_code not in (200, 404):
        log.warning("Online-Abfrage bei %s: HTTP %s", host, resp.status_code)
        if resp.status_code in (403, 408, 429) or resp.status_code >= 500:
            _current_analysis.online_failed = True
    return resp


def _retry_after(resp: requests.Response, attempt: int) -> float:
    try:
        return max(0.0, float(resp.headers.get("Retry-After", "")))
    except ValueError:
        return 2.0 * attempt


def _polite_get(limiter: _RateLimiter, url: str, **kwargs: Any) -> requests.Response:
    """Fragt einen Dienst innerhalb seiner Regeln ab und versucht es bei HTTP 429 und 503 später erneut."""
    if limiter.is_blocked:
        _current_analysis.online_failed = True
        raise _OnlineUnavailableError("service is rate limiting")
    failed_before = getattr(_current_analysis, "online_failed", False)
    for attempt in range(1, _ONLINE_ATTEMPTS + 1):
        acquired = limiter.slot.acquire(timeout=limiter.slot_timeout)
        try:
            limiter.wait()
            resp = _http_get(url, **kwargs)
        finally:
            if acquired:
                limiter.slot.release()
        if resp.status_code not in (429, 503):
            if attempt > 1 and resp.status_code in (200, 404):
                _current_analysis.online_failed = failed_before
            break
        pause = _retry_after(resp, attempt)
        if attempt == _ONLINE_ATTEMPTS or pause > _MAX_RETRY_WAIT_SEC:
            limiter.block(pause)
            break
        limiter.backoff(pause)
    return resp


def _is_complete_record(record: dict[str, Any]) -> bool:
    fields = ["year", "first_author", "full_title"]
    if record.get("doc_type") != "book" and not record.get("arxiv_id"):
        fields += ["journal_full", "volume", "pages"]
    return all(record.get(f) for f in fields)


def _cached_record(store: ConfigStore | None, key: str) -> tuple[dict[str, Any] | None, bool]:
    """Gespeicherter Datensatz und ob er ohne neue Abfrage gilt."""
    entry = store.load_doi_cache().get(key) if store is not None else None
    if not isinstance(entry, dict) or not entry:
        return None, False
    record = {k: v for k, v in entry.items() if k != "_cached_at"}
    cached_at = entry.get("_cached_at")
    age = time.time() - cached_at if isinstance(cached_at, (int, float)) else math.inf
    usable = _is_complete_record(record) or 0 <= age < _CACHE_RETRY_AFTER_SEC
    return record, usable and not getattr(_current_analysis, "refresh", False)


def _store_record(store: ConfigStore | None, key: str, record: dict[str, Any]) -> None:
    if store is None:
        return
    try:
        store.save_doi_cache_entry(key, {**record, "_cached_at": round(time.time())})
    except OSError as exc:
        log.warning("Zwischenspeicher nicht geschrieben: %s", describe_error(exc))


@dataclass
class FastExtractionResult:
    """Zwischenergebnis aus Stufe 1 (schnelle PyMuPDF-, DOI- & ISBN-Analyse ohne lokale KI)."""

    metadata: PaperMetadata
    needs_ai_metadata: bool = False
    needs_ai_title: bool = False
    front_matter_text: str = ""
    has_local_journal_cite: bool = False
    has_academic_markers: bool = False
    non_academic_hint: bool = False
    from_crossref: bool = False
    from_verified_online: bool = False

    @property
    def needs_ai(self) -> bool:
        return self.needs_ai_metadata or self.needs_ai_title

# DOI-Muster (inkl. Schutz vor OCR-Tippfehler "DOl:", URL-Query-Parametern wie "&domain=pdf" und umbrochenen DOIs)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>\]\)}{,;?&=#]+)", re.I)
_DOI_BROKEN_LINE_RE = re.compile(
    r"\b(10\.\d{4,9}/[^\s\"'<>\]\)}{,;?&=#]+[\.\-/])\s*\r?\n\s*([0-9A-Za-z][^\s\"'<>\]\)}{,;?&=#]{0,25})",
    re.I,
)
# Ältere Elsevier / Academic Press PIIs wie "PII: 0021-9797(81)90018-7" -> DOI "10.1016/0021-9797(81)90018-7"
_ELSEVIER_OLD_PII_RE = re.compile(
    r"\b(?:PII\s*:\s*)?S?(\d{4}-\d{3}[\dX]\(\d{2}\)\d{5}-[\dX])\b",
    re.I,
)
_ARXIV_NEW_PAT = r"\d{4}\.\d{4,5}(?:v\d+)?"
_ARXIV_OLD_PAT = r"[a-z][a-z\-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?"
_ARXIV_RE = re.compile(rf"\barXiv\s*[:.]\s*({_ARXIV_NEW_PAT}|{_ARXIV_OLD_PAT})\b", re.I)
_ARXIV_URL_RE = re.compile(rf"arxiv\.org/(?:abs|pdf)/({_ARXIV_NEW_PAT}|{_ARXIV_OLD_PAT})(?:\.pdf)?\b", re.I)
# Eigener arXiv-Randstempel: "arXiv:2401.12345v2 [cs.CL] 3 Jan 2024" (zitierte IDs haben weder Kategorie noch Datum)
_ARXIV_STAMP_RE = re.compile(
    rf"\barXiv\s*:\s*({_ARXIV_NEW_PAT}|{_ARXIV_OLD_PAT})\s*(?:\[[a-z\-]+(?:\.[a-z\-]+)?\]|\d{{1,2}}\s+[A-Z][a-z]{{2}}\s+\d{{4}})",
    re.I,
)
_ARXIV_DOI_RE = re.compile(rf"^10\.48550/arxiv\.({_ARXIV_NEW_PAT}|{_ARXIV_OLD_PAT})$", re.I)
_ISBN_RE = re.compile(
    r"\b(?P<label>e-?ISBN(?:-1[03])?|ISBN(?:-1[03])?)\s*[:#]?\s*(?P<num>(?:97[89][-\s]?)?(?:\d[-\s]?){9}[\dX])\b",
    re.I,
)
_ISBN_BARE_13_RE = re.compile(r"\b(97[89][-\s]?(?:\d[-\s]?){9}\d)\b")
_ISBN_BARE_10_RE = re.compile(r"\b(\d{9}[\dX])\b", re.I)

# Offensichtliche Nicht-Autoren (Stoppwörter, Verlage, Untertitel-Wörter, generische Konten)
_INVALID_AUTHOR_TOKENS: set[str] = {
    # Generische Konten & Tools
    "admin", "administrator", "user", "owner", "unknown", "anonymous", "author", "editor", "editors",
    "ebrary", "adobe", "acrobat", "microsoft", "latex", "tex", "pdfsharp", "scanner", "archive",
    "scribe", "unse", "inc", "llc", "gmbh", "ltd", "corp", "corporation",
    # Verlage & Imprints
    "press", "publisher", "publishers", "publications", "publishing", "verlag",
    "springer", "wiley", "wiley-vch", "vch", "elsevier", "academic", "cambridge",
    "oxford", "gruyter", "noyes", "andrew", "kluwer", "mcgraw-hill", "prentice", "hanser",
    "teubner", "vieweg", "oldenbourg", "spektrum", "world", "scientific",
    # Untertitel-, Fach- & Organisationswörter
    "principles", "methods", "techniques", "processes", "applications", "equipment",
    "introduction", "fundamentals", "basics", "theory", "handbook", "textbook", "manual",
    "guide", "edition", "volume", "chapter", "part", "series", "monograph", "preface",
    "contents", "index", "abstract", "summary", "overview", "perspective", "constants",
    "department", "institute", "university", "college", "school", "research", "center",
    "centre", "laboratory", "faculty", "society", "foundation", "group",
    "physics", "chemistry", "engineering", "materials", "science", "technology",
    "solids", "molecules", "atoms", "forces", "surfaces", "magnetism", "deposition",
    "films", "thin", "film", "interfacial", "intermolecular", "surface", "dynamical",
    "information", "supplementary", "supplemental", "supporting", "material",
    "electronic", "esi", "appendix", "template",
    # Präpositionen & Funktionswörter (EN/DE)
    "in", "of", "on", "at", "to", "by", "for", "from", "with", "and", "or", "the", "a", "an",
    "as", "into", "over", "under", "between", "through", "about", "after", "before",
    "der", "die", "das", "den", "dem", "des", "und", "oder", "von", "vom", "für", "fuer",
    "mit", "über", "ueber", "zur", "zum", "aus", "bei", "im", "am", "ein", "eine",
}

# Verlagslogos & Nicht-Titel nach Entfernen von Leer-/Sonderzeichen (fängt z.B. "WI LEY•VCH" ab)
_PUBLISHER_NORMALIZED_TITLES: set[str] = {
    "wiley", "wileyvch", "johnwiley", "johnwileysons", "wileyinterscience",
    "springer", "springerverlag", "springerheidelberg", "elsevier", "academicpress",
    "williamandrew", "degruyter", "walterdegruyter", "noyespublications",
    "cambridgeuniversitypress", "oxforduniversitypress", "mcgrawhill", "prenticehall",
    "kluwer", "kluweracademic", "worldscientific", "crcpress", "taylorfrancis",
    "contents", "tableofcontents", "preface", "foreword", "acknowledgments",
    "acknowledgements", "index", "fundamentalconstants", "thispageintentionallyleftblank",
    "online", "viewonline", "exportcitation", "checkforupdates", "learnmore",
    "specialtopicsopenforsubmissions",
}
_PUA_ICON_RE = re.compile(r"[\ue000-\uf8ff\ufffd\U000f0000-\U0010ffff]")

# Explizite Herausgeber-/Autorenzeilen auf Buch-Titelseiten
_BOOK_EDITOR_LINE_RE = re.compile(
    r"(?:^|\n)\s*(?:Edited\s+by|Editors?\s*:|Herausgegeben\s+von|Hrsg\.?\s*:?)\s*([^\n]{3,120})",
    re.I,
)

# Ungültige Platzhalter-Titel in alten PDF-Metadaten (inkl. arXiv-Randstempel, ResearchGate- & Verlags-Templates!)
_JUNK_PDF_TITLE_RE = re.compile(
    r"^(?:pii\s*:.*|doi\s*:.*|arxiv\s*[:.].*|untitled.*|no\s+job\s+name.*|microsoft\s+word.*|document\d*|"
    r"main|1-s2\.0-.*|layout-.*|slide\s*\d*|powerpoint.*|\d{5,}|.*\.(?:tif|tiff|dvi|doc|docx|ps|tex|pdf)|"
    r"(?:author\s+)?accepted\s+manuscript(?:\s+for\b.*)?|manuscript\s+for\s+(?:rg|researchgate|review).*|"
    r".*(?:article|manuscript|journal|paper)\s+template.*|.*template\s*\(version.*|"
    r"(?:electronic\s+)?(?:supplement(?:ary|al)|supporting)\s+"
    r"(?:information|material(?:s)?|data|file(?:s)?|appendix|text|note(?:s)?)\s*)$",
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

# Anfang eines nummerierten Literatureintrags mit Initialen: "(1) Patel, S. S.; ..." oder "1 A. Smith and ..."
_REFERENCE_START_RE = re.compile(
    r"[\(\[]?\d{1,3}(?:[\)\].]\s*(?:\([a-z]\)\s*)?(?=[^\W\d_][^\n]{0,60}?[A-Z]\.)|\s+(?=[A-Z]\.\s))"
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
    r"contents|table\s+of\s+contents|preface|foreword|index|"
    r"(?:electronic\s+)?(?:supplement(?:ary|al)|supporting)\s+"
    r"(?:information|material(?:s)?|data|file(?:s)?|appendix|text|note(?:s)?)(?:\s+for\b.*)?|"
    r"appendix(?:\s+[a-z0-9]+)?|s\d+\.\s+.*)$",
    re.I,
)

# --- Supplemental Information (SI / ESI) Erkennung & Dateinamen-Muster ---
# Eindeutige SI-Endungen (case-insensitive)
_SI_FILENAME_WORD_RE = re.compile(
    r"(?:[\s_\-\.]+\(?\s*(?:esi|supl|suppl?|supplement(?:ary|al)?|"
    r"supporting(?:[\s_\-]*(?:info(?:rmation)?|material(?:s)?))?|"
    r"supp[\s_\-]*(?:info|mat(?:erial)?)|esm\d*|moesm\d+(?:_esm)?|mmc\d+)\s*\d*\s*\)?|"
    r"[\s_\-\.]+\[(?:esi|supl|suppl?|supp)\d*\])$",
    re.I,
)
# Kurzkürzel SI / SM: case-sensitiv in Großbuchstaben (oder mit _ / - davor), um Chemie-Symbole ("of Si", "on Sm") zu schützen!
_SI_FILENAME_SHORT_RE = re.compile(
    r"(?:(?:[_\-\.]|\s*\(\s*|\s*\[\s*)(?:SI|SM)\d*(?:\s*\)|\s*\])?|[_\-]+(?:si|sm)\d*)$"
)
_SI_STANDALONE_FILENAME_RE = re.compile(
    r"^(?:e?si|supl|suppl?|supplement(?:ary|al)?(?:[\s_\-]*(?:info(?:rmation)?|material(?:s)?|data))?|"
    r"supporting(?:[\s_\-]*(?:info(?:rmation)?|material(?:s)?|data))?|mmc\d+|moesm\d+(?:_esm)?)\d*$",
    re.I,
)
# Verlags-Header für SI-PDFs (schließt Fußnoten wie "ESI available" bewusst aus!)
_SI_BANNER_RE = re.compile(
    r"(?:electronic\s+supplementary\s+(?:material|information)\s*(?:\(esi\))?\s+for\b|"
    r"(?:supporting|supplementary|supplemental)\s+(?:information|material(?:s)?|data)\s+for\s*[:\n])",
    re.I,
)
_SI_HEADING_LINE_RE = re.compile(
    r"^(?:electronic\s+)?(?:supplement(?:ary|al)|supporting)\s+"
    r"(?:information|material(?:s)?|data|file(?:s)?|appendix|text|note(?:s)?|table(?:s)?|figure(?:s)?)"
    r"(?:\s*[:\-–].{0,80})?$",
    re.I,
)
_SI_FOOTNOTE_EXCLUDE_RE = re.compile(
    r"\b(?:available|see\s+doi|refer\s+to|found\s+in|provided\s+in|online\s+at|can\s+be\s+found)\b",
    re.I,
)
_SI_S_SECTION_RE = re.compile(r"^(?:S\d+\.|Section\s+S\d+|Table\s+S\d+|Fig(?:ure)?\.?\s*S\d+|Note\s+S\d+)\b")
_SI_STOPWORDS: set[str] = {
    "supplementary", "supplemental", "supporting", "information", "material", "materials",
    "electronic", "journal", "royal", "society", "chemistry", "figure", "figures", "table",
    "tables", "section", "results", "methods", "experimental", "using", "between", "through",
    "measured", "obtained", "different", "solution", "sample", "samples", "surface", "number",
    "average", "system", "values", "shown", "which", "where", "their", "these", "there",
    "about", "after", "before", "under", "during", "while", "being", "having", "within",
    "without", "further", "respectively", "copyright", "rights", "reserved", "published",
}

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
    total_front_chars: int = 0


def clean_doi(raw_doi: str) -> str:
    """Normalisiert eine DOI und entfernt URL-Präfixe, Query-Parameter sowie Satzzeichen am Ende."""
    if not raw_doi:
        return ""
    doi = raw_doi.strip()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi, flags=re.I)
    doi = re.sub(r"^do[il]\s*:\s*", "", doi, flags=re.I)
    # Query-/Fragment-Anhänge aus CrossMark- oder Verlags-URLs abschneiden (z. B. "&domain=pdf&date_stamp=...")
    doi = re.split(r"[?&#]", doi, maxsplit=1)[0]
    doi = unquote(doi)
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


def _is_plausible_author(surname: str) -> bool:
    """Prüft, ob ein erkannter Autoren-Nachname plausibel ist (filtert Encoding-Müll, Verlage, Stoppwörter)."""
    if not surname:
        return False
    s = surname.strip()
    if len(s) < 2 or len(s) > 48:
        return False
    # Ziffern oder kaputtes Font-Encoding wie "48=8ab@0b@" sofort ablehnen
    if re.search(r"[0-9=@<>\{\}\[\]~^|\\/_*#$%+?!;:\"()]", s):
        return False
    letters = sum(1 for ch in s if ch.isalpha())
    if letters < 2 or (letters / len(s)) < 0.72:
        return False

    tokens = [tok for tok in re.split(r"[\s\-]+", s) if tok]
    if not tokens:
        return False
    non_particle_tokens = [tok for tok in tokens if tok.lower() not in _SURNAME_PARTICLES]
    if not non_particle_tokens:
        return False
    if not any(tok[0].isupper() for tok in non_particle_tokens):
        return False
    if any(tok.lower() in _INVALID_AUTHOR_TOKENS for tok in non_particle_tokens):
        return False
    if s.lower() in _INVALID_AUTHOR_TOKENS:
        return False
    return True


def _is_plausible_title(title: str) -> bool:
    """Prüft, ob ein extrahierter Titel plausibel ist (filtert OCR-Müll und Verlagslogos wie 'WI LEY•VCH')."""
    t = clean_raw_title(title)
    if len(t) < 4:
        return False
    if _JUNK_PDF_TITLE_RE.match(t) or _NON_TITLE_PATTERNS.match(t):
        return False
    norm_alpha = re.sub(r"[^a-z]", "", t.lower())
    if len(norm_alpha) < 3 or norm_alpha in _PUBLISHER_NORMALIZED_TITLES:
        return False
    if not re.search(r"[A-Za-z\u00C0-\u017F]{4,}", t):
        return False
    alnum_spaces = sum(1 for ch in t if ch.isalnum() or ch.isspace() or ch in "-:,.'()&/")
    if (alnum_spaces / len(t)) < 0.72:
        return False
    return True


def _format_book_authors(author_surnames: list[str]) -> str:
    """Formatiert Buchautoren: bei genau 2 Autoren 'Autor1-Autor2' (z.B. Bergmann-Schaefer), sonst Erstautor."""
    cleaned: list[str] = []
    for raw_a in author_surnames:
        s = normalize_surname(raw_a)
        if s and _is_plausible_author(s) and s not in cleaned:
            cleaned.append(s)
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
    line = re.sub(r"^(?:edited\s+by|editors?\s*:|herausgegeben\s+von|by|von)\s+", "", line, flags=re.I)
    cleaned = re.sub(r"\s+[a-z](?:,[a-z*n]+)+", "", line)
    cleaned = re.sub(r"\s+[a-z]\b(?=\s*[,;])", "", cleaned)
    cleaned = re.sub(r"[\*\u2020\u2021\u00a7~$']", "", cleaned)
    cleaned = re.sub(r"(?<=[A-Za-z\u00C0-\u017F])\d+(?:,\d+)*", "", cleaned)

    parts = re.split(r"\s*;\s*|\s*,\s*|\s+and\s+|\s*&\s*", cleaned)
    for part in parts:
        p = part.strip()
        if re.search(r"[A-Za-z\u00C0-\u017F]{2,}", p):
            surname = normalize_surname(p)
            if surname and _is_plausible_author(surname):
                return surname
    return ""


def _extract_all_authors_from_line(author_line: str) -> list[str]:
    """Extrahiert alle Nachnamen aus einer Autorenliste (nützlich für 2-Autoren-Bücher)."""
    if not author_line:
        return []
    line = re.sub(r"\s+", " ", author_line).strip()
    line = re.sub(r"^(?:edited\s+by|editors?\s*:|herausgegeben\s+von|by|von)\s+", "", line, flags=re.I)
    parts = re.split(r"\s*;\s*|\s*,\s*|\s+and\s+|\s*&\s*|\s*·\s*", line)
    surnames: list[str] = []
    for p in parts:
        if re.search(r"[A-Za-z\u00C0-\u017F]{2,}", p):
            s = normalize_surname(p)
            if s and _is_plausible_author(s) and s not in surnames:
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


def _open_pdf_doc(pdf_path: Path):
    """Öffnet eine PDF-Datei sicher über PyMuPDF (auch bei langen Windows-Pfaden >= 255 Zeichen)."""
    io_path = win_io_path(pdf_path)
    try:
        with open(io_path, "rb") as handle:
            if not handle.read(1):
                raise PdfReadError(de="Die Datei ist leer (0 Byte).", en="The file is empty (0 bytes).")
    except FileNotFoundError as exc:
        raise PdfReadError(de="Die Datei wurde nicht gefunden.", en="The file was not found.") from exc
    except PermissionError as exc:
        raise PdfReadError(de="Kein Zugriff auf die Datei.", en="Access to the file was denied.") from exc
    try:
        try:
            doc = pymupdf.open(io_path)
        except Exception:
            if io_path == pdf_path:
                raise
            doc = pymupdf.open(stream=io_path.read_bytes(), filetype="pdf")
    except Exception as exc:
        raise PdfReadError(
            de="Die Datei ist beschädigt oder keine PDF.", en="The file is damaged or not a PDF."
        ) from exc
    if doc.needs_pass:
        doc.close()
        raise PdfReadError(de="Die PDF ist passwortgeschützt.", en="The PDF is password-protected.")
    return doc


def _read_pdf_raw(pdf_path: Path) -> _PdfRawInfo:
    """Liest Metadaten, XMP, Front-Seiten (bei Büchern/Scans bis zu 10 Seiten) und letzte Seite lokal aus."""
    raw = _PdfRawInfo()
    with _PYMUPDF_LOCK:
        with _open_pdf_doc(pdf_path) as doc:
            raw.page_count = len(doc)
            meta = doc.metadata or {}
            raw.pdf_info = {str(k).lower(): str(v).strip() for k, v in meta.items() if v}
            try:
                xml_meta = doc.get_xml_metadata()
                if xml_meta:
                    raw.xmp = _parse_xmp_xml(xml_meta)
            except Exception:
                pass

            # Bei Büchern (>= 40 Seiten) oder gescannten leeren Titelseiten bis zu 10 Front-Seiten lesen
            initial_pages = min(raw.page_count, 3)
            for idx in range(initial_pages):
                page = doc[idx]
                raw.page_texts.append(page.get_text("text") or "")
                raw.page_dicts.append(page.get_text("dict", flags=_TEXT_DICT_FLAGS) or {})
                try:
                    raw.page_links.append(page.get_links() or [])
                except Exception:
                    raw.page_links.append([])

            low_front_text = sum(len(t.strip()) for t in raw.page_texts[:2]) < 250
            if raw.page_count >= 40 or low_front_text:
                extra_limit = min(raw.page_count, 10)
                for idx in range(initial_pages, extra_limit):
                    page = doc[idx]
                    raw.page_texts.append(page.get_text("text") or "")
                    raw.page_dicts.append(page.get_text("dict", flags=_TEXT_DICT_FLAGS) or {})
                    try:
                        raw.page_links.append(page.get_links() or [])
                    except Exception:
                        raw.page_links.append([])

            if raw.page_count >= 2:
                raw.last_page_text = doc[raw.page_count - 1].get_text("text") or ""

    raw.total_front_chars = sum(len(t.strip()) for t in raw.page_texts)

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


def clean_isbn(raw_isbn: str) -> str:
    """Normalisiert eine ISBN auf Ziffern (und ggf. abschließendes 'X')."""
    if not raw_isbn:
        return ""
    return re.sub(r"[^0-9Xx]", "", raw_isbn).upper()


def is_valid_isbn(raw_isbn: str) -> bool:
    """Prüft eine ISBN-13 (Mod 10) oder ISBN-10 (Mod 11) anhand der offiziellen Prüfziffer."""
    code = clean_isbn(raw_isbn)
    if len(code) == 13:
        if not code.isdigit() or not code.startswith(("978", "979")):
            return False
        total = sum(int(ch) * (1 if idx % 2 == 0 else 3) for idx, ch in enumerate(code))
        return total % 10 == 0
    if len(code) == 10:
        if not code[:9].isdigit() or (not code[9].isdigit() and code[9] != "X"):
            return False
        total = sum((10 - idx) * (10 if ch == "X" else int(ch)) for idx, ch in enumerate(code))
        return total % 11 == 0
    return False


def extract_isbns(raw: _PdfRawInfo) -> list[str]:
    """Extrahiert alle prüfsummen-validierten ISBNs (Print-ISBN-13 zuerst, dann Print-10, dann e-ISBNs)."""
    candidates: list[tuple[int, str]] = []
    seen: set[str] = set()

    def _add(raw_num: str, *, is_ebook: bool = False) -> None:
        code = clean_isbn(raw_num)
        if not code or code in seen or not is_valid_isbn(code):
            return
        seen.add(code)
        # Priorität: 0 = Print ISBN-13, 1 = Print ISBN-10, 2 = e-ISBN-13, 3 = e-ISBN-10
        prio = (2 if is_ebook else 0) + (0 if len(code) == 13 else 1)
        candidates.append((prio, code))

    if raw.xmp.get("isbn"):
        _add(raw.xmp["isbn"])

    for field_name in ("keywords", "subject", "title"):
        val = raw.pdf_info.get(field_name, "")
        if not val:
            continue
        for m in _ISBN_RE.finditer(val):
            _add(m.group("num"), is_ebook=m.group("label").lower().startswith("e"))
        if field_name == "keywords":
            for m13 in _ISBN_BARE_13_RE.finditer(val):
                _add(m13.group(1))
            for m10 in _ISBN_BARE_10_RE.finditer(val):
                _add(m10.group(1))

    for txt in raw.page_texts[:10]:
        for m in _ISBN_RE.finditer(txt):
            label = m.group("label").lower()
            ctx_before = txt[max(0, m.start() - 32) : m.start()].lower()
            ctx_after = txt[m.end() : min(len(txt), m.end() + 28)].lower()
            is_eb = label.startswith("e") or bool(
                re.search(r"\b(?:e-?pdf|e-?pub|e-?book|obook|electronic|online)\b", ctx_before + " " + ctx_after)
            )
            _add(m.group("num"), is_ebook=is_eb)

    candidates.sort(key=lambda item: item[0])
    return [code for _, code in candidates]


def extract_isbn(raw: _PdfRawInfo) -> str:
    """Extrahiert die beste (priorisierte, gültige) ISBN-13 oder ISBN-10 aus Metadaten oder Front-Seiten."""
    isbns = extract_isbns(raw)
    return isbns[0] if isbns else ""


def clean_arxiv_id(raw_id: str) -> str:
    """Normalisiert eine neue ('2401.12345v2') oder klassische ('cond-mat/0110442v1') arXiv-ID."""
    if not raw_id:
        return ""
    s = raw_id.strip().rstrip(".,;:) ]}>'\"")
    s = re.sub(r"^arXiv\s*[:.]\s*", "", s, flags=re.I)
    s = re.sub(r"\.pdf$", "", s, flags=re.I)
    return s.strip()


def format_arxiv_article_id(arxiv_id: str) -> str:
    """Formatiert eine arXiv-ID kompakt als Artikel-ID für den Dateinamen (ohne vN und ohne Kategorie-Slash)."""
    cleaned = clean_arxiv_id(arxiv_id)
    if not cleaned:
        return ""
    without_ver = re.sub(r"v\d+$", "", cleaned, flags=re.I)
    if "/" in without_ver:
        return without_ver.rsplit("/", 1)[-1]
    return without_ver


def _year_from_arxiv_id(arxiv_id: str) -> str:
    """Leitet das 4-stellige Einreichungsjahr aus einer neuen oder klassischen arXiv-ID ab."""
    art = format_arxiv_article_id(arxiv_id)
    m = re.match(r"^(\d{2})\d{2}", art)
    if not m:
        return ""
    yy = int(m.group(1))
    return f"19{yy:02d}" if yy >= 91 else f"20{yy:02d}"


def extract_arxiv_id(raw: _PdfRawInfo, doi: str = "") -> str:
    """Erkennt sowohl neue ('2401.12345v2') als auch klassische ('cond-mat/0110442v1') arXiv-IDs."""
    return _find_arxiv_id(raw, doi=doi)[0]


def _find_arxiv_id(raw: _PdfRawInfo, doi: str = "") -> tuple[str, bool]:
    """Wie extract_arxiv_id; der zweite Wert ist True, wenn die ID sicher zur PDF selbst gehört."""
    # 1. PDF-Info & XMP (z. B. arXiv-Titelstempel "arXiv:cond-mat/0110442v1 [cond-mat.stat-mech] ...")
    for val in (
        raw.pdf_info.get("title", ""),
        raw.pdf_info.get("subject", ""),
        raw.pdf_info.get("keywords", ""),
        raw.xmp.get("title", ""),
        raw.xmp.get("identifier", ""),
        raw.xmp.get("doi", ""),
    ):
        if not val:
            continue
        m = _ARXIV_RE.search(val) or _ARXIV_URL_RE.search(val)
        if m:
            return clean_arxiv_id(m.group(1)), True

    # 2. Eigener Randstempel (vor Links und Fließtext, die auch zitierte Arbeiten nennen)
    for txt in raw.page_texts[:2]:
        m = _ARXIV_STAMP_RE.search(txt)
        if m:
            return clean_arxiv_id(m.group(1)), True

    if doi:
        m_doi = _ARXIV_DOI_RE.match(clean_doi(doi))
        if m_doi:
            return clean_arxiv_id(m_doi.group(1)), False

    # 3. Hyperlinks auf den ersten beiden Seiten (vor References/Cutoff)
    for links in raw.page_links[:2]:
        for link in links:
            uri = str(link.get("uri", ""))
            if not uri:
                continue
            m = _ARXIV_URL_RE.search(uri) or _ARXIV_RE.search(uri)
            if m:
                return clean_arxiv_id(m.group(1)), False

    # 4. Seiten-Text (Seite 1-2, vor Cutoff)
    for txt in raw.page_texts[:2]:
        snippet = _slice_before_cutoff(txt)
        m = _ARXIV_RE.search(snippet) or _ARXIV_URL_RE.search(snippet)
        if m:
            return clean_arxiv_id(m.group(1)), False

    return "", False


def _parse_arxiv_atom_xml(xml_str: str, arxiv_id: str) -> dict[str, Any] | None:
    """Parst eine Antwort der offiziellen arXiv Atom API (Option B: immer als arXiv-Preprint, mit DTD-Schutz)."""
    if not xml_str or len(xml_str) > _MAX_ARXIV_XML_BYTES:
        return None
    upper = xml_str.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        return None
    try:
        root = ET.fromstring(xml_str)
    except ET.ParseError:
        return None

    def _lname(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()

    entry = None
    for child in root:
        if _lname(child.tag) == "entry":
            entry = child
            break
    if entry is None:
        return None

    raw_title = ""
    raw_summary = ""
    published = ""
    authors: list[str] = []

    for child in entry:
        lname = _lname(child.tag)
        if lname == "title" and child.text:
            raw_title = re.sub(r"\s+", " ", child.text).strip()
        elif lname == "summary" and child.text:
            raw_summary = re.sub(r"\s+", " ", child.text).strip()
        elif lname == "published" and child.text:
            published = child.text.strip()
        elif lname == "author":
            for sub in child:
                if _lname(sub.tag) == "name" and sub.text and sub.text.strip():
                    s = normalize_surname(sub.text.strip())
                    if s and _is_plausible_author(s):
                        authors.append(s)

    if not raw_title or raw_title.lower() == "error" or not authors:
        return None

    full_title = clean_raw_title(raw_title)
    year = ""
    ym = re.search(r"\b((?:19|20)\d{2})\b", published)
    if ym:
        year = ym.group(1)
    else:
        year = _year_from_arxiv_id(arxiv_id)

    abstract = raw_summary[:1200]
    if len(raw_summary) > 1200 and " " in abstract:
        abstract = abstract.rsplit(" ", 1)[0]

    return {
        "arxiv_id": clean_arxiv_id(arxiv_id),
        "doc_type": "paper",
        "year": year,
        "first_author": authors[0],
        "journal_full": "arXiv",
        "journal": "arXiv",
        "volume": "",
        "pages": format_arxiv_article_id(arxiv_id),
        "full_title": full_title,
        "abstract": abstract,
        "source": "arXiv (API)",
    }


def fetch_arxiv_metadata(
    arxiv_id: str,
    timeout: float = 8.0,
    config_store: ConfigStore | None = None,
) -> dict[str, Any] | None:
    """Fragt Metadaten für genau eine arXiv-ID über export.arxiv.org ab (mit lokalem Cache)."""
    norm_id = clean_arxiv_id(arxiv_id)
    if not norm_id or any(ch.isspace() for ch in norm_id):
        return None

    cache_key = f"arxiv:{norm_id.lower()}"
    cached, usable = _cached_record(config_store, cache_key)
    if usable:
        return cached

    try:
        resp = _polite_get(
            _ARXIV_LIMITER,
            "https://export.arxiv.org/api/query",
            params={"id_list": norm_id, "max_results": "1"},
            headers={"User-Agent": USER_AGENT, "Accept": "application/atom+xml"},
            timeout=timeout,
            max_bytes=_MAX_ARXIV_XML_BYTES,
        )
        if resp.status_code != 200:
            return cached
        parsed = _parse_arxiv_atom_xml(resp.text, norm_id)
    except Exception:
        return cached

    if not parsed:
        return cached
    _store_record(config_store, cache_key, parsed)
    return parsed


def extract_doi(raw: _PdfRawInfo) -> str:
    """Liefert die wahrscheinlichste eigene DOI des Artikels oder Buchs."""
    return next((doi for doi, _trusted in _iter_doi_candidates(raw)), "")


def _iter_doi_candidates(raw: _PdfRawInfo) -> Iterator[tuple[str, bool]]:
    """Liefert mögliche eigene DOIs, wahrscheinlichste zuerst (inkl. Elsevier-PII-Konvertierung).

    Der zweite Wert ist True, wenn die DOI aus den Metadaten der Datei stammt und damit sicher die eigene ist.
    DOIs aus Links und Text können zu einer zitierten Arbeit gehören.
    """
    # 1. XMP-Metadaten
    if raw.xmp.get("doi"):
        m = _DOI_RE.search(raw.xmp["doi"])
        if m:
            yield clean_doi(m.group(1)), True

    # 2. PDF-Info-Felder (subject, keywords, title)
    for field_name in ("subject", "keywords", "title"):
        val = raw.pdf_info.get(field_name, "")
        if val:
            m = _DOI_RE.search(val)
            if m:
                yield clean_doi(m.group(1)), True

    # 3. Hyperlinks auf Front-Seiten
    link_dois_by_page: list[list[str]] = []
    scan_pages = min(len(raw.page_links), 6 if raw.page_count >= 40 else 2)
    for p_idx in range(scan_pages):
        page_dois: list[str] = []
        page_height = float(raw.page_dicts[p_idx].get("height", 800)) if p_idx < len(raw.page_dicts) else 800.0
        for link in raw.page_links[p_idx]:
            uri = str(link.get("uri", ""))
            doi = ""
            try:
                parsed_uri = urlparse(uri)
                q_dois = parse_qs(parsed_uri.query).get("doi")
                if q_dois:
                    m_q = _DOI_RE.search(unquote(q_dois[0]))
                    if m_q:
                        doi = clean_doi(m_q.group(1))
            except Exception:
                pass
            if not doi:
                decoded_uri = unquote(uri)
                if "doi.org/" not in decoded_uri.lower() and not re.search(r"\b10\.\d{4,9}/", decoded_uri):
                    continue
                m = _DOI_RE.search(decoded_uri)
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
        yield from ((d, False) for d in common)
    for page_dois in link_dois_by_page:
        yield from ((d, False) for d in page_dois)

    # 4. Textsuche auf Front-Seiten (bei Büchern bis Seite 7 inkl. Impressum!)
    text_scan_pages = min(len(raw.page_texts), 7 if raw.page_count >= 40 else 2)
    for p_idx in range(text_scan_pages):
        snippet = _slice_before_cutoff(raw.page_texts[p_idx])
        m_broken = _DOI_BROKEN_LINE_RE.search(snippet)
        if m_broken:
            candidate = clean_doi(m_broken.group(1) + m_broken.group(2))
            if candidate:
                yield candidate, False
        for m in _DOI_RE.finditer(snippet):
            candidate = clean_doi(m.group(1))
            if candidate:
                yield candidate, False

    # 5. Klassische Elsevier/Academic-Press PII (z.B. 'PII: 0021-9797(81)90018-7' -> '10.1016/...')
    pii_doi = _extract_elsevier_pii_as_doi(raw)
    if pii_doi:
        yield pii_doi, True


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
    cached, usable = _cached_record(config_store, cache_key)
    if usable:
        return cached

    url = f"https://api.crossref.org/works/{quote(norm_doi, safe='')}"
    try:
        resp = _polite_get(
            _CROSSREF_LIMITER,
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return cached
        data = resp.json()
        msg = data.get("message")
        if not isinstance(msg, dict):
            return cached
    except Exception:
        return cached

    parsed = _parse_crossref_message(msg, norm_doi)
    _store_record(config_store, cache_key, parsed)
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


def _clean_dnb_creator(raw_creator: str) -> tuple[str, int]:
    """Bereinigt einen DNB-Creator-String ('Butt, Hans-Jürgen [Verfasser]') und liefert (Nachname, Priorität)."""
    s = (raw_creator or "").strip().lstrip("[").strip()
    low = s.lower()
    if "verfasser" in low or "author" in low:
        prio = 0
    elif "herausgeber" in low or "editor" in low:
        prio = 1
    else:
        prio = 2
    s = re.sub(r"\[[^\]]*\]", "", s)
    s = re.sub(r"\b(?:Verfasser|Herausgeber|Mitwirkender|Sonstige|Beiträger|Beitraeger|Hrsg\.?)\b\]?", "", s, flags=re.I)
    s = s.strip(" [](),;.")
    surname = normalize_surname(s)
    if not _is_plausible_author(surname):
        return "", prio
    return surname, prio


def _parse_dnb_oai_dc(xml_str: str, isbn: str) -> dict[str, Any] | None:
    """Parst einen DNB-SRU oai_dc-Datensatz sicher (mit Größen- & DTD-Schutz)."""
    if not xml_str or len(xml_str) > _MAX_DNB_XML_BYTES:
        return None
    upper = xml_str.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        return None
    try:
        root = ET.fromstring(xml_str)
    except ET.ParseError:
        return None

    titles: list[str] = []
    creators: list[str] = []
    dates: list[str] = []
    for elem in root.iter():
        lname = elem.tag.rsplit("}", 1)[-1].lower() if "}" in elem.tag else elem.tag.lower()
        txt = (elem.text or "").strip()
        if not txt:
            continue
        if lname == "title":
            titles.append(txt)
        elif lname == "creator":
            creators.append(txt)
        elif lname == "date":
            dates.append(txt)

    if not titles and not creators:
        return None

    raw_title = titles[0] if titles else ""
    # DNB-RAK/RDA-Format: "Haupttitel : Untertitel / Verantwortlichkeitsangabe"
    if " / " in raw_title:
        raw_title = raw_title.split(" / ", 1)[0].strip()
    full_title = clean_raw_title(raw_title)
    title_is_volume_only = bool(re.match(r"^(?:Bd\.?|Band|Vol\.?|Teil)\s*\d+", full_title, re.I))
    if not _is_plausible_title(full_title):
        full_title = ""

    parsed_creators = [_clean_dnb_creator(c) for c in creators]
    valid_creators = [(name, prio) for name, prio in parsed_creators if name]
    author_surnames: list[str] = []
    if valid_creators:
        best_prio = min(prio for _, prio in valid_creators)
        for name, prio in valid_creators:
            if prio == best_prio and name not in author_surnames:
                author_surnames.append(name)
    first_author = _format_book_authors(author_surnames)

    year = ""
    for d in dates:
        ym = re.search(r"\b((?:18|19|20)\d{2})\b", d)
        if ym:
            year = ym.group(1)
            break

    if not full_title and not first_author:
        return None

    return {
        "isbn": isbn,
        "doc_type": "book",
        "year": year,
        "first_author": first_author,
        "edition": "",
        "full_title": full_title,
        "title_weak": title_is_volume_only,
        "source": "DNB (ISBN)",
    }


def _fetch_dnb_isbn(isbn: str, timeout: float = 6.0) -> dict[str, Any] | None:
    """Fragt die kostenlose SRU-Schnittstelle der Deutschen Nationalbibliothek für eine ISBN ab."""
    try:
        resp = _polite_get(
            _DNB_LIMITER,
            "https://services.dnb.de/sru/dnb",
            params={
                "version": "1.1",
                "operation": "searchRetrieve",
                "query": f"isbn={isbn}",
                "recordSchema": "oai_dc",
                "maximumRecords": "1",
            },
            headers={"User-Agent": USER_AGENT, "Accept": "application/xml"},
            timeout=timeout,
            max_bytes=_MAX_DNB_XML_BYTES,
        )
        if resp.status_code != 200:
            return None
        return _parse_dnb_oai_dc(resp.text, isbn)
    except Exception:
        return None


def _parse_openlibrary_book(entry: dict[str, Any], isbn: str) -> dict[str, Any] | None:
    """Wandelt eine Open-Library-Books-API-Antwort in saubere Buch-Metadaten um."""
    if not isinstance(entry, dict):
        return None
    full_title = clean_raw_title(str(entry.get("title") or ""))
    if not _is_plausible_title(full_title):
        full_title = ""

    author_surnames: list[str] = []
    raw_authors = entry.get("authors") or []
    if isinstance(raw_authors, list):
        for a in raw_authors[:4]:
            if not isinstance(a, dict):
                continue
            raw_name = str(a.get("name") or "").strip()
            if not raw_name:
                continue
            s = normalize_surname(raw_name)
            if s and _is_plausible_author(s) and s not in author_surnames:
                author_surnames.append(s)

    by_stmt = str(entry.get("by_statement") or "").strip()
    if by_stmt and len(author_surnames) < 2:
        by_authors = _extract_all_authors_from_line(by_stmt)
        if len(by_authors) > len(author_surnames):
            author_surnames = by_authors

    first_author = _format_book_authors(author_surnames)

    year = ""
    pub_date = str(entry.get("publish_date") or "")
    ym = re.search(r"\b((?:18|19|20)\d{2})\b", pub_date)
    if ym:
        year = ym.group(1)

    edition = normalize_edition(str(entry.get("edition_name") or ""), include_first=False)

    if not full_title and not first_author:
        return None

    return {
        "isbn": isbn,
        "doc_type": "book",
        "year": year,
        "first_author": first_author,
        "edition": edition,
        "full_title": full_title,
        "source": "Open Library (ISBN)",
    }


def _fetch_openlibrary_isbn(isbn: str, timeout: float = 8.0) -> dict[str, Any] | None:
    """Fragt die kostenlose Open Library Books API für eine ISBN ab."""
    key = f"ISBN:{isbn}"
    try:
        resp = _polite_get(
            _OPENLIBRARY_LIMITER,
            "https://openlibrary.org/api/books",
            params={"bibkeys": key, "format": "json", "jscmd": "data"},
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        if not isinstance(data, dict):
            return None
        entry = data.get(key)
        return _parse_openlibrary_book(entry, isbn) if isinstance(entry, dict) else None
    except Exception:
        return None


def _fetch_crossref_book_by_isbn(isbn: str, timeout: float = 8.0) -> dict[str, Any] | None:
    """Letztes Online-Backup: Crossref-ISBN-Suche mit striktem Buch-Typ-Filter (keine book-chapter)."""
    try:
        resp = _polite_get(
            _CROSSREF_LIMITER,
            "https://api.crossref.org/works",
            params={
                "filter": f"isbn:{isbn},type:book,type:monograph,type:edited-book,type:reference-book",
                "rows": "2",
            },
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        items = resp.json().get("message", {}).get("items") or []
        for item in items:
            if not isinstance(item, dict):
                continue
            if str(item.get("type") or "").lower() not in _CROSSREF_BOOK_TYPES:
                continue
            parsed = _parse_crossref_message(item, str(item.get("DOI") or ""))
            if parsed.get("full_title") and (parsed.get("first_author") or parsed.get("year")):
                parsed["isbn"] = isbn
                parsed["source"] = "Crossref (ISBN)"
                return parsed
    except Exception:
        return None
    return None


def fetch_isbn_metadata(
    isbns: str | list[str],
    timeout: float = 8.0,
    config_store: ConfigStore | None = None,
) -> dict[str, Any] | None:
    """Fragt Buch-Metadaten per ISBN ab (DNB für DACH-ISBNs -> Open Library -> Crossref-Book, mit Cache)."""
    raw_list = [isbns] if isinstance(isbns, str) else list(isbns)
    valid_isbns: list[str] = []
    for raw_code in raw_list:
        code = clean_isbn(raw_code)
        if code and code not in valid_isbns and is_valid_isbn(code):
            valid_isbns.append(code)
    if not valid_isbns:
        return None

    # Fällt ein Dienst aus, dürfen die dadurch lückenhaften Angaben nicht im Zwischenspeicher landen
    failed_before = getattr(_current_analysis, "online_failed", False)
    _current_analysis.online_failed = False
    try:
        result, outdated, from_cache = _lookup_isbns(valid_isbns[:2], timeout, config_store)
        outage = _current_analysis.online_failed
    finally:
        _current_analysis.online_failed = _current_analysis.online_failed or failed_before
    if from_cache:
        return result
    if result is None or (outage and outdated and not _is_complete_record(result)):
        return outdated or result
    if _is_complete_record(result) or not outage:
        _store_record(config_store, f"isbn:{result['isbn']}", result)
    return result


def _lookup_isbns(
    isbns: list[str], timeout: float, config_store: ConfigStore | None
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool]:
    """Fragt die Dienste der Reihe nach.

    Rückgabe: (bester Datensatz, veralteter Datensatz aus dem Zwischenspeicher, stammt der beste von dort).
    """
    best_partial: dict[str, Any] | None = None
    outdated: dict[str, Any] | None = None
    # Höchstens die 2 bestpriorisierten ISBNs, um Verzögerungen gering zu halten
    for isbn in isbns:
        cached, usable = _cached_record(config_store, f"isbn:{isbn}")
        if usable:
            return cached, None, True
        outdated = outdated or cached

        dnb_result: dict[str, Any] | None = None
        if isbn.startswith(("9783", "9793", "3")):
            dnb_result = _fetch_dnb_isbn(isbn, timeout=min(timeout, 6.0))
            if (
                dnb_result
                and dnb_result.get("year")
                and dnb_result.get("first_author")
                and dnb_result.get("full_title")
                and not dnb_result.get("title_weak")
            ):
                return {k: v for k, v in dnb_result.items() if k != "title_weak"}, outdated, False

        ol_result = _fetch_openlibrary_isbn(isbn, timeout=timeout)
        combined: dict[str, Any] | None = None
        if dnb_result and ol_result:
            use_ol_title = bool(dnb_result.get("title_weak") or not dnb_result.get("full_title"))
            combined = {
                "isbn": isbn,
                "doc_type": "book",
                "year": dnb_result.get("year") or ol_result.get("year", ""),
                "first_author": dnb_result.get("first_author") or ol_result.get("first_author", ""),
                "edition": dnb_result.get("edition") or ol_result.get("edition", ""),
                "full_title": (
                    (ol_result.get("full_title") or dnb_result.get("full_title", ""))
                    if use_ol_title
                    else dnb_result.get("full_title", "")
                ),
                "source": "DNB / Open Library (ISBN)",
            }
        elif ol_result:
            combined = ol_result
        elif dnb_result:
            combined = {k: v for k, v in dnb_result.items() if k != "title_weak"}
        else:
            combined = _fetch_crossref_book_by_isbn(isbn, timeout=timeout)

        if combined:
            if _is_complete_record(combined):
                return combined, outdated, False
            if best_partial is None:
                best_partial = combined

    return best_partial, outdated, False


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


def _reference_spans(text: str) -> list[tuple[int, int]]:
    """Findet nummerierte Literatureinträge samt Folgezeilen, z. B. ACS-Fußnoten auf der ersten Seite."""
    spans: list[tuple[int, int]] = []
    pos = 0
    start = -1
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if _REFERENCE_START_RE.match(stripped):
            if start >= 0:
                spans.append((start, pos))
            start = pos
        pos += len(line)
        if start >= 0 and re.search(r"\d[a-z]?\.$", stripped):
            spans.append((start, pos))
            start = -1
    if start >= 0:
        spans.append((start, pos))
    return spans


def _is_cited_reference(text: str, start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    """True, wenn die Zitierzeile zu einem Literatureintrag gehört und nicht die eigene des Papers ist."""
    if not any(a <= start < b for a, b in spans):
        return False
    # Die eigene Zitierzeile steht allein in ihrer Zeile und endet ohne Punkt
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    rest = text[end : line_end if line_end >= 0 else len(text)]
    return bool(text[line_start:start].strip() or rest.strip())


def _extract_citation_from_text(text: str) -> dict[str, str]:
    """Sucht Journal, Volume, Jahr und Pages aus Zitierzeilen (Elsevier, AIP, Academic Press, Pergamon, ACS...)."""
    snippet = _slice_before_cutoff(text)
    reference_spans = _reference_spans(snippet)
    patterns = (
        _CITE_ELSEVIER_RE,
        _CITE_AIP_RE,
        _CITE_PERGAMON_RE,
        _CITE_VOL_NO_YEAR_RE,
        _CITE_YEAR_FIRST_RE,
    )
    for pattern in patterns:
        for m in pattern.finditer(snippet):
            if _is_cited_reference(snippet, m.start(), m.end(), reference_spans):
                continue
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
            text = "".join(str(s.get("text", "")) for s in spans)
            text = _PUA_ICON_RE.sub("", text).strip()
            text = re.sub(r"\s+", " ", text)
            if not text:
                continue
            bbox = line.get("bbox") or (0, 0, 0, 0)
            y0, y1 = float(bbox[1]), float(bbox[3])
            sizes = [
                float(s.get("size", 0))
                for s in spans
                if _PUA_ICON_RE.sub("", str(s.get("text", ""))).strip()
            ]
            max_size = max(sizes) if sizes else 0.0
            lines_info.append((y0, y1, max_size, text))

    if not lines_info:
        return "", ""

    upper = [ln for ln in lines_info if ln[0] < page_height * 0.55]
    title_candidates = [
        ln for ln in upper
        if len(ln[3]) >= 6
        and _is_plausible_title(ln[3])
        and not re.match(r"^(?:http|doi:|www\.|\d+$)", ln[3], re.I)
    ]
    if not title_candidates:
        return "", ""

    plausible = [ln for ln in title_candidates if 10.5 <= ln[2] <= 32.0]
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
    if not _is_plausible_title(title_text):
        title_text = ""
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
            r"\b(?:Department|Deportment|Institute|University|Center|Centre|School|Research|Laboratory|"
            r"Faculty|Society|Foundation|Imprint|Edition|Publisher|Publications|Principles|Methods|"
            r"Techniques|Processes|Applications|Equipment|Received|Accepted|Abstract|http|doi:|@|"
            r"Printed|Elsevier|Pergamon|Wiley|Springer|Noyes|Andrew)\b",
            txt,
            re.I,
        ):
            continue
        candidate = _extract_first_author_from_line(txt)
        if candidate and _is_plausible_author(candidate):
            author_surname = candidate
            break

    return title_text, author_surname


def _extract_book_editor_or_author(texts: list[str]) -> str:
    """Erkennt explizite 'Edited by ...' / 'Herausgegeben von ...'-Zeilen auf Buch-Titelseiten."""
    for txt in texts[:6]:
        for m in _BOOK_EDITOR_LINE_RE.finditer(txt):
            raw_names = m.group(1).strip()
            # Verlagszeilen am Ende abschneiden
            raw_names = re.split(
                r"\b(?:NOYES|ELSEVIER|SPRINGER|WILEY|ACADEMIC|AMSTERDAM|BOSTON|LONDON|NEW\s+YORK|OXFORD|WILLIAM\s+ANDREW)\b",
                raw_names,
                maxsplit=1,
                flags=re.I,
            )[0].strip(" ,;.")
            authors = _extract_all_authors_from_line(raw_names)
            if authors:
                return _format_book_authors(authors)
    return ""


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


_THESIS_MARKER_RE = re.compile(
    r"\b(?:"
    r"bachelor(?:'s)?\s*(?:of\s+science\s+)?thesis|"
    r"master(?:'s)?\s*(?:of\s+science\s+)?thesis|"
    r"ph\.?\s*d\.?\s*thesis|doctoral\s+(?:thesis|dissertation)|"
    r"dissertation|kumulative\s+dissertation|"
    r"bachelorarbeit|masterarbeit|diplomarbeit|magisterarbeit|"
    r"doktorarbeit|habilitationsschrift|studienarbeit|abschlussarbeit|"
    r"in\s+partial\s+fulfillment\s+of\s+the\s+requirements|"
    r"zur\s+erlangung\s+des\s+(?:akademischen\s+)?grades|"
    r"erstgutachter|zweitgutachter|gutachter\s*:|vorgelegt\s+von"
    r")\b",
    re.I,
)

_ACADEMIC_STRONG_RE = re.compile(
    r"\b(?:"
    r"issn\s*[:.]?\s*\d{4}-?\d{3}[\dX]|"
    r"proceedings\s+of\s+the|transactions\s+on|preprint\s+submitted\s+to|"
    r"lecture\s+notes|vorlesungsskript|lehrbuch\s+der|handbook\s+of|"
    r"international\s+max\s+planck\s+research\s+school"
    r")\b",
    re.I,
)

_ACADEMIC_ABSTRACT_RE = re.compile(r"\b(?:abstract|zusammenfassung|keywords?\s*:)\b", re.I)
_ACADEMIC_SECTION_RE = re.compile(
    r"\b(?:references|bibliography|literaturverzeichnis|"
    r"1\.?\s+introduction|i\.?\s+introduction|1\.?\s+einleitung|"
    r"materials\s+and\s+methods|experimental\s+section|acknowledgements?|acknowledgments?)\b",
    re.I,
)

_NON_ACADEMIC_STRONG_RE = re.compile(
    r"\b(?:"
    # Rechnungen, Quittungen, Bestellungen (DE & EN)
    r"rechnungsnummer|rechnungs-?nr\.?|rechnungsdatum|kundennummer|"
    r"umsatzsteuer|ust-?id(?:nr)?\.?|mehrwertsteuer|mwst\.?|"
    r"nettobetrag|bruttobetrag|gesamtbetrag|zahlungsziel|sepa-?lastschrift|"
    r"kassenbon|quittung|lieferschein|auftragsbestätigung|bestellbestätigung|"
    r"invoice\s*(?:no\.?|number|#|date)|billing\s+address|amount\s+due|payment\s+due|"
    r"vat\s*(?:id|no\.?|number)|order\s+confirmation|purchase\s+order|"
    # Steuer, Behörden, Finanzen, Reisen, Verträge
    r"steuererklärung|einkommensteuer|steuerbescheid|finanzamt|elster|"
    r"lohnsteuerbescheinigung|gehaltsabrechnung|entgeltabrechnung|kontoauszug|"
    r"versicherungsschein|beitragsrechnung|mietvertrag|arbeitsvertrag|"
    r"kündigungsbestätigung|nebenkostenabrechnung|reisekostenabrechnung|"
    r"annahmeerklärung|meldebestätigung|buchungsbestätigung|online-?ticket|bahnticket|"
    r"boarding\s+pass|tax\s+return|bank\s+statement|flight\s+confirmation|booking\s+confirmation|"
    # Anleitungen & Handbücher (Alltagsgeräte)
    r"bedienungsanleitung|gebrauchsanweisung|montageanleitung|kurzanleitung|"
    r"betriebsanleitung|inbetriebnahme|sicherheitshinweise|"
    r"user(?:'s)?\s+manual|owner(?:'s)?\s+manual|instruction\s+manual|"
    r"operating\s+instructions|quick\s+start\s+guide|safety\s+instructions"
    r")\b",
    re.I,
)

_NON_ACADEMIC_CUE_RE = re.compile(
    r"\b(?:"
    r"rechnung|invoice|receipt|iban|bic|vertrag|contract|bescheid|kündigung|"
    r"anleitung|manual|garantie|warranty|bestellung|lieferung|abrechnung|"
    r"zahlungsbetrag|überweisung|kundenservice|hotline|seriennummer|artikelnummer|"
    r"e-?mail|betreff|absender"
    r")\b",
    re.I,
)

_TIMELESS_DOC_TITLE_RE = re.compile(
    r"\b(?:anleitung|bedienungsanleitung|gebrauchsanweisung|montageanleitung|kurzanleitung|"
    r"manual|guide|instructions|handbuch|rezept|recipe|broschüre|brochure|datenblatt|datasheet)\b",
    re.I,
)

_DB_CANCEL_RE = re.compile(r"\b(?:stornierungsbestätigung|stornierungsbeleg|cancellation\s+confirmation)\b", re.I)
_DB_TRAVEL_DATE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"ihre\s+reiseverbindung[^\n]{0,80}?(?:einfache\s+fahrt|hinfahrt|reise)\s+am\s+"
        r"(\d{1,2})\.(\d{1,2})\.((?:19|20)\d{2})",
        re.I,
    ),
    re.compile(
        r"your\s+itinerary[^\n]{0,80}?(?:outward|single)\s+journey\s+on\s+"
        r"(\d{1,2})\.(\d{1,2})\.((?:19|20)\d{2})",
        re.I,
    ),
    re.compile(r"fahrtantritt\s+am\s+(\d{1,2})\.(\d{1,2})\.((?:19|20)\d{2})", re.I),
    re.compile(
        r"(?:einfache\s+fahrt|hinfahrt|gültig\s+ab|valid\s+from)\s+(?:am\s+)?"
        r"(\d{1,2})\.(\d{1,2})\.((?:19|20)\d{2})",
        re.I,
    ),
)
_DB_TICKET_CONTENT_RE = re.compile(
    r"\b(?:online-?ticket|fahrkarte|normalpreis|sparpreis|super\s+sparpreis|flexpreis|"
    r"fahrtantritt|barcode\s+bitte\s+nicht\s+knicken)\b",
    re.I,
)
_DB_STOP_SECTION_RE = re.compile(
    r"(?:rückfahrt|return\s+journey|wichtige\s+nutzungshinweise|nutzungshinweise|"
    r"important\s+notes|bitte\s+informieren\s+sie\s+sich|gesamtpreis|auftragsnummer|ticketcode)",
    re.I,
)
_DB_DATE_CELL_RE = re.compile(r"^\d{1,2}\.\d{1,2}\.(?:(?:\d{2}|\d{4}))?$")
_DB_TIME_CELL_RE = re.compile(r"^(?:ab|an|dep|arr)\s+\d{1,2}:\d{2}$", re.I)


def _clean_db_station_name(raw_station: str) -> str:
    """Normalisiert einen DB-Bahnhofsnamen für Dateinamen (behält Bindestriche, Hbf und Umlaute)."""
    s = re.sub(r"\s+", " ", (raw_station or "").strip())
    s = s.replace("/", "-")
    s = re.sub(r'[<>:"\\|?*]', "", s)
    return s.strip(" -_.,;:")


def _is_deutsche_bahn_ticket(raw: _PdfRawInfo) -> bool:
    """Prüft eindeutig, ob es sich um ein Deutsche Bahn Online-Ticket oder eine DB-Reservierung handelt."""
    if not raw.page_texts:
        return False
    p1 = raw.page_texts[0]
    if not p1.strip() or _DB_CANCEL_RE.search(p1):
        return False

    pdf_title = (raw.pdf_info.get("title") or "").lower()
    has_db_title = "deutsche bahn" in pdf_title and any(
        k in pdf_title for k in ("online-ticket", "reservierung", "fahrkarte", "ticket")
    )
    has_civ = bool(re.search(r"\bCIV\s*1080\b", p1))
    has_db_brand = bool(re.search(r"(?:www\.bahn\.de|db\s+navigator|deutsche\s+bahn)", p1, re.I))
    has_ticket_structure = bool(
        re.search(r"(?:ihre\s+reiseverbindung|your\s+itinerary|fahrtantritt\s+am)", p1, re.I)
        or (re.search(r"\bauftragsnummer\b", p1, re.I) and re.search(r"\bticketcode\b", p1, re.I))
    )
    return has_db_title or ((has_civ or has_db_brand) and has_ticket_structure)


def _extract_db_stations_from_layout(page_dict: dict[str, Any]) -> tuple[str, str]:
    """Liest Abfahrts- und Ankunftsbahnhof koordinatenbasiert aus der 'Halt'-Spalte der DB-Verbindungstabelle."""
    # Alle Textzeilen mit Bounding-Box aus PyMuPDF-dict sammeln
    lines: list[tuple[float, float, float, float, str]] = []
    for block in page_dict.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            bbox = line.get("bbox")
            if not bbox:
                continue
            txt = "".join(str(sp.get("text", "")) for sp in line.get("spans", [])).strip()
            if txt:
                lines.append((float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]), txt))
    if not lines:
        return "", ""

    # Kopfzeile "Halt" / "Stop" (der ersten Verbindung / Hinfahrt) finden
    halt_hdr = None
    for item in sorted(lines, key=lambda ln: (ln[1], ln[0])):
        if item[4].lower() in ("halt", "stop"):
            halt_hdr = item
            break
    if halt_hdr is None:
        return "", ""

    x_halt, y_halt = halt_hdr[0], halt_hdr[1]
    # Rechte Grenze über "Datum"/"Date"-Spaltenkopf auf gleicher Höhe bestimmen
    x_col_end = x_halt + 125.0
    for item in lines:
        if item[4].lower() in ("datum", "date") and abs(item[1] - y_halt) <= 6.0 and item[0] > x_halt + 30.0:
            x_col_end = item[0] - 6.0
            break

    # Vertikales Ende der ersten Reiseverbindung (vor Rückfahrt oder Nutzungshinweisen)
    y_stop = 9999.0
    for item in lines:
        if item[1] <= y_halt + 4.0:
            continue
        if _DB_STOP_SECTION_RE.search(item[4]):
            y_stop = min(y_stop, item[1])

    # Zeilen in der Datum/Zeit-Spalte zur Erkennung umbrochener zweizeiliger Bahnhofsnamen sammeln
    date_ys = [
        item[1]
        for item in lines
        if (y_halt + 2.0) < item[1] < (y_stop - 1.0)
        and item[0] >= x_col_end
        and (_DB_DATE_CELL_RE.match(item[4]) or _DB_TIME_CELL_RE.match(item[4]))
    ]

    raw_halt_lines = sorted(
        (
            item
            for item in lines
            if (y_halt + 2.0) < item[1] < (y_stop - 1.0)
            and (x_halt - 10.0) <= item[0] < x_col_end
        ),
        key=lambda ln: (ln[1], ln[0]),
    )

    stations: list[tuple[float, str]] = []
    for x0, y0, _x1, _y1, txt in raw_halt_lines:
        if txt.lower() in ("halt", "stop") or _DB_DATE_CELL_RE.match(txt) or _DB_TIME_CELL_RE.match(txt):
            continue
        if re.fullmatch(r"\d+[A-Za-z]?", txt):
            continue
        if stations and abs(y0 - stations[-1][0]) <= 3.0:
            # Gleiche visuelle Zeile -> Spans verbinden
            stations[-1] = (stations[-1][0], f"{stations[-1][1]} {txt}".strip())
        elif stations and date_ys and not any(abs(y0 - dy) <= 4.5 for dy in date_ys) and (y0 - stations[-1][0]) < 15.0:
            # Fortsetzungszeile eines langen, umbrochenen Bahnhofsnamens
            stations[-1] = (stations[-1][0], f"{stations[-1][1]} {txt}".strip())
        else:
            stations.append((y0, txt))

    cleaned = [_clean_db_station_name(s) for _, s in stations if _clean_db_station_name(s)]
    if len(cleaned) >= 2:
        return cleaned[0], cleaned[-1]
    return "", ""


def _extract_db_stations_from_text(page_text: str) -> tuple[str, str]:
    """Textbasierter Fallback für DB-Bahnhöfe (Verbindungstabelle oder Kurzbox 'Einfache Fahrt A -> B')."""
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    # 1) Tabellen-Kopf: Halt / Datum / Zeit ... Reservierung / Hinweise -> folgende Zeilen bis Datum DD.MM.
    for idx, ln in enumerate(lines):
        if ln.lower() in ("halt", "stop") and idx + 1 < len(lines) and lines[idx + 1].lower() in ("datum", "date"):
            start = idx + 2
            while start < len(lines) and lines[start].lower() in (
                "zeit",
                "time",
                "gleis",
                "platform",
                "produkte",
                "products",
                "reservierung / hinweise",
                "reservation / notes",
            ):
                start += 1
            cand: list[str] = []
            for j in range(start, min(len(lines), start + 16)):
                val = lines[j]
                if _DB_DATE_CELL_RE.match(val) or _DB_TIME_CELL_RE.match(val) or _DB_STOP_SECTION_RE.search(val):
                    break
                if not re.fullmatch(r"\d+[A-Za-z]?", val):
                    c = _clean_db_station_name(val)
                    if c:
                        cand.append(c)
            if len(cand) >= 2:
                return cand[0], cand[-1]

    # 2) Kurzbox ohne Verbindungstabelle: "Einfache Fahrt Kassel -> Dortmund" oder über 2 Zeilen vor "Via:"
    m_arrow = re.search(
        r"(?:einfache\s+fahrt|hinfahrt|hin-\s*und\s*rückfahrt)\s+([^\n→\->]{2,45}?)\s*(?:→|->|=>)\s*([^\n]{2,45})",
        page_text,
        re.I,
    )
    if m_arrow:
        dep = _clean_db_station_name(m_arrow.group(1))
        arr = _clean_db_station_name(m_arrow.group(2))
        if dep and arr:
            return dep, arr

    m_box = re.search(
        r"(?:einfache\s+fahrt|hinfahrt)\s+([A-Za-zÄÖÜäöüß][^\n]{1,40})\r?\n\s*([A-Za-zÄÖÜäöüß][^\n]{1,40})\r?\n\s*Via:",
        page_text,
        re.I,
    )
    if m_box:
        dep = _clean_db_station_name(m_box.group(1))
        arr = _clean_db_station_name(m_box.group(2))
        if dep and arr:
            return dep, arr

    return "", ""


def extract_db_ticket_metadata(raw: _PdfRawInfo, *, language: str = "de") -> dict[str, Any] | None:
    """Erkennt DB Online-Tickets und DB-Sitzplatzreservierungen lokal (0 ms).

    - Ticket:      DB_YYYY-MM-DD_Abfahrtsbahnhof_Ankunftsbahnhof
    - Reservierung: DB_YYYY-MM-DD_Abfahrtsbahnhof_Ankunftsbahnhof_Sitzplatz (DE) bzw. _Seat (EN)
    """
    if not _is_deutsche_bahn_ticket(raw):
        return None

    p1 = raw.page_texts[0]

    # 1) Reisedatum (streng Fahrtantritt / Reiseverbindung, niemals Buchungsdatum!)
    date_iso = ""
    for pat in _DB_TRAVEL_DATE_PATTERNS:
        m = pat.search(p1)
        if m:
            day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 1 <= day <= 31 and 1 <= month <= 12:
                date_iso = f"{year:04d}-{month:02d}-{day:02d}"
                break

    # 2) Abfahrts- und Ankunftsbahnhof (Layout zuerst, danach Text-Fallback)
    dep, arr = "", ""
    if raw.page_dicts:
        dep, arr = _extract_db_stations_from_layout(raw.page_dicts[0])
    if not (dep and arr):
        dep, arr = _extract_db_stations_from_text(p1)

    if not (date_iso and dep and arr):
        return None

    pdf_title = (raw.pdf_info.get("title") or "").lower()
    has_ticket_markers = bool(_DB_TICKET_CONTENT_RE.search(p1)) or ("online-ticket" in pdf_title) or ("fahrkarte" in pdf_title)
    is_reservation_only = (not has_ticket_markers) and (
        "reservierung" in pdf_title or bool(re.search(r"(?:^|\n)\s*Reservierung\s*(?:\n|$)", p1, re.I))
    )

    stem = f"DB_{date_iso}_{dep}_{arr}"
    if is_reservation_only:
        res_suffix = "Seat" if (language or "").strip().lower().startswith("en") else "Sitzplatz"
        stem = f"{stem}_{res_suffix}"

    return {
        "date_iso": date_iso,
        "departure": dep,
        "arrival": arr,
        "is_reservation_only": is_reservation_only,
        "title": stem,
    }


def _has_academic_or_thesis_markers(raw: _PdfRawInfo) -> bool:
    """Erkennt eindeutige Paper-, Thesis- oder Fachbuch-Merkmale, damit diese niemals als sonstiges Dokument gelten."""
    front = "\n".join(raw.page_texts[:4])
    combined = f"{front}\n{raw.last_page_text}"
    if _THESIS_MARKER_RE.search(front):
        return True
    if _ACADEMIC_STRONG_RE.search(front):
        return True
    if _BOOK_PUBLISHER_RE.search(front):
        return True
    has_abs = bool(_ACADEMIC_ABSTRACT_RE.search(front))
    has_sec = bool(_ACADEMIC_SECTION_RE.search(combined))
    et_al_count = len(re.findall(r"\bet\s+al\.", combined, re.I))
    if has_abs and (has_sec or et_al_count >= 1):
        return True
    if has_sec and et_al_count >= 2:
        return True
    return False


def _detect_non_academic_document_hint(raw: _PdfRawInfo) -> bool:
    """Erkennt starke Hinweise auf Alltagsdokumente (Rechnungen, Steuer, Anleitungen, Verträge, Bescheide)."""
    front = "\n".join(raw.page_texts[:3])
    if not front.strip():
        return False
    if _NON_ACADEMIC_STRONG_RE.search(front):
        return True
    cues = {m.group(0).lower() for m in _NON_ACADEMIC_CUE_RE.finditer(front)}
    return len(cues) >= 2


def _clean_general_document_title(raw_title: str, *, date_prefix: str = "", max_length: int = 70) -> str:
    """Bereinigt eine KI-Zusammenfassung für sonstige Dokumente (kompakt, ohne doppeltes Datum, ohne .pdf)."""
    t = clean_raw_title(raw_title)
    t = re.sub(r"\.pdf$", "", t, flags=re.I).strip(" -_.,;:")
    if date_prefix:
        t = re.sub(rf"^{re.escape(date_prefix)}[\s\-_]+", "", t, flags=re.I).strip(" -_.,;:")
    # Mehrfache Trennzeichen glätten
    t = re.sub(r"\s*-\s*", "-", t) if "-" in t and " " not in t.replace(" - ", "-") else re.sub(r"\s+", " ", t)
    t = re.sub(r"-{2,}", "-", t).strip(" -_.,;:")
    if len(t) > max_length:
        cut = t[:max_length].rsplit("-", 1)[0] if "-" in t[:max_length] else t[:max_length].rsplit(" ", 1)[0]
        t = (cut if len(cut) >= 12 else t[:max_length]).rstrip(" -_.,;:")
    return t


def _detect_is_book(
    raw: _PdfRawInfo,
    isbn: str,
    has_journal_citation: bool,
    crossref_data: dict[str, Any] | None,
    *,
    non_academic_hint: bool = False,
) -> bool:
    """Erkennt zuverlässig, ob eine PDF ein Buch/Lehrbuch/Monographie statt eines Journal-Papers ist."""
    if crossref_data and crossref_data.get("doc_type") == "book":
        return True
    if crossref_data and crossref_data.get("journal_full"):
        return False
    if has_journal_citation:
        return False
    if isbn and raw.page_count >= 15:
        return True
    # Eine 60-seitige Bedienungsanleitung ohne ISBN/Verlag ist kein Fachbuch
    if non_academic_hint:
        return False
    if raw.page_count >= 50:
        return True
    front_combined = "\n".join(raw.page_texts[:6])
    if raw.page_count >= 25 and _BOOK_PUBLISHER_RE.search(front_combined) and _extract_edition_from_texts(raw.page_texts[:6]):
        return True
    return False


def _is_valid_pdf_info_title(raw_title: str) -> bool:
    t = clean_raw_title(raw_title)
    if len(t) < 6:
        return False
    return _is_plausible_title(t)


def extract_local_metadata(
    raw: _PdfRawInfo,
    custom_journals: dict[str, str] | None = None,
    doi: str = "",
    *,
    ignore_arxiv: bool = False,
) -> dict[str, Any]:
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
        cand = _extract_first_author_from_line(xmp["creator"])
        if _is_plausible_author(cand):
            first_author = cand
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
        cand = _extract_first_author_from_line(auth_val)
        if _is_plausible_author(cand):
            first_author = cand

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

    # 4. Layout-Analyse (Schriftgrößen) auf der eigentlichen Artikel-Startseite (bei Büchern auch Folgeseiten)
    article_page_idx = 1 if (raw.is_cover_page and len(raw.page_dicts) >= 2) else 0
    if raw.page_count >= 40 and not raw.is_cover_page and not (journal_full and volume):
        for p_idx in range(min(6, len(raw.page_dicts))):
            if full_title and first_author:
                break
            layout_title, layout_author = _extract_title_and_author_by_layout(raw.page_dicts[p_idx])
            if not full_title and layout_title:
                full_title = layout_title
            if not first_author and layout_author:
                first_author = layout_author
    else:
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

    # 5. Running Header "Ahrend et al." / "Holzinger et al." als Fallback für Erstautor (nur für Paper)
    if not first_author and raw.page_count < 50:
        for p_idx in range(1, min(3, len(raw.page_texts))):
            m_auth = _RUNNING_AUTHOR_RE.search(raw.page_texts[p_idx])
            if m_auth:
                cand = normalize_surname(m_auth.group(1))
                if _is_plausible_author(cand):
                    first_author = cand
                    break

    # 6. arXiv-Erkennung (neue '2401.12345' und klassische 'cond-mat/0110442v1' IDs)
    arxiv_id = "" if ignore_arxiv else extract_arxiv_id(raw, doi=doi)
    if arxiv_id and not journal_full:
        journal_full = "arXiv"
        pages = format_arxiv_article_id(arxiv_id)
        if not year:
            year = _year_from_arxiv_id(arxiv_id)

    # 7. Buch-Spezifika (validierte ISBNs, Auflage, Copyright-Jahr, "Edited by ..." auf Seiten 1–10)
    isbns = extract_isbns(raw)
    isbn = isbns[0] if isbns else ""
    edition = _extract_edition_from_texts(raw.page_texts[:10])
    if raw.page_count >= 40 or isbn:
        book_year = _extract_book_year(raw.page_texts[:10])
        if book_year:
            year = year or book_year
        # Bei 2-Autoren-Buch aus PDF-Info beide Nachnamen übernehmen (z.B. "Happel-Brenner")
        if info.get("author"):
            all_auths = _extract_all_authors_from_line(info["author"])
            if len(all_auths) == 2:
                first_author = _format_book_authors(all_auths)
        if not first_author:
            ed_author = _extract_book_editor_or_author(raw.page_texts[:6])
            if ed_author:
                first_author = ed_author

    # 8. Jahr-Fallback aus Text (accepted/published/Copyright VOR Received bevorzugen!)
    if not year and raw.page_texts:
        head_text = _slice_before_cutoff(raw.page_texts[article_page_idx])
        for ypat in (
            r"(?:published\s+online|available\s+online|published|accepted)[^\n]{0,45}\b((?:18|19|20)\d{2})\b",
            r"(?:\u00a9|copyright|\(c\))[^\n]{0,30}\b((?:18|19|20)\d{2})\b",
            r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+((?:18|19|20)\d{2})\b",
            r"(?:created|written|submitted|dated|revised|draft|stand)[^\n]{0,30}\b((?:19|20)\d{2})\b",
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
        "isbns": isbns,
        "arxiv_id": arxiv_id,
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


def _looks_like_toc_or_boilerplate_page(text: str) -> bool:
    """Erkennt reine Inhaltsverzeichnisse, Leer- und Digitalisierungs-Deckseiten bei Büchern."""
    s = text.strip()
    if len(s) < 12:
        return True
    low = s.lower()
    if "this page intentionally left blank" in low or "digitized by the internet archive" in low:
        return True
    head = s[:120].lower()
    if re.search(r"\b(?:table\s+of\s+contents|contents|inhaltsverzeichnis|fundamental\s+constants)\b", head):
        if len(s) > 350 or s.count("...") >= 2 or len(re.findall(r"\b\d+\.\d+\b", s)) >= 4:
            return True
    if len(re.findall(r"\.{4,}", s)) >= 4:
        return True
    return False


def _build_llm_front_matter_text(raw: _PdfRawInfo, is_book: bool) -> str:
    """Stellt kompakten Text (Titelseiten + Impressum, ohne Inhaltsverzeichnisse) für die KI-Extraktion zusammen."""
    chunks: list[str] = []
    if is_book or raw.page_count >= 40:
        for idx, txt in enumerate(raw.page_texts[:10]):
            cleaned = txt.strip()
            if not cleaned or _looks_like_toc_or_boilerplate_page(cleaned):
                continue
            chunks.append(f"--- Page {idx + 1} ---\n{cleaned[:850]}")
            if sum(len(c) for c in chunks) >= 2700:
                break
        # Fallback, falls alle Seiten sehr kurz oder als TOC klassifiziert wurden
        if not chunks:
            for idx, txt in enumerate(raw.page_texts[:6]):
                cleaned = txt.strip()
                if cleaned:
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


def is_si_filename(pdf_path: Path | str | None) -> bool:
    """Erkennt anhand des Dateinamens, ob es sich um Supplemental Information (SI / ESI) handelt."""
    if not pdf_path:
        return False
    stem = Path(pdf_path).stem.strip()
    if not stem:
        return False
    if _SI_STANDALONE_FILENAME_RE.match(stem):
        return True
    if _SI_FILENAME_WORD_RE.search(stem):
        return True
    if _SI_FILENAME_SHORT_RE.search(stem):
        return True
    return False


def strip_si_filename_suffix(stem: str) -> str:
    """Entfernt typische SI/ESI-Suffixe am Ende eines Dateinamens, um den Basis-Stamm des Hauptpapers zu erhalten."""
    cur = (stem or "").strip()
    if not cur or _SI_STANDALONE_FILENAME_RE.match(cur):
        return ""
    for _ in range(3):
        nxt = _SI_FILENAME_WORD_RE.sub("", cur)
        nxt = _SI_FILENAME_SHORT_RE.sub("", nxt)
        nxt = nxt.rstrip(" _-.")
        if nxt == cur:
            break
        cur = nxt
    return cur


def detect_is_supplemental(raw: _PdfRawInfo, pdf_path: Path | None = None) -> bool:
    """Erkennt zuverlässig Supplemental Information (SI / ESI) über Dateinamen und PDF-Inhalt.

    Achtet darauf, normale Hauptpaper mit bloßer Fußnote ('ESI available') NICHT fälschlich als SI zu markieren.
    """
    if pdf_path is not None and is_si_filename(pdf_path):
        return True
    if not raw.page_texts:
        return False

    p1 = raw.page_texts[0]
    if not p1.strip():
        return False

    # 1. Explizite Verlags-SI-Header (z. B. "Electronic Supplementary Material (ESI) for Lab on a Chip")
    if _SI_BANNER_RE.search(p1):
        return True

    # 2. Eigenständige SI-Überschrift in den ersten Zeilen von Seite 1 (keine Fußnote!)
    non_empty_lines = [ln.strip() for ln in p1.splitlines() if ln.strip()]
    for line in non_empty_lines[:8]:
        if _SI_FOOTNOTE_EXCLUDE_RE.search(line):
            continue
        if _SI_HEADING_LINE_RE.match(line):
            return True

    # 3. Dokument beginnt direkt mit S1./Table S1/Figure S1 ohne normale Paper-Struktur (Abstract/Introduction)
    has_paper_structure = bool(re.search(r"\b(?:Abstract|1\.\s*Introduction|I\.\s*INTRODUCTION|Introduction)\b", p1, re.I))
    if not has_paper_structure:
        for line in non_empty_lines[:10]:
            if _SI_S_SECTION_RE.match(line):
                return True

    return False


def _norm_stem_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def _stem_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]{3,}", (text or "").lower())
        if tok not in {"pdf", "main", "paper", "article", "the", "and", "for", "with", "from"}
    }


def _extract_distinctive_terms(text: str, limit: int = 45) -> set[str]:
    """Extrahiert markante Fachbegriffe (>= 6 Zeichen) von Seite 1 für den Inhaltsabgleich SI ↔ Hauptpaper."""
    terms: list[str] = []
    seen: set[str] = set()
    for word in re.findall(r"[A-Za-z][A-Za-z0-9\-]{5,}", text or ""):
        low = word.lower().strip("-")
        if len(low) < 6 or low in _SI_STOPWORDS or low in seen:
            continue
        seen.add(low)
        terms.append(low)
        if len(terms) >= limit:
            break
    return set(terms)


def _read_pdf_first_page_probe(pdf_path: Path) -> tuple[str, str, int]:
    """Liest sehr schnell nur Seite 1 (Text + ggf. DOI aus Links/Metadaten) für das SI-Ordner-Pairing."""
    with _PYMUPDF_LOCK:
        with _open_pdf_doc(pdf_path) as doc:
            page_count = len(doc)
            if page_count <= 0:
                return "", "", 0
            page = doc[0]
            text = page.get_text("text") or ""
            doi = ""
            meta = doc.metadata or {}
            for k in ("subject", "keywords", "title"):
                v = str(meta.get(k, "") or "")
                m = _DOI_RE.search(v)
                if m:
                    doi = clean_doi(m.group(1))
                    break
            if not doi:
                try:
                    for link in page.get_links() or []:
                        uri = unquote(str(link.get("uri", "")))
                        m = _DOI_RE.search(uri)
                        if m:
                            doi = clean_doi(m.group(1))
                            break
                except Exception:
                    pass
            if not doi:
                m = _DOI_RE.search(_slice_before_cutoff(text))
                if m:
                    doi = clean_doi(m.group(1))
            return text, doi, page_count


def _probe_looks_like_si(p1_text: str, pdf_path: Path) -> bool:
    raw_probe = _PdfRawInfo(page_texts=[p1_text] if p1_text else [], page_count=1)
    return detect_is_supplemental(raw_probe, pdf_path)


def find_main_paper_for_si(
    si_path: Path,
    si_raw: _PdfRawInfo,
    *,
    si_doi: str = "",
    si_local: dict[str, Any] | None = None,
    filename_only: bool = False,
) -> Path | None:
    """Sucht im selben Ordner automatisch nach der zugehörigen Hauptpaper-PDF für eine SI-Datei (nur lesend)."""
    parent = si_path.parent
    if not parent.is_dir():
        return None
    try:
        self_key = os.path.normcase(str(si_path.resolve()))
    except OSError:
        self_key = os.path.normcase(str(si_path))

    siblings: list[Path] = []
    try:
        for cand in parent.iterdir():
            if not cand.is_file() or cand.suffix.lower() != ".pdf":
                continue
            try:
                cand_key = os.path.normcase(str(cand.resolve()))
            except OSError:
                cand_key = os.path.normcase(str(cand))
            if cand_key == self_key:
                continue
            if is_si_filename(cand):
                continue
            siblings.append(cand)
    except OSError:
        return None

    if not siblings:
        return None

    # --- Stufe 1: Schneller Dateinamen-Abgleich (0 ms, ohne fremde PDFs zu öffnen) ---
    base_stem = strip_si_filename_suffix(si_path.stem)
    norm_base = _norm_stem_key(base_stem)
    base_tokens = _stem_tokens(base_stem)
    # Verlags-ID-Muster wie Elsevier "1-s2.0-S1438463926000696-mmc1" -> "1-s2.0-S1438463926000696"
    # oder RSC "c3lc50816a1" -> "c3lc50816a"
    rsc_base = re.sub(r"\d+$", "", si_path.stem.strip()) if re.match(r"^[a-z]\d[a-z]{2}\d{5}[a-z]\d+$", si_path.stem.strip(), re.I) else ""

    filename_scored: list[tuple[float, Path]] = []
    for cand in siblings:
        norm_cand = _norm_stem_key(cand.stem)
        score = 0.0
        if norm_base and norm_cand == norm_base:
            score = 100.0
        elif rsc_base and norm_cand == _norm_stem_key(rsc_base):
            score = 92.0
        elif norm_base and len(norm_base) >= 10:
            # z. B. "1-s2.0-S1438463926000696-mmc1" -> "1-s2.0-S1438463926000696-main"
            if norm_cand.startswith(norm_base) or norm_base.startswith(norm_cand):
                ratio = min(len(norm_base), len(norm_cand)) / max(len(norm_base), len(norm_cand))
                if ratio >= 0.65:
                    score = 80.0 + 15.0 * ratio
        if score == 0.0 and len(base_tokens) >= 3:
            cand_tokens = _stem_tokens(cand.stem)
            if cand_tokens:
                shared = len(base_tokens & cand_tokens)
                union = len(base_tokens | cand_tokens)
                jaccard = shared / union if union else 0.0
                if shared >= 3 and jaccard >= 0.60:
                    score = 65.0 + 25.0 * jaccard
        if score >= 70.0:
            filename_scored.append((score, cand))

    if filename_scored:
        filename_scored.sort(key=lambda item: (-item[0], item[1].name.lower()))
        for _score, cand in filename_scored[:3]:
            if filename_only:
                return cand
            try:
                p1_text, _, _ = _read_pdf_first_page_probe(cand)
                if not _probe_looks_like_si(p1_text, cand):
                    return cand
            except Exception:
                continue

    if filename_only:
        return None

    # --- Stufe 2: Inhalts- & Metadaten-Abgleich im selben Ordner (z. B. "esi.pdf" neben "paper.pdf") ---
    si_p1 = si_raw.page_texts[0] if si_raw.page_texts else ""
    si_terms = _extract_distinctive_terms(si_p1)
    si_year = (si_local or {}).get("year", "")
    si_journal = ((si_local or {}).get("journal_full") or (si_local or {}).get("journal") or "").lower().strip()
    norm_si_doi = clean_doi(si_doi).lower() if si_doi else ""

    if not norm_si_doi and len(si_terms) < 3:
        return None

    # Maximal 25 Geschwister-PDFs prüfen (bei sehr großen Ordnern zuerst nach zeitlicher Nähe sortieren)
    try:
        si_mtime = si_path.stat().st_mtime
        siblings_sorted = sorted(siblings, key=lambda p: abs(p.stat().st_mtime - si_mtime))
    except OSError:
        siblings_sorted = siblings
    candidates_to_probe = siblings_sorted[:25]

    best_score = 0.0
    best_cand: Path | None = None
    for cand in candidates_to_probe:
        try:
            cand_p1, cand_doi, _ = _read_pdf_first_page_probe(cand)
        except Exception:
            continue
        if not cand_p1.strip() or _probe_looks_like_si(cand_p1, cand):
            continue

        if norm_si_doi and cand_doi and clean_doi(cand_doi).lower() == norm_si_doi:
            return cand

        cand_terms = _extract_distinctive_terms(cand_p1, limit=80)
        shared_terms = si_terms & cand_terms
        if len(shared_terms) < 4:
            continue

        score = float(min(54, len(shared_terms) * 6))
        cand_low = cand_p1.lower()
        if si_year and re.search(rf"\b{re.escape(si_year)}\b", cand_p1):
            score += 18.0
        if si_journal and len(si_journal) >= 4 and si_journal in cand_low:
            score += 24.0
        if re.search(r"\b(?:supplementary|supporting\s+information|esi)\b", cand_low):
            score += 12.0

        if score > best_score:
            best_score = score
            best_cand = cand

    return best_cand if best_score >= 54.0 else None


def copy_main_metadata_to_si(
    main_meta: PaperMetadata,
    *,
    main_path: Path | str,
    si_page_count: int = 0,
    keep_custom_filename: str = "",
) -> PaperMetadata:
    """Erstellt eine sauber verknüpfte SI-Metadaten-Kopie vom zugehörigen Hauptpaper."""
    meta = deepcopy(main_meta)
    meta.is_supplemental = True
    meta.paired_main_path = str(main_path)
    meta.custom_filename = keep_custom_filename
    meta.warnings_ignored = False
    if si_page_count > 0:
        meta.page_count = si_page_count
    return meta


_MATCH_STOPWORDS = frozenset(
    "the and for with from into onto via its are der die das und mit von für den des dem ein eine einer".split()
)
_REPLY_WORDS = frozenset({"comment", "comments", "reply", "response", "erratum", "corrigendum", "kommentar", "antwort"})
_MATCH_CHAR_MAP = str.maketrans({"ß": "ss", "ø": "o", "Ø": "o", "ł": "l", "Ł": "l", "đ": "d", "æ": "ae", "Æ": "ae"})


def _match_tokens(text: str) -> list[str]:
    """Zerlegt Text für den Vergleich in Wörter: ohne Akzente, Ligaturen, Trennstriche und Großschreibung."""
    joined = re.sub(r"(?<=\w)[-\u00ad\u2010]\s*\n\s*(?=\w)", "", text)
    plain = unicodedata.normalize("NFKD", joined.translate(_MATCH_CHAR_MAP))
    plain = "".join(ch for ch in plain if not unicodedata.combining(ch))
    return re.findall(r"[^\W_]+", plain.lower())


def _title_in_tokens(title: str, tokens: list[str]) -> bool:
    """Prüft, ob der Titel (auch leicht abweichend geschrieben) zusammenhängend im Text steht."""
    title_tokens = _match_tokens(title)
    if not title_tokens:
        return False
    compact_title = "".join(title_tokens)
    is_reply = bool(_REPLY_WORDS & set(title_tokens[:3]))

    def _quoted_in_reply(start: int) -> bool:
        # "Comment on '<Titel>'" enthält den Titel der kommentierten Arbeit, ist aber eine andere Arbeit
        return not is_reply and bool(_REPLY_WORDS & set(tokens[max(0, start - 3) : start]))

    # 1. Wörtlich, unabhängig von Leerzeichen ("Fe 3 O 4" = "Fe3O4")
    if len(compact_title) >= 8:
        pos = "".join(tokens).find(compact_title)
        if pos >= 0:
            length = 0
            for idx, tok in enumerate(tokens):
                length += len(tok)
                if length > pos:
                    return not _quoted_in_reply(idx)

    # 2. Mindestens 70 % der wichtigen Wörter innerhalb eines titelgroßen Ausschnitts
    wanted = {t for t in title_tokens if len(t) >= 3 and t not in _MATCH_STOPWORDS}
    if len(wanted) < 3:
        return False
    window = int(len(title_tokens) * 1.5) + 3
    needed = math.ceil(len(wanted) * 0.7)
    counts: dict[str, int] = {}
    for idx, tok in enumerate(tokens):
        if tok in wanted:
            counts[tok] = counts.get(tok, 0) + 1
        old = tokens[idx - window] if idx >= window else ""
        if old in counts:
            counts[old] -= 1
            if not counts[old]:
                del counts[old]
        if len(counts) >= needed:
            first = next(i for i in range(max(0, idx - window + 1), idx + 1) if tokens[i] in counts)
            return not _quoted_in_reply(first)
    return False


def _author_in_tokens(author: str, tokens: list[str]) -> bool:
    name_tokens = _match_tokens(author)
    if not name_tokens:
        return False
    variants = {"".join(name_tokens)}
    variants.add("".join(_match_tokens(re.sub(r"[äöü]", lambda m: {"ä": "ae", "ö": "oe", "ü": "ue"}[m.group()], author.lower()))))
    token_set = set(tokens)
    if variants & token_set or set(name_tokens) <= token_set:
        return True
    # Zerlegte Akzente ("M¨uller" -> "m", "uller"); bei kurzen Namen wäre das zu unscharf
    compact = "".join(tokens)
    return any(len(v) >= 5 and v in compact for v in variants)


def _compare_online_record(record: dict[str, Any], raw: _PdfRawInfo) -> str:
    """Vergleicht einen Online-Treffer mit den ersten Seiten der PDF: "match", "partial" oder "mismatch"."""
    title = clean_raw_title(record.get("full_title") or "")
    author = record.get("first_author") or ""
    # Ohne lesbaren Text (Scan) oder ohne Vergleichsdaten ist keine Aussage möglich
    if raw.total_front_chars < 200 or not title:
        return "match"
    page_limit = len(raw.page_texts) if len(raw.page_texts) > 3 else (3 if raw.is_cover_page else 2)
    tokens = _match_tokens("\n".join(_slice_before_cutoff(p) for p in raw.page_texts[:page_limit]))
    title_found = _title_in_tokens(title, tokens)
    author_found = _author_in_tokens(author, tokens)
    if title_found and (author_found or not author):
        return "match"
    # Bei Büchern (Herausgeber statt Autor) genügt ein aussagekräftiger Titel, nicht aber "Surface Forces"
    if title_found and record.get("doc_type") == "book":
        if len({t for t in _match_tokens(title) if len(t) >= 3 and t not in _MATCH_STOPWORDS}) >= 4:
            return "match"
    return "partial" if (title_found or author_found) else "mismatch"


_MAX_DOI_LOOKUPS = 3


def _lookup_own_doi(
    raw: _PdfRawInfo,
    settings: AppSettings,
    config_store: ConfigStore | None,
) -> tuple[str, dict[str, Any] | None, str]:
    """Sucht unter den DOIs der PDF die eigene und fragt sie bei Crossref ab.

    Rückgabe: (DOI, Crossref-Daten, Urteil). Das Urteil ist "match", "partial" oder "mismatch" (Daten der ersten
    DOI, die weder in Titel noch in Autor zur PDF passen) bzw. "" ohne Crossref-Daten.
    """
    candidates: dict[str, bool] = {}
    for doi, trusted in _iter_doi_candidates(raw):
        candidates.setdefault(doi, trusted)
        if len(candidates) >= _MAX_DOI_LOOKUPS:
            break
    first_doi = next(iter(candidates), "")
    if not settings.online_doi_lookup:
        return first_doi, None, ""

    fallback: tuple[str, dict[str, Any] | None, str] | None = None
    for doi, trusted in candidates.items():
        if _ARXIV_DOI_RE.match(doi):
            # arXiv-DOIs beantwortet die arXiv-Abfrage; dort wird ebenfalls verglichen
            fallback = fallback or (doi, None, "")
            continue
        record = fetch_crossref_metadata(doi, timeout=settings.crossref_timeout, config_store=config_store)
        if not record:
            if doi == first_doi:
                return doi, None, ""
            continue
        verdict = "match" if trusted else _compare_online_record(record, raw)
        if verdict == "match":
            return doi, record, verdict
        if fallback is None or (fallback[2] == "mismatch" and verdict == "partial"):
            fallback = (doi, record, verdict)
    return fallback or (first_doi, None, "")


def extract_fast_stage(
    pdf_path: Path,
    settings: AppSettings,
    custom_journals: dict[str, str] | None = None,
    config_store: ConfigStore | None = None,
    *,
    refresh: bool = False,
    _allow_si_pairing: bool = True,
) -> FastExtractionResult:
    """Stufe 1 (Fast Lane): Lokales PyMuPDF-Parsing, DOI (Crossref) / ISBN (DNB & Open Library) und Regel-Titel.

    Blockiert nie auf der lokalen KI – Dateien ohne KI-Bedarf sind sofort fertig, und Dateien mit
    KI-Bedarf liefern sofort eine nutzbare Vorschau + kompakten Front-Matter-Text (~2,5 KB) für Stufe 2.
    Mit `refresh` werden Online-Angaben neu abgefragt statt aus dem Zwischenspeicher gelesen.
    """
    # Bei Supplements läuft hierin die Analyse des Hauptpapers; danach gilt wieder der vorherige Zustand
    previous = dict(vars(_current_analysis))
    _current_analysis.settings = settings
    _current_analysis.refresh = refresh or previous.get("refresh", False)
    _current_analysis.online_failed = False
    try:
        return _extract_fast_stage(pdf_path, settings, custom_journals, config_store, _allow_si_pairing)
    finally:
        vars(_current_analysis).clear()
        vars(_current_analysis).update(previous)


def _extract_fast_stage(
    pdf_path: Path,
    settings: AppSettings,
    custom_journals: dict[str, str] | None,
    config_store: ConfigStore | None,
    _allow_si_pairing: bool,
) -> FastExtractionResult:
    raw = _read_pdf_raw(pdf_path)
    is_supplemental = detect_is_supplemental(raw, pdf_path)
    doi, crossref_data, doi_verdict = _lookup_own_doi(raw, settings, config_store)
    arxiv_id, arxiv_is_own = _find_arxiv_id(raw, doi=doi)
    local_data = extract_local_metadata(raw, custom_journals=custom_journals, doi=doi)
    has_local_journal_cite = bool(local_data["journal_full"] and local_data["volume"])

    # Gehört die DOI zu einer zitierten Arbeit, gelten die lokalen Angaben. Fehlen diese (oder ist es eine SI,
    # deren DOI das Hauptpaper meint), bleiben die Online-Daten mit Warnung.
    has_local_identity = bool(local_data["full_title"] and local_data["first_author"])
    foreign_id_ignored = False
    if doi_verdict == "mismatch" and has_local_identity and not is_supplemental:
        crossref_data = None
        doi = ""
        foreign_id_ignored = True
        local_data = extract_local_metadata(raw, custom_journals=custom_journals)
    online_match_unsure = bool(crossref_data) and doi_verdict != "match"
    if crossref_data:
        # Schutz: Nur bei echten Büchern (mit ISBN und ohne Journal-Deckblatt/-Zitierzeile) darf
        # eine zitierte Paper-DOI im Vorwort das Buch nicht überschreiben. Lange Review-Paper (z. B. 141 S.) bleiben Paper!
        if (
            raw.page_count >= 50
            and crossref_data.get("doc_type") != "book"
            and bool(local_data.get("isbns"))
            and not has_local_journal_cite
            and not raw.is_cover_page
        ):
            crossref_data = None
            online_match_unsure = False

    # --- Supplemental Information: Automatisches Koppeln mit Hauptpaper im selben Ordner ---
    paired_main: Path | None = None
    if is_supplemental and _allow_si_pairing:
        if crossref_data:
            # SI hat schon eigene DOI -> nur schneller Dateinamen-Link fürs Live-Sync in der GUI
            paired_main = find_main_paper_for_si(
                pdf_path, raw, si_doi=doi, si_local=local_data, filename_only=True
            )
        else:
            paired_main = find_main_paper_for_si(
                pdf_path, raw, si_doi=doi, si_local=local_data, filename_only=False
            )
            if paired_main is not None:
                try:
                    main_fast = extract_fast_stage(
                        paired_main,
                        settings=settings,
                        custom_journals=custom_journals,
                        config_store=config_store,
                        _allow_si_pairing=False,
                    )
                    si_meta = copy_main_metadata_to_si(
                        main_fast.metadata,
                        main_path=paired_main,
                        si_page_count=raw.page_count,
                    )
                    si_meta.rebuild_warnings(settings=settings)
                    return FastExtractionResult(
                        metadata=si_meta,
                        needs_ai_metadata=main_fast.needs_ai_metadata,
                        needs_ai_title=main_fast.needs_ai_title,
                        front_matter_text=main_fast.front_matter_text,
                        has_local_journal_cite=main_fast.has_local_journal_cite,
                        from_crossref=main_fast.from_crossref,
                        from_verified_online=main_fast.from_verified_online,
                    )
                except Exception:
                    paired_main = None

    has_academic_content = _has_academic_or_thesis_markers(raw)
    has_hard_academic_anchor = bool(
        doi
        or foreign_id_ignored
        or local_data.get("arxiv_id")
        or local_data["isbn"]
        or has_local_journal_cite
        or is_supplemental
        or raw.is_cover_page
        or crossref_data
        or has_academic_content
    )

    # Spezial-Erkennung: Deutsche Bahn Online-Ticket & Sitzplatzreservierung (100% lokal, deterministisch, 0 ms)
    if not has_hard_academic_anchor:
        db_ticket = extract_db_ticket_metadata(raw, language=settings.language)
        if db_ticket is not None:
            db_source = (
                "DB-Sitzplatzreservierung (Offline)"
                if db_ticket["is_reservation_only"]
                else "DB-Ticket (Offline)"
            )
            db_meta = PaperMetadata(
                doc_type=DocumentType.DOCUMENT,
                year="",
                language="de",
                page_count=raw.page_count,
                title=db_ticket["title"],
                full_title=db_ticket["title"],
                source=db_source,
            )
            db_meta.rebuild_warnings(settings=settings)
            return FastExtractionResult(
                metadata=db_meta,
                needs_ai_metadata=False,
                needs_ai_title=False,
                front_matter_text="",
                has_local_journal_cite=False,
                has_academic_markers=False,
                non_academic_hint=True,
                from_crossref=False,
                from_verified_online=False,
            )

    non_academic_hint = (not has_hard_academic_anchor) and _detect_non_academic_document_hint(raw)

    is_book = (
        False
        if is_supplemental
        else _detect_is_book(
            raw,
            local_data["isbn"],
            has_local_journal_cite,
            crossref_data,
            non_academic_hint=non_academic_hint,
        )
    )

    # Ungekoppelte SI-PDF ohne DOI: offensichtliche Word-Login-Namen (kleingeschriebenes Einzelwort wie "peng")
    # sowie Verlags-Header ("Electronic Supplementary Material (ESI) for ... © RSC") und S1.-Abschnitte filtern
    if is_supplemental and not crossref_data:
        raw_pdf_author = (raw.pdf_info.get("author") or raw.xmp.get("creator") or "").strip()
        if (
            local_data["first_author"]
            and raw_pdf_author
            and raw_pdf_author.islower()
            and " " not in raw_pdf_author
            and local_data["first_author"].lower() == raw_pdf_author
        ):
            local_data["first_author"] = ""
        if not local_data["journal_full"] and raw.page_texts:
            m_esi_j = re.search(
                r"electronic\s+supplementary\s+(?:material|information)\s*(?:\(esi\))?\s+for\s+([^\n©]{3,70})",
                raw.page_texts[0],
                re.I,
            )
            if m_esi_j:
                j_cand = re.split(r"\bthis\s+journal\s+is\b", m_esi_j.group(1), flags=re.I)[0].strip(" .,-:")
                if j_cand:
                    local_data["journal_full"] = j_cand
                    local_data["journal"] = abbreviate_journal(j_cand, custom_overrides=custom_journals)
        if local_data["full_title"]:
            raw_si_title = local_data["full_title"]
            if re.search(
                r"(?:this\s+journal\s+is\s*©|©\s*the\s+royal\s+society|electronic\s+supplementary\s+(?:material|information)\s*(?:\(esi\))?\s+for\b)",
                raw_si_title,
                re.I,
            ):
                local_data["full_title"] = ""
            else:
                cleaned_si_title = re.sub(
                    r"^(?:electronic\s+)?(?:supplement(?:ary|al)|supporting)\s+"
                    r"(?:information|material(?:s)?|data)\s*(?:for\s*)?[:\-–]?\s*",
                    "",
                    raw_si_title,
                    flags=re.I,
                ).strip()
                if (
                    not cleaned_si_title
                    or _SI_S_SECTION_RE.match(cleaned_si_title)
                    or _NON_TITLE_PATTERNS.match(cleaned_si_title)
                    or re.match(r"^for\s+[A-Z]", cleaned_si_title, re.I)
                ):
                    local_data["full_title"] = ""
                else:
                    local_data["full_title"] = cleaned_si_title

    # Stufe 1a-arXiv: Bei arXiv-Preprints (Option B: immer als arXiv kennzeichnen) direkt arXiv-API abfragen
    arxiv_data: dict[str, Any] | None = None
    if (
        not is_book
        and not crossref_data
        and arxiv_id
        and settings.online_doi_lookup
    ):
        arxiv_data = fetch_arxiv_metadata(
            arxiv_id,
            timeout=settings.crossref_timeout,
            config_store=config_store,
        )
    if arxiv_id and not arxiv_is_own and not is_book and not crossref_data:
        # ID stammt aus Link oder Fließtext und kann eine zitierte Arbeit meinen
        verdict = _compare_online_record(arxiv_data, raw) if arxiv_data else "partial"
        if verdict == "mismatch" and has_local_identity and not is_supplemental:
            arxiv_data = None
            foreign_id_ignored = True
            local_data = extract_local_metadata(raw, custom_journals=custom_journals, doi=doi, ignore_arxiv=True)
        elif verdict != "match":
            online_match_unsure = bool(arxiv_data) or local_data["journal_full"] == "arXiv"

    # Stufe 1b: Bei Büchern ohne vollständigen Crossref-Treffer per ISBN nachschlagen (DNB / Open Library)
    crossref_incomplete_book = bool(
        crossref_data
        and is_book
        and (
            not crossref_data.get("year")
            or not crossref_data.get("first_author")
            or not crossref_data.get("full_title")
        )
    )
    isbn_data: dict[str, Any] | None = None
    if (
        is_book
        and (not crossref_data or crossref_incomplete_book)
        and settings.online_doi_lookup
        and local_data.get("isbns")
    ):
        isbn_data = fetch_isbn_metadata(
            local_data["isbns"],
            timeout=settings.crossref_timeout,
            config_store=config_store,
        )

    pdf_abstract, pdf_keywords = ("", []) if is_book else extract_abstract_and_keywords(raw)

    if crossref_data:
        year = crossref_data.get("year") or (isbn_data.get("year") if isbn_data else "") or local_data["year"]
        first_author = (
            crossref_data.get("first_author")
            or (isbn_data.get("first_author") if isbn_data else "")
            or local_data["first_author"]
        )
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
        edition = crossref_data.get("edition") or (isbn_data.get("edition") if isbn_data else "") or local_data["edition"]
        full_title = (
            crossref_data.get("full_title")
            or (isbn_data.get("full_title") if isbn_data else "")
            or local_data["full_title"]
        )
        abstract = pdf_abstract or crossref_data.get("abstract", "")
        source = "Crossref (DOI)"
    elif arxiv_data:
        year = arxiv_data.get("year") or local_data["year"]
        first_author = arxiv_data.get("first_author") or local_data["first_author"]
        journal_full = "arXiv"
        journal = abbreviate_journal("arXiv", custom_overrides=custom_journals) or "arXiv"
        volume = ""
        pages = arxiv_data.get("pages") or local_data["pages"]
        edition = ""
        full_title = arxiv_data.get("full_title") or local_data["full_title"]
        abstract = arxiv_data.get("abstract") or pdf_abstract
        source = str(arxiv_data.get("source") or "arXiv (API)")
    elif isbn_data:
        year = isbn_data.get("year") or local_data["year"]
        first_author = isbn_data.get("first_author") or local_data["first_author"]
        journal_full = ""
        journal = ""
        volume = ""
        pages = ""
        edition = isbn_data.get("edition") or local_data["edition"]
        full_title = isbn_data.get("full_title") or local_data["full_title"]
        abstract = ""
        source = str(isbn_data.get("source") or "Open Library (ISBN)")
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
        if foreign_id_ignored:
            source = "Heuristik (DOI/arXiv-ID gehört zu anderer Arbeit)"
        elif raw.xmp:
            source = "PDF-Metadaten (Offline)"
        elif doi and settings.online_doi_lookup:
            source = "Heuristik (Crossref nicht erreichbar)"
        else:
            source = "Heuristik (Offline)"

    from_verified_online = bool(crossref_data or arxiv_data or isbn_data)
    no_text_layer = bool(
        raw.page_count > 0
        and raw.total_front_chars < 25
        and not from_verified_online
        and not (full_title and first_author)
    )

    # Schneller regelbasierter Titel für sofortige Vorschau (0 ms, 0 MB RAM)
    rule_title, was_shortened, summarized_by = summarize_title_detailed(
        full_title,
        max_length=settings.max_title_length,
        abstract=abstract,
        keywords=pdf_keywords,
        local_llm_enabled=False,
    )

    doc_language = detect_document_language(
        full_title,
        raw_edition=edition,
        front_text="\n".join(raw.page_texts[:6]),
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
        language=doc_language,
        page_count=raw.page_count,
        no_text_layer=no_text_layer,
        online_match_unsure=online_match_unsure,
        online_failed=_current_analysis.online_failed and not from_verified_online,
        is_supplemental=is_supplemental,
        paired_main_path=str(paired_main) if paired_main else "",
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

    model_key = normalize_model_key(settings.local_llm_model)
    model_ready = (
        is_model_ready(settings.local_llm_model_path)
        if (settings.local_llm_model_path.strip() or model_key == DEFAULT_MODEL_KEY)
        else is_model_ready(settings.local_llm_model_path, model_key)
    )
    ai_available = settings.local_llm_enabled and is_runtime_ready() and model_ready
    is_arxiv_paper = (not is_book) and (journal.strip().lower() == "arxiv" or journal_full.strip().lower() == "arxiv")
    unpaired_headless_si = bool(
        is_supplemental
        and not paired_main
        and not from_verified_online
        and not first_author
        and not full_title
    )
    has_academic_markers = bool(has_hard_academic_anchor or from_verified_online)
    needs_ai_extract = (
        ai_available
        and not no_text_layer
        and not unpaired_headless_si
        and (
            (
                settings.local_llm_extract_metadata
                and (
                    (not year or not first_author or not full_title)
                    or (not is_book and (not journal or (not volume and not is_arxiv_paper) or not pages))
                    or (is_book and not from_verified_online)
                )
            )
            or (
                settings.local_llm_general_documents
                and not has_academic_markers
                and (
                    non_academic_hint
                    or (not journal and not volume and not pages)
                )
            )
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
        has_academic_markers=has_academic_markers,
        non_academic_hint=non_academic_hint,
        from_crossref=bool(crossref_data),
        from_verified_online=from_verified_online,
    )


def enrich_with_ai_stage(
    fast_result: FastExtractionResult,
    settings: AppSettings,
    custom_journals: dict[str, str] | None = None,
    *,
    allow_ai: bool = True,
) -> PaperMetadata:
    """Stufe 2 (AI Lane): Ergänzt fehlende Metadaten (und korrigiert unsichere Buch-Heuristiken) per lokaler KI."""
    take_token_limit_state()  # Reste früherer Aufrufe in diesem Thread verwerfen
    take_ai_failure()
    with LocalTitleLLM.job():
        meta = _enrich_with_ai(fast_result, settings, custom_journals, allow_ai=allow_ai)
    meta.ai_token_limit = take_token_limit_state()
    meta.ai_failed = take_ai_failure()
    meta.rebuild_warnings(settings=settings)
    return meta


def _enrich_with_ai(
    fast_result: FastExtractionResult,
    settings: AppSettings,
    custom_journals: dict[str, str] | None,
    *,
    allow_ai: bool,
) -> PaperMetadata:
    meta = deepcopy(fast_result.metadata)
    if not allow_ai or not settings.local_llm_enabled:
        meta.rebuild_warnings(settings=settings)
        return meta

    is_book = meta.doc_type == DocumentType.BOOK
    allow_book_override = is_book and not fast_result.from_verified_online
    model_short = infer_model_short_name(settings.local_llm_model_path, settings.local_llm_model)
    effective_model_path = (
        settings.local_llm_model_path
        if (settings.local_llm_model_path and settings.local_llm_model_path.strip())
        else (
            str(get_default_model_path(settings.local_llm_model))
            if normalize_model_key(settings.local_llm_model) != DEFAULT_MODEL_KEY
            else ""
        )
    )

    allow_general_doc = bool(
        settings.local_llm_general_documents
        and not fast_result.from_verified_online
        and not fast_result.has_local_journal_cite
        and not fast_result.has_academic_markers
        and not meta.doi
        and not meta.isbn
        and not meta.is_supplemental
    )

    if fast_result.needs_ai_metadata and fast_result.front_matter_text:
        hint_type = (
            "document"
            if (allow_general_doc and fast_result.non_academic_hint)
            else ("book" if is_book else "paper")
        )
        ai_meta = LocalTitleLLM.extract_metadata_from_text(
            fast_result.front_matter_text,
            page_count=meta.page_count,
            hint_doc_type=hint_type,
            allow_general_document=allow_general_doc,
            custom_model_path=effective_model_path,
        )
        if ai_meta:
            if ai_meta.get("doc_type") == "document" and allow_general_doc:
                doc_date = normalize_document_date(ai_meta.get("date", ""))
                raw_doc_title = ai_meta.get("title", "")
                if not doc_date and ai_meta.get("year") and not _TIMELESS_DOC_TITLE_RE.search(raw_doc_title):
                    doc_date = normalize_document_date(ai_meta["year"])
                cand_doc_title = _clean_general_document_title(
                    raw_doc_title,
                    date_prefix=doc_date,
                    max_length=settings.max_title_length,
                )
                if cand_doc_title:
                    meta.doc_type = DocumentType.DOCUMENT
                    meta.year = doc_date
                    meta.first_author = ""
                    meta.journal = ""
                    meta.journal_full = ""
                    meta.volume = ""
                    meta.pages = ""
                    meta.edition = ""
                    meta.abstract = ""
                    meta.keywords = []
                    meta.full_title = cand_doc_title
                    meta.title = cand_doc_title
                    meta.language = detect_document_language(
                        cand_doc_title,
                        front_text=fast_result.front_matter_text,
                    )
                    meta.title_was_shortened = False
                    meta.title_summarized_by = ""
                    meta.source = f"{model_short} (Lokal)"
                    meta.rebuild_warnings(settings=settings)
                    return meta

            filled_by_ai = False
            if (
                ai_meta.get("doc_type") == "book"
                and not fast_result.from_verified_online
                and not fast_result.has_local_journal_cite
            ):
                is_book = True
                meta.doc_type = DocumentType.BOOK
                allow_book_override = True
            if ai_meta.get("year") and (not meta.year or allow_book_override):
                meta.year = ai_meta["year"]
                filled_by_ai = True
            if ai_meta.get("author") and (not meta.first_author or allow_book_override):
                raw_a = ai_meta["author"]
                cand_author = (
                    _format_book_authors(re.split(r"\s*[-,&/]\s*|\s+and\s+", raw_a))
                    if is_book
                    else normalize_surname(raw_a)
                )
                if cand_author and _is_plausible_author(cand_author):
                    meta.first_author = cand_author
                    filled_by_ai = True
            if ai_meta.get("title") and (not meta.full_title or allow_book_override):
                cand_title = clean_raw_title(ai_meta["title"])
                if cand_title and _is_plausible_title(cand_title):
                    meta.full_title = cand_title
                    meta.title = cand_title
                    meta.language = detect_document_language(
                        cand_title,
                        raw_edition=meta.edition,
                        front_text=fast_result.front_matter_text,
                    )
                    meta.title_was_shortened = False
                    meta.title_summarized_by = ""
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
                    f"{meta.source} + {model_short}" if fast_result.from_verified_online else f"{model_short} (Lokal)"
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
            local_llm_model=settings.local_llm_model,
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
