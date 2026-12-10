"""Dateinamen-Formatierung und Windows-konforme Bereinigung."""

from __future__ import annotations

from pathlib import Path
import re
import sys

from .models import AppSettings, DocumentType, PaperMetadata, normalize_edition
from .title_shortener import _word_boundary_trim

# Auf Windows (und für plattformübergreifende Portabilität auch auf Linux) bereinigte Zeichen
_INVALID_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
# Unsichtbare Unicode-Bidi-Steuerzeichen (Schutz vor Filename-Spoofing / RLO U+202E)
# sowie Private-Use-Area Icon-Font-Glyphen (z. B. AIP "\ue929" -> Kästchen "▯")
_BIDI_AND_FORMAT_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff\ue000-\uf8ff\ufffd\U000f0000-\U0010ffff]")
_WINDOWS_RESERVED_NAMES: set[str] = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

MAX_WINDOWS_PATH = 245
MAX_FILENAME_LEN = 200
MAX_FILENAME_BYTES = 240  # Linux NAME_MAX ist 255 Bytes (UTF-8-Umlaute belegen 2 Bytes)


def sanitize_segment(text: str, *, use_underscores: bool = False, is_pages: bool = False) -> str:
    """Bereinigt einen einzelnen Dateinamen-Baustein für Windows."""
    if not text:
        return ""
    s = _BIDI_AND_FORMAT_RE.sub("", str(text)).strip()
    # Typografische Gedankenstriche vereinheitlichen
    s = s.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    if is_pages:
        s = re.sub(r"\s*-\s*", "-", s)
    # Schrägstriche in Texten zu Bindestrichen, Doppelpunkte zu Leerzeichen
    s = s.replace("/", "-").replace("\\", "-").replace(":", " ")
    # Übrige verbotene Zeichen entfernen
    s = _INVALID_CHARS_RE.sub("", s)
    # Mehrfach-Leerzeichen zusammenfassen
    s = re.sub(r"\s+", " ", s).strip()
    # Doppelte Bindestriche reduzieren
    s = re.sub(r"-{2,}", "-", s)
    # Führende/abschließende Bindestriche entfernen
    s = s.strip("- ")
    if use_underscores:
        s = s.replace(" ", "_")
    return s


def sanitize_filename(filename: str) -> str:
    """Bereinigt einen vollständigen Dateinamen und stellt die Endung .pdf sicher."""
    name = (filename or "").strip()
    if not name:
        return ""
    if name.lower().endswith(".pdf"):
        stem = name[:-4]
    else:
        stem = name

    stem = _BIDI_AND_FORMAT_RE.sub("", stem)
    stem = stem.replace("\u2013", "-").replace("\u2014", "-")
    stem = stem.replace("/", "-").replace("\\", "-").replace(":", " ")
    stem = _INVALID_CHARS_RE.sub("", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" .")

    if not stem:
        return ""
    base_device = stem.split(".", 1)[0].strip().upper()
    if stem.upper() in _WINDOWS_RESERVED_NAMES or base_device in _WINDOWS_RESERVED_NAMES:
        stem = f"{stem}_paper"

    if len(stem) > MAX_FILENAME_LEN - 4:
        stem = _word_boundary_trim(stem, MAX_FILENAME_LEN - 4).rstrip(" .")

    # Linux-Dateisysteme begrenzen Dateinamen auf 255 UTF-8-Bytes
    while len(stem.encode("utf-8")) > MAX_FILENAME_BYTES - 4 and len(stem) > 10:
        stem = _word_boundary_trim(stem, len(stem) - 4).rstrip(" .")

    return f"{stem}.pdf"


_PAGE_RANGE_RE = re.compile(r"^([A-Za-z]?\d+[A-Za-z]?)\s*-\s*[A-Za-z]?\d+[A-Za-z]?$")


