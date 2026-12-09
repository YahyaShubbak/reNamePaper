"""Dateinamen-Formatierung und Windows-konforme Bereinigung."""

from __future__ import annotations

from pathlib import Path
import re

from .models import AppSettings, PaperMetadata
from .title_shortener import _word_boundary_trim

# Auf Windows verbotene Zeichen in Dateinamen
_INVALID_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES: set[str] = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

MAX_WINDOWS_PATH = 245
MAX_FILENAME_LEN = 200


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

    return f"{stem}.pdf"


def build_filename(
    metadata: PaperMetadata,
    settings: AppSettings,
    parent_dir: Path | None = None,
) -> str:
    """Baut den Zieldateinamen im Format:
    Jahr-Erstautorname-Abkürzung Journal-Volume-Pages-Titel.pdf
    """
    if metadata.custom_filename.strip():
        return sanitize_filename(metadata.custom_filename)

    use_us = settings.use_underscores

    year = sanitize_segment(metadata.year, use_underscores=False)
    author = sanitize_segment(metadata.first_author, use_underscores=use_us)
    journal = sanitize_segment(metadata.journal, use_underscores=use_us)
    volume = sanitize_segment(metadata.volume, use_underscores=False)
    pages = sanitize_segment(metadata.pages, use_underscores=False, is_pages=True)
    title = sanitize_segment(metadata.title, use_underscores=use_us)

    prefix_parts = [p for p in (year, author, journal, volume, pages) if p]

    if not prefix_parts and not title:
        return ""

    # Maximale Länge unter Berücksichtigung des Windows-Pfadlimits berechnen
    max_name_len = MAX_FILENAME_LEN
    if parent_dir is not None:
        dir_len = len(str(parent_dir)) + 1  # +1 für Backslash
        available = MAX_WINDOWS_PATH - dir_len
        max_name_len = max(40, min(MAX_FILENAME_LEN, available))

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
