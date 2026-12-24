"""Hintergrund-Worker für zweistufige asynchrone PDF-Analyse (Fast Lane + AI Lane)."""

from __future__ import annotations

from pathlib import Path
import threading

from PySide6.QtCore import QObject, QRunnable, Signal

from ..applog import describe_error, log
from ..cancellation import cancellable
from ..config import ConfigStore
from ..errors import LocalizedText, user_message
from ..extractor import (
    FastExtractionResult,
    enrich_with_ai_stage,
    extract_fast_stage,
)
from ..formatter import build_filename
from ..i18n import norm_lang, tr
from ..models import AppSettings, PaperMetadata


class FastStageSignals(QObject):
    finished = Signal(int, str, object, str)  # generation, item_id, FastExtractionResult, target_filename
    failed = Signal(int, str, object)         # generation, item_id, LocalizedText


class AiStageSignals(QObject):
    finished = Signal(int, str, object, str)  # generation, item_id, PaperMetadata, target_filename
    failed = Signal(int, str, object)         # generation, item_id, LocalizedText


def _failure_message(exc: Exception, settings: AppSettings) -> str:
    log.error("Analyse fehlgeschlagen: %s", describe_error(exc))
    texts = {lang: tr(lang, "analysis_failed", reason=user_message(exc, lang)) for lang in ("de", "en")}
    return LocalizedText(norm_lang(settings.language), **texts)


class FastAnalyzeWorker(QRunnable):
    """Stufe 1 (Fast Lane): PyMuPDF-Extraktion, Crossref-DOI-Abfrage und sofortiger Regel-Titel."""

    def __init__(
        self,
        generation: int,
        item_id: str,
        pdf_path: Path,
        settings: AppSettings,
        custom_journals: dict[str, str],
        config_store: ConfigStore,
        *,
        refresh: bool = False,
        cancel_signal: threading.Event | None = None,
    ) -> None:
        super().__init__()
        self.generation = generation
        self.item_id = item_id
        self.pdf_path = Path(pdf_path)
        self.settings = settings
        self.custom_journals = dict(custom_journals)
        self.config_store = config_store
        self.refresh = refresh
        self.cancel_signal = cancel_signal or threading.Event()
        self.signals = FastStageSignals()

    def run(self) -> None:
        try:
            with cancellable(self.cancel_signal):
                fast_res: FastExtractionResult = extract_fast_stage(
                    self.pdf_path,
                    settings=self.settings,
                    custom_journals=self.custom_journals,
                    config_store=self.config_store,
                    refresh=self.refresh,
                )
            target_name = build_filename(fast_res.metadata, self.settings, parent_dir=self.pdf_path.parent)
            self.signals.finished.emit(self.generation, self.item_id, fast_res, target_name)
        except Exception as exc:
            self.signals.failed.emit(self.generation, self.item_id, _failure_message(exc, self.settings))


class AiEnrichWorker(QRunnable):
    """Stufe 2 (AI Lane): Lokale KI-Zusammenfassung & Metadaten-Fallback."""

    def __init__(
        self,
        generation: int,
        item_id: str,
        pdf_path: Path,
        fast_result: FastExtractionResult,
        settings: AppSettings,
        custom_journals: dict[str, str],
        *,
        allow_ai: bool = True,
    ) -> None:
        super().__init__()
        self.generation = generation
        self.item_id = item_id
        self.pdf_path = Path(pdf_path)
        self.fast_result = fast_result
        self.settings = settings
        self.custom_journals = dict(custom_journals)
        self.allow_ai = allow_ai
        self.signals = AiStageSignals()

    def run(self) -> None:
        try:
            meta: PaperMetadata = enrich_with_ai_stage(
                self.fast_result,
                settings=self.settings,
                custom_journals=self.custom_journals,
                allow_ai=self.allow_ai,
            )
            target_name = build_filename(meta, self.settings, parent_dir=self.pdf_path.parent)
            self.signals.finished.emit(self.generation, self.item_id, meta, target_name)
        except Exception as exc:
            self.signals.failed.emit(self.generation, self.item_id, _failure_message(exc, self.settings))