def format_pages(raw_pages: str, pages_format: str = "full") -> str:
    """Formatiert Seitenzahlen als vollen Bereich ('16525-16528') oder nur Startseite ('16525')."""
    cleaned = sanitize_segment(raw_pages, use_underscores=False, is_pages=True)
    if not cleaned:
        return ""
    if pages_format == "first":
        m = _PAGE_RANGE_RE.match(cleaned)
        if m:
            return m.group(1)
    return cleaned


def format_journal(raw_journal: str, *, strip_dots: bool = False, use_underscores: bool = False) -> str:
    """Bereinigt die Journal-Abkürzung und entfernt auf Wunsch Punkte (z. B. 'J. Appl. Phys.' → 'J Appl Phys')."""
    if not raw_journal:
        return ""
    text = raw_journal
    if strip_dots:
        text = re.sub(r"\.(?=[A-Za-zÀ-ÿ]{2,})", " ", text)
        text = text.replace(".", "")
    return sanitize_segment(text, use_underscores=use_underscores)


_GERMAN_TITLE_WORDS: set[str] = {
    "der", "die", "das", "den", "dem", "des", "und", "für", "fuer", "über", "ueber",
    "von", "vom", "zur", "zum", "mit", "bei", "aus", "ein", "eine", "einer", "eines",
    "lehrbuch", "handbuch", "einführung", "einfuehrung", "grundlagen", "physik",
    "chemie", "experimentalphysik", "theoretische", "mechanik", "elektrodynamik",
    "quantenmechanik", "thermodynamik", "festkörperphysik", "werkstoffkunde",
    "strömungsmechanik", "teilchen", "auflage", "band", "arbeitsbuch", "übungsbuch",
    "kompendium", "optik", "wärmelehre", "magnetismus", "oberflächen", "grenzflächen",
    "anwendungen", "methoden", "verfahren", "technik", "ingenieure", "naturwissenschaftler",
}

_ENGLISH_TITLE_WORDS: set[str] = {
    "the", "of", "and", "for", "on", "to", "with", "from", "by", "an", "into",
    "introduction", "handbook", "textbook", "principles", "fundamentals", "basics",
    "physics", "chemistry", "mechanics", "electrodynamics", "quantum", "thermodynamics",
    "magnetism", "magnetic", "surface", "surfaces", "interfacial", "intermolecular",
    "forces", "deposition", "thin", "film", "films", "theory", "methods", "techniques",
    "applications", "processes", "equipment", "modern", "advanced", "applied", "edition",
    "materials", "science", "engineering", "properties", "structures", "optics", "fluid",
}


def detect_document_language(
    title: str = "",
    *,
    raw_edition: str = "",
    front_text: str = "",
) -> str:
    """Erkennt automatisch, ob ein Buch/Dokument deutsch ('de') oder englisch ('en') ist."""
    t = (title or "").strip()
    if t:
        low_t = t.lower()
        de_score = 0
        en_score = 0
        if any(ch in low_t for ch in ("ä", "ö", "ü", "ß")):
            de_score += 3
        words = re.findall(r"[a-zäöüß]+", low_t)
        for w in words:
            if w in _GERMAN_TITLE_WORDS:
                de_score += 2
            if w in _ENGLISH_TITLE_WORDS:
                en_score += 2
        if de_score != en_score:
            return "de" if de_score > en_score else "en"

    # Bei sprachneutralen Titeln (z. B. Einzelwort "Magnetism" oder "Optik") Front-Text prüfen
    if front_text:
        sample = front_text[:3000].lower()
        de_text = 0
        en_text = 0
        de_text += 3 * len(
            re.findall(r"\b(?:auflage|inhaltsverzeichnis|vorwort|kapitel|herausgegeben|alle\s+rechte\s+vorbehalten)\b", sample)
        )
        en_text += 3 * len(
            re.findall(r"\b(?:edition|contents|preface|chapter|edited\s+by|all\s+rights\s+reserved)\b", sample)
        )
        de_text += len(re.findall(r"\b(?:der|die|das|und|für|über|von|mit|zur|zum|eine|einer)\b", sample))
        en_text += len(re.findall(r"\b(?:the|and|of|for|with|this|from|that|are|which)\b", sample))
        if de_text != en_text:
            return "de" if de_text > en_text else "en"

    if raw_edition:
        low_e = raw_edition.lower()
        if "aufl" in low_e or re.search(r"\b(?:zweite|dritte|vierte|fünfte)\b", low_e):
            return "de"
        if "edition" in low_e or "ed." in low_e or re.search(r"\b\d+(?:st|nd|rd|th)\b", low_e):
            return "en"

    return "en"


