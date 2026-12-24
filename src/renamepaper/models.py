"""Datenmodelle für RenamePaper (Paper & Bücher)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import re
import uuid


class DocumentType(str, Enum):
    PAPER = "paper"
    BOOK = "book"
    DOCUMENT = "document"


FIELD_LABELS: dict[str, str] = {
    "year": "Jahr",
    "first_author": "Erstautor",
    "journal": "Journal",
    "volume": "Volume",
    "pages": "Seiten / Artikel-ID",
    "title": "Titel",
    "edition": "Auflage",
}

PAPER_CORE_FIELDS: tuple[str, ...] = (
    "year",
    "first_author",
    "journal",
    "volume",
    "pages",
    "title",
)

BOOK_CORE_FIELDS: tuple[str, ...] = (
    "year",
    "first_author",
    "title",
)

DOCUMENT_CORE_FIELDS: tuple[str, ...] = (
    "title",
)

_LEGACY_FIELD_ORDERS: dict[str, tuple[str, ...]] = {
    "year_first": ("year", "first_author", "journal", "volume", "pages", "title"),
    "author_first": ("first_author", "year", "journal", "volume", "pages", "title"),
    "title_before_journal": ("year", "first_author", "title", "journal", "volume", "pages"),
}


def resolve_field_order(raw_order: str | None) -> tuple[str, ...]:
    """Löst Legacy-Presets oder benutzerdefinierte Feldreihenfolgen in ein vollständiges 6-Feld-Tupel auf."""
    key = (raw_order or "").strip().lower()
    if key in _LEGACY_FIELD_ORDERS:
        return _LEGACY_FIELD_ORDERS[key]
    if key:
        seen: list[str] = []
        for token in key.split(","):
            field_name = token.strip()
            if field_name == "author":
                field_name = "first_author"
            if field_name in PAPER_CORE_FIELDS and field_name not in seen:
                seen.append(field_name)
        for default_field in PAPER_CORE_FIELDS:
            if default_field not in seen:
                seen.append(default_field)
        if seen:
            return tuple(seen)
    return PAPER_CORE_FIELDS


def serialize_field_order(order: Sequence[str]) -> str:
    """Serialisiert eine Feldreihenfolge als String (erhält bekannte Legacy-Preset-Namen bei exakter Übereinstimmung)."""
    resolved = resolve_field_order(",".join(order))
    for legacy_name, legacy_tuple in _LEGACY_FIELD_ORDERS.items():
        if resolved == legacy_tuple:
            return legacy_name
    return ",".join(resolved)

_ORDINAL_WORDS: dict[str, str] = {
    "first": "1",
    "erste": "1",
    "second": "2",
    "zweite": "2",
    "third": "3",
    "dritte": "3",
    "fourth": "4",
    "vierte": "4",
    "fifth": "5",
    "fuenfte": "5",
    "fünfte": "5",
    "sixth": "6",
    "sechste": "6",
    "seventh": "7",
    "siebte": "7",
    "eighth": "8",
    "achte": "8",
    "ninth": "9",
    "neunte": "9",
    "tenth": "10",
    "zehnte": "10",
    "eleventh": "11",
    "twelfth": "12",
}


def normalize_edition(raw: str, *, include_first: bool = False) -> str:
    """Normalisiert Auflagen-Angaben in das einheitliche Format 'Auf.2', 'Auf.3' usw."""
    if not raw or not raw.strip():
        return ""
    s = raw.strip()
    # Bereits im Format Auf.X oder Aufl. X
    m_auf = re.search(r"\bAufl?\.?\s*(\d{1,2})\b", s, re.I)
    if m_auf:
        num = m_auf.group(1)
        if num == "1" and not include_first:
            return ""
        return f"Auf.{num}"

    # Ziffern wie "2.", "2nd edition", "3rd ed.", "2. Auflage", "4"
    m_num = re.search(r"\b(\d{1,2})(?:st|nd|rd|th|\.)?\b", s, re.I)
    if m_num:
        num = m_num.group(1)
        if int(num) <= 0 or int(num) > 30:
            return ""
        if num == "1" and not include_first:
            return ""
        return f"Auf.{num}"

    # Ausgeschriebene Ordinalzahlen ("Second Edition", "Third Edition", "Zweite Auflage")
    low = s.lower()
    for word, num in _ORDINAL_WORDS.items():
        if re.search(rf"\b{re.escape(word)}\b", low):
            if num == "1" and not include_first:
                return ""
            return f"Auf.{num}"

    return ""


def normalize_document_date(raw: str | None) -> str:
    """Normalisiert optionale Datumsangaben für sonstige Dokumente auf 'YYYY_MM' oder 'YYYY'."""
    if not raw or not str(raw).strip():
        return ""
    s = str(raw).strip()
    # YYYY_MM, YYYY-MM, YYYY/MM, YYYY.MM (optional mit Tag YYYY-MM-DD -> YYYY_MM)
    m_ym = re.search(r"\b((?:18|19|20)\d{2})[-_/.\s](0?[1-9]|1[0-2])(?:[-_/.\s](?:0?[1-9]|[12]\d|3[01]))?\b", s)
    if m_ym:
        return f"{m_ym.group(1)}_{int(m_ym.group(2)):02d}"
    # DD.MM.YYYY oder DD/MM/YYYY
    m_dmy = re.search(r"\b(?:0?[1-9]|[12]\d|3[01])[./-](0?[1-9]|1[0-2])[./-]((?:18|19|20)\d{2})\b", s)
    if m_dmy:
        return f"{m_dmy.group(2)}_{int(m_dmy.group(1)):02d}"
    # MM.YYYY oder MM/YYYY
    m_my = re.search(r"\b(0?[1-9]|1[0-2])[./-]((?:18|19|20)\d{2})\b", s)
    if m_my:
        return f"{m_my.group(2)}_{int(m_my.group(1)):02d}"
    # Reines 4-stelliges Jahr
    m_y = re.search(r"\b((?:18|19|20)\d{2})\b", s)
    if m_y:
        return m_y.group(1)
    return ""


class RenameStatus(str, Enum):
    ANALYZING = "analyzing"
    READY = "ready"
    WARNING = "warning"
    LOCKED_PENDING = "locked_pending"
    RENAMED = "renamed"
    UNCHANGED = "unchanged"
    ERROR = "error"


@dataclass
class PaperMetadata:
    doc_type: DocumentType = DocumentType.PAPER
    year: str = ""
    first_author: str = ""
    journal: str = ""
    journal_full: str = ""
    volume: str = ""
    pages: str = ""
    edition: str = ""
    isbn: str = ""
    language: str = ""  # "de" | "en" | "" (automatisch erkannt)
    page_count: int = 0
    no_text_layer: bool = False
    ai_token_limit: str = ""  # "" | "shortened" | "failed" (Token-Limit der lokalen KI erreicht)
    ai_failed: bool = False  # Lokale KI war eingeschaltet, hat aber nicht geantwortet
    online_match_unsure: bool = False  # DOI/arXiv-ID gehört evtl. zu einer zitierten Arbeit
    online_failed: bool = False  # DOI, arXiv-ID oder ISBN gefunden, aber der Dienst war nicht erreichbar
    is_supplemental: bool = False
    paired_main_path: str = ""
    title: str = ""
    full_title: str = ""
    abstract: str = ""
    keywords: list[str] = field(default_factory=list)
    doi: str = ""
    source: str = ""
    title_was_shortened: bool = False
    title_summarized_by: str = ""
    warnings: list[str] = field(default_factory=list)
    missing_fields: list[str] = field(default_factory=list)
    warnings_ignored: bool = False
    custom_filename: str = ""

    def compute_missing_fields(self, settings: AppSettings | None = None) -> list[str]:
        if self.doc_type == DocumentType.DOCUMENT:
            fields = DOCUMENT_CORE_FIELDS
        elif self.doc_type == DocumentType.BOOK:
            fields = BOOK_CORE_FIELDS
        else:
            fields = PAPER_CORE_FIELDS
        is_arxiv = (
            self.doc_type == DocumentType.PAPER
            and (
                (self.journal or "").strip().lower() == "arxiv"
                or (self.journal_full or "").strip().lower() == "arxiv"
            )
        )
        missing: list[str] = []
        for key in fields:
            if settings is not None and not settings.is_field_enabled(key, self.doc_type):
                continue
            if key == "volume" and is_arxiv:
                continue
            val = getattr(self, key, "")
            if not str(val).strip():
                missing.append(key)
        self.missing_fields = missing
        return missing

    def rebuild_warnings(self, settings: AppSettings | None = None) -> list[str]:
        missing = self.compute_missing_fields(settings=settings)
        msgs: list[str] = []
        if self.no_text_layer and missing:
            msgs.append("Gescannte PDF ohne Textlayer (OCR erforderlich)")
        if missing:
            labels = [
                ("Autor" if (m == "first_author" and self.doc_type == DocumentType.BOOK) else FIELD_LABELS[m])
                for m in missing
            ]
            msgs.append(f"Nicht erkannt: {', '.join(labels)}")
        if self.ai_token_limit:
            msgs.append("Token-Limit der lokalen KI erreicht")
        if self.ai_failed:
            msgs.append("Lokale KI ausgefallen")
        if self.online_match_unsure:
            msgs.append("DOI/arXiv-ID gehört evtl. zu einer anderen Arbeit")
        if self.online_failed:
            msgs.append("Online-Abfrage fehlgeschlagen")
        self.warnings = msgs
        return msgs

    @property
    def has_unresolved_warnings(self) -> bool:
        return bool(self.warnings) and not self.warnings_ignored


@dataclass
class PaperItem:
    original_path: Path
    current_path: Path = field(init=False)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    target_filename: str = ""
    metadata: PaperMetadata = field(default_factory=PaperMetadata)
    status: RenameStatus = RenameStatus.ANALYZING
    status_message: str = "Analysiere PDF..."
    blocking_processes: list[str] = field(default_factory=list)
    selected: bool = True
    has_result: bool = False  # mindestens einmal vollständig analysiert
    last_error: str = ""  # Meldung, falls die letzte Analyse gescheitert ist
    selected_before_error: bool = True

    def __post_init__(self) -> None:
        self.original_path = Path(self.original_path)
        self.current_path = self.original_path

    @property
    def target_path(self) -> Path:
        if not self.target_filename:
            return self.current_path
        return self.current_path.parent / self.target_filename


@dataclass
class AppSettings:
    language: str = "de"
    theme: str = "light"  # "light" | "dark" | "system"
    online_doi_lookup: bool = True
    max_title_length: int = 70
    always_summarize_from_abstract: bool = False
    use_underscores: bool = False
    field_separator: str = "-"
    field_order: str = "year_first"  # Legacy-Preset oder kommaseparierte Reihenfolge, z. B. "year,first_author,..."
    pages_format: str = "full"  # "full" (16525-16528) | "first" (16525)
    journal_strip_dots: bool = False
    edition_format: str = "Auf."  # Deutsch: "Auf." | "Aufl." | "Ed." | "omit"
    edition_format_en: str = "Ed."  # Englisch: "Ed." | "Auf." | "Aufl." | "omit"
    si_suffix: str = "_SI"  # Anpassbares Suffix für Supplemental Info (z. B. "_SI", "-SI", "_Supp")
    include_year: bool = True
    include_author: bool = True
    include_journal: bool = True
    include_volume: bool = True
    include_pages: bool = True
    include_title: bool = True
    always_on_top: bool = False
    local_llm_enabled: bool = True
    local_llm_use_abstract: bool = True
    local_llm_extract_metadata: bool = True
    local_llm_general_documents: bool = True
    local_llm_model: str = "gemma-4-e2b"  # Schlüssel aus local_llm.MODEL_CATALOG
    local_llm_model_path: str = ""
    crossref_timeout: float = 8.0
    retry_interval_ms: int = 1500
    confirm_on_warnings: bool = True

    def is_field_enabled(self, field_key: str, doc_type: DocumentType = DocumentType.PAPER) -> bool:
        if doc_type == DocumentType.DOCUMENT:
            return field_key in ("year", "title")
        if field_key == "year":
            return self.include_year
        if field_key == "first_author":
            return self.include_author
        if field_key == "title":
            return self.include_title
        if doc_type == DocumentType.BOOK:
            if field_key == "edition":
                return self.edition_format != "omit" or self.edition_format_en != "omit"
            return False
        if field_key == "journal":
            return self.include_journal
        if field_key == "volume":
            return self.include_volume
        if field_key == "pages":
            return self.include_pages
        return True
