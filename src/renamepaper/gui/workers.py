"""Hintergrund-Worker für asynchrone PDF-Analyse ohne Blockieren der UI."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Signal

from ..config import ConfigStore
from ..extractor import extract_paper_metadata
from ..formatter import build_filename
from ..models import AppSettings, PaperMetadata


class AnalysisSignals(QObject):
    finished = Signal(str, object, str)  # item_id, PaperMetadata, target_filename
    failed = Signal(str, str)            # item_id, error_message


class AnalyzePdfWorker(QRunnable):
    """Analysiert eine PDF-Datei in einem Worker-Thread."""

    def __init__(
        self,
        item_id: str,
        pdf_path: Path,
        settings: AppSettings,
        custom_journals: dict[str, str],
        config_store: ConfigStore,
    ) -> None:
        super().__init__()
        self.item_id = item_id
        self.pdf_path = Path(pdf_path)
        self.settings = settings
        self.custom_journals = dict(custom_journals)
        self.config_store = config_store
        self.signals = AnalysisSignals()

    def run(self) -> None:
        try:
            meta: PaperMetadata = extract_paper_metadata(
                self.pdf_path,
                settings=self.settings,
                custom_journals=self.custom_journals,
                config_store=self.config_store,
            )
            target_name = build_filename(meta, self.settings, parent_dir=self.pdf_path.parent)
            self.signals.finished.emit(self.item_id, meta, target_name)
        except Exception as exc:
            self.signals.failed.emit(self.item_id, f"Analyse fehlgeschlagen: {exc}")