def format_edition(raw_edition: str, edition_format: str = "Auf.") -> str:
    """Formatiert Buch-Auflagen gemäß Nutzerpräferenz ('Auf.2', 'Aufl.2', 'Ed.2' oder 'omit')."""
    if edition_format == "omit" or not raw_edition or not raw_edition.strip():
        return ""
    raw = raw_edition.strip()
    norm = normalize_edition(raw, include_first=True)
    if norm:
        m = re.match(r"^Auf\.(\d+)$", norm)
        if m:
            prefix = edition_format if edition_format in ("Auf.", "Aufl.", "Ed.") else "Auf."
            return f"{prefix}{m.group(1)}"
        return sanitize_segment(norm, use_underscores=False)
    return sanitize_segment(raw, use_underscores=False)


def format_si_suffix(raw_suffix: str | None) -> str:
    """Bereinigt das konfigurierbare Suffix für Supplemental Info (Standard: '_SI')."""
    if raw_suffix is None:
        return "_SI"
    raw = _BIDI_AND_FORMAT_RE.sub("", str(raw_suffix))
    leading_space = " " if raw.startswith(" ") else ""
    s = raw.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    s = re.sub(r"\.pdf$", "", s.strip(), flags=re.I)
    s = s.replace("/", "-").replace("\\", "-").replace(":", " ")
    s = _INVALID_CHARS_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).rstrip(" .")
    if not s or not re.search(r"[A-Za-z0-9]", s):
        return "_SI"
    return f"{leading_space}{s}" if (leading_space and not s.startswith((" ", "_", "-"))) else s


def _resolve_separator(raw_sep: str | None) -> str:
    if raw_sep in ("-", "_", " ", " - "):
        return raw_sep
    if raw_sep:
        cleaned = _INVALID_CHARS_RE.sub("", raw_sep)
        if cleaned:
            return cleaned
    return "-"


def format_pattern_summary(settings: AppSettings, lang: str = "de") -> str:
    """Erzeugt eine kompakte Beschreibung des aktuell konfigurierten Dateinamen-Formats."""
    is_en = (lang or "").lower().startswith("en")
    sep = _resolve_separator(settings.field_separator)
    labels = {
        "year": "Year" if is_en else "Jahr",
        "first_author": "Author" if is_en else "Autor",
        "journal": "Journal",
        "volume": "Vol",
        "pages": ("Page" if settings.pages_format == "first" else "Pages")
        if is_en
        else ("Seite" if settings.pages_format == "first" else "Seiten"),
        "title": "Title" if is_en else "Titel",
        "edition": "Edition" if is_en else "Auflage",
    }

    if settings.field_order == "author_first":
        paper_order = ("first_author", "year", "journal", "volume", "pages", "title")
        book_order = ("first_author", "year", "title", "edition")
    elif settings.field_order == "title_before_journal":
        paper_order = ("year", "first_author", "title", "journal", "volume", "pages")
        book_order = ("year", "first_author", "title", "edition")
    else:
        paper_order = ("year", "first_author", "journal", "volume", "pages", "title")
        book_order = ("year", "first_author", "title", "edition")

    paper_parts = [labels[k] for k in paper_order if settings.is_field_enabled(k, DocumentType.PAPER)]
    book_parts = [labels[k] for k in book_order if settings.is_field_enabled(k, DocumentType.BOOK)]

    p_str = sep.join(paper_parts) if paper_parts else labels["title"]
    b_str = sep.join(book_parts) if book_parts else labels["title"]
    b_prefix = "Book" if is_en else "Buch"
    return f"Paper: {p_str}  |  {b_prefix}: {b_str}"


