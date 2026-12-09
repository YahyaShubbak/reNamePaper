"""Datenmodelle für RenamePaper."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
import uuid


FIELD_LABELS: dict[str, str] = {
    "year": "Jahr",
    "first_author": "Erstautor",
    "journal": "Journal",
    "volume": "Volume",
    "pages": "Seiten / Artikel-ID",
    "title": "Titel",
}

CORE_FIELDS: tuple[str, ...] = (
    "year",
    "first_author",
    "journal",
    "volume",
    "pages",
    "title",
)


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
    year: str = ""
    first_author: str = ""
    journal: str = ""
    journal_full: str = ""
    volume: str = ""
    pages: str = ""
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

    def compute_missing_fields(self) -> list[str]:
        missing: list[str] = []
        for key in CORE_FIELDS:
            val = getattr(self, key, "")
            if not str(val).strip():
                missing.append(key)
        self.missing_fields = missing
        return missing

    def rebuild_warnings(self) -> list[str]:
        missing = self.compute_missing_fields()
        msgs: list[str] = []
        if missing:
            labels = [FIELD_LABELS[m] for m in missing]
            msgs.append(f"Nicht erkannt: {', '.join(labels)}")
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
    online_doi_lookup: bool = True
    max_title_length: int = 70
    use_underscores: bool = False
    always_on_top: bool = False
    local_llm_enabled: bool = True
    local_llm_use_abstract: bool = True
    local_llm_model_path: str = ""
    crossref_timeout: float = 8.0
    retry_interval_ms: int = 1500
    confirm_on_warnings: bool = True
