"""Dateinamen-Formatierung und Windows-konforme Bereinigung."""

from __future__ import annotations

from pathlib import Path
import re
import sys

from .models import AppSettings, DocumentType, PaperMetadata, normalize_edition
from .title_shortener import _word_boundary_trim

# Auf Windows (und für plattformübergreifende Portabilität auch auf Linux) bereinigte Zeichen
_INVALID_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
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
    s = str(text).strip()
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

    stem = stem.replace("\u2013", "-").replace("\u2014", "-")
    stem = stem.replace("/", "-").replace("\\", "-").replace(":", " ")
    stem = _INVALID_CHARS_RE.sub("", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" .")

    if not stem:
        return ""
    if stem.upper() in _WINDOWS_RESERVED_NAMES:
        stem = f"{stem}_paper"

    if len(stem) > MAX_FILENAME_LEN - 4:
        stem = _word_boundary_trim(stem, MAX_FILENAME_LEN - 4).rstrip(" .")

    # Linux-Dateisysteme begrenzen Dateinamen auf 255 UTF-8-Bytes
    while len(stem.encode("utf-8")) > MAX_FILENAME_BYTES - 4 and len(stem) > 10:
        stem = _word_boundary_trim(stem, len(stem) - 4).rstrip(" .")

    return f"{stem}.pdf"


def build_filename(
    metadata: PaperMetadata,
    settings: AppSettings,
    parent_dir: Path | None = None,
) -> str:
    """Baut den Zieldateinamen:
    - Paper: Jahr-Erstautorname-Abkürzung Journal-Volume-Pages-Titel.pdf
    - Buch:  Jahr-Autor-Titel-Auflage.pdf
    """
    if metadata.custom_filename.strip():
        return sanitize_filename(metadata.custom_filename)

    use_us = settings.use_underscores

    # Maximale Länge unter Berücksichtigung des Windows-Pfadlimits berechnen
    max_name_len = MAX_FILENAME_LEN
    if parent_dir is not None and sys.platform == "win32":
        dir_len = len(str(parent_dir)) + 1  # +1 für Backslash
        available = MAX_WINDOWS_PATH - dir_len
        max_name_len = max(40, min(MAX_FILENAME_LEN, available))

    year = sanitize_segment(metadata.year, use_underscores=False)
    author = sanitize_segment(metadata.first_author, use_underscores=use_us)
    title = sanitize_segment(metadata.title, use_underscores=use_us)

    if metadata.doc_type == DocumentType.BOOK:
        raw_ed = metadata.edition.strip()
        norm_ed = normalize_edition(raw_ed, include_first=True) if raw_ed else ""
        edition = sanitize_segment(norm_ed or raw_ed, use_underscores=False)

        prefix_parts = [p for p in (year, author) if p]
        prefix_str = "-".join(prefix_parts)
        suffix_str = f"-{edition}" if edition else ""

        if not prefix_str and not title and not edition:
            return ""

        if title:
            overhead = (len(prefix_str) + 1 if prefix_str else 0) + len(suffix_str) + 4
            allowed_title_len = max(16, max_name_len - overhead)
            if len(title) > allowed_title_len:
                title = _word_boundary_trim(title, allowed_title_len)
                if use_us:
                    title = title.replace(" ", "_")

        parts = [p for p in (prefix_str, title, edition) if p]
        return sanitize_filename("-".join(parts))

    journal = sanitize_segment(metadata.journal, use_underscores=use_us)
    volume = sanitize_segment(metadata.volume, use_underscores=False)
    pages = sanitize_segment(metadata.pages, use_underscores=False, is_pages=True)

    prefix_parts = [p for p in (year, author, journal, volume, pages) if p]

    if not prefix_parts and not title:
        return ""

    prefix_str = "-".join(prefix_parts)
    if prefix_str and title:
        overhead = len(prefix_str) + 1 + 4  # "-" + ".pdf"
        allowed_title_len = max(16, max_name_len - overhead)
        if len(title) > allowed_title_len:
            title = _word_boundary_trim(title, allowed_title_len)
            if use_us:
                title = title.replace(" ", "_")
        stem = f"{prefix_str}-{title}"
    elif title:
        stem = title[: max_name_len - 4].rstrip(" .-_")
    else:
        stem = prefix_str

    return sanitize_filename(stem)