def build_filename(
    metadata: PaperMetadata,
    settings: AppSettings,
    parent_dir: Path | None = None,
) -> str:
    """Baut den Zieldateinamen gemäß den Nutzer-Personalisierungen:
    - Standard Paper: Jahr-Erstautorname-Abkürzung Journal-Volume-Pages-Titel.pdf
    - Standard Buch:  Jahr-Autor-Titel-Auflage.pdf
    """
    if metadata.custom_filename.strip():
        return sanitize_filename(metadata.custom_filename)

    use_us = settings.use_underscores
    sep = _resolve_separator(settings.field_separator)

    # Maximale Länge unter Berücksichtigung des Windows-Pfadlimits berechnen
    max_name_len = MAX_FILENAME_LEN
    if parent_dir is not None and sys.platform == "win32":
        dir_len = len(str(parent_dir)) + 1  # +1 für Backslash
        available = MAX_WINDOWS_PATH - dir_len
        max_name_len = max(40, min(MAX_FILENAME_LEN, available))

    year = sanitize_segment(metadata.year, use_underscores=False) if settings.include_year else ""
    author = sanitize_segment(metadata.first_author, use_underscores=use_us) if settings.include_author else ""
    title = sanitize_segment(metadata.title, use_underscores=use_us) if settings.include_title else ""

    if metadata.doc_type == DocumentType.BOOK:
        book_lang = (
            metadata.language
            if metadata.language in ("de", "en")
            else detect_document_language(
                metadata.full_title or metadata.title,
                raw_edition=metadata.edition,
            )
        )
        ed_fmt = settings.edition_format if book_lang == "de" else settings.edition_format_en
        edition = format_edition(metadata.edition, ed_fmt)
        field_values = {
            "year": year,
            "first_author": author,
            "title": title,
            "edition": edition,
        }
        order = (
            ("first_author", "year", "title", "edition")
            if settings.field_order == "author_first"
            else ("year", "first_author", "title", "edition")
        )
    else:
        journal = (
            format_journal(
                metadata.journal,
                strip_dots=settings.journal_strip_dots,
                use_underscores=use_us,
            )
            if settings.include_journal
            else ""
        )
        volume = sanitize_segment(metadata.volume, use_underscores=False) if settings.include_volume else ""
        pages = format_pages(metadata.pages, settings.pages_format) if settings.include_pages else ""

        field_values = {
            "year": year,
            "first_author": author,
            "journal": journal,
            "volume": volume,
            "pages": pages,
            "title": title,
        }
        if settings.field_order == "author_first":
            order = ("first_author", "year", "journal", "volume", "pages", "title")
        elif settings.field_order == "title_before_journal":
            order = ("year", "first_author", "title", "journal", "volume", "pages")
        else:
            order = ("year", "first_author", "journal", "volume", "pages", "title")

    active_items = [(k, field_values[k]) for k in order if field_values.get(k)]
    if not active_items:
        return ""

    si_suffix = format_si_suffix(settings.si_suffix) if metadata.is_supplemental else ""
    si_extra_len = len(si_suffix)

    # Titel ggf. so kürzen, dass Gesamtdateiname inkl. SI-Suffix & Pfadlimit passt
    if any(k == "title" for k, _ in active_items):
        non_title_parts = [v for k, v in active_items if k != "title"]
        sep_count = len(active_items) - 1
        overhead = sum(len(v) for v in non_title_parts) + sep_count * len(sep) + si_extra_len + 4  # + ".pdf"
        allowed_title_len = max(16, max_name_len - overhead)
        trimmed_items: list[str] = []
        for k, v in active_items:
            if k == "title" and len(v) > allowed_title_len:
                v = _word_boundary_trim(v, allowed_title_len)
                if use_us:
                    v = v.replace(" ", "_")
            trimmed_items.append(v)
        stem = sep.join(trimmed_items)
    else:
        stem = sep.join(v for _, v in active_items)

    if si_suffix and not stem.lower().endswith(si_suffix.lower()):
        stem = f"{stem}{si_suffix}"

    return sanitize_filename(stem)
