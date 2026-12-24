"""Adaptiver zweistufiger Analyse-Scheduler (Fast Lane + AI Lane) mit CPU/RAM-Steuerung, Pause/Abbruch & Idle-Unload."""

from __future__ import annotations

from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import threading
import time

from PySide6.QtCore import QObject, QThreadPool, QTimer, Signal

from .. import pdf_reader
from ..config import ConfigStore
from ..extractor import FastExtractionResult
from ..formatter import build_filename
from ..local_llm import LocalTitleLLM, required_free_ram_mb
from ..models import AppSettings, PaperMetadata
from ..resources import (
    LOW_RAM_BEFORE_LLM_MB,
    ResourceMonitor,
    SchedulingBudget,
    SystemResources,
    compute_scheduling_budget,
)
from .workers import AiEnrichWorker, FastAnalyzeWorker


@dataclass
class _FastJob:
    item_id: str
    pdf_path: Path
    settings: AppSettings
    custom_journals: dict[str, str]
    refresh: bool = False  # Online-Angaben neu abfragen statt aus dem Zwischenspeicher lesen


@dataclass
class _AiJob:
    item_id: str
    pdf_path: Path
    fast_result: FastExtractionResult
    fast_target: str
    settings: AppSettings
    custom_journals: dict[str, str]


class AnalysisScheduler(QObject):
    """Koordiniert große PDF-Batches ressourcenschonend in zwei getrennten Lanes:
    - Fast Lane: PyMuPDF + Crossref-DOI + sofortiger Regel-Titel (1–4 Worker)
    - AI Lane:   lokales KI-Modell via llama-server (ein Auftrag nach dem anderen; wartet, solange der RAM knapp ist)
    """

    # item_id, metadata, target_filename
    item_fast_preview = Signal(str, object, str)
    # item_id, metadata, target_filename, low_ram_fallback
    item_finished = Signal(str, object, str, bool)
    # item_id, LocalizedText
    item_failed = Signal(str, object)
    # done, total, ai_pending, mode, resources, paused
    progress_changed = Signal(int, int, int, str, object, bool)
    # emittiert, wenn llama-server nach Leerlauf automatisch entladen wurde
    idle_unloaded = Signal()

    def __init__(
        self,
        config_store: ConfigStore,
        *,
        resource_monitor: ResourceMonitor | None = None,
        idle_unload_seconds: float = 60.0,
        low_ram_wait_seconds: float = 60.0,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.config_store = config_store
        self.resource_monitor = resource_monitor or ResourceMonitor()
        self.idle_unload_seconds = idle_unload_seconds
        self.low_ram_wait_seconds = low_ram_wait_seconds

        self._fast_pool = QThreadPool(self)
        self._fast_pool.setMaxThreadCount(4)
        self._ai_pool = QThreadPool(self)
        self._ai_pool.setMaxThreadCount(1)

        self._fast_queue: deque[_FastJob] = deque()
        self._ai_queue: deque[_AiJob] = deque()
        self._fast_active: set[str] = set()
        self._fast_job_meta: dict[str, tuple[Path, AppSettings, dict[str, str]]] = {}
        self._ai_active: dict[str, _AiJob] = {}
        self._live_workers: dict[str, object] = {}
        self._cancelled_ids: set[str] = set()

        self._generation: int = 0
        self._cancel_signal = threading.Event()  # gilt für alle Aufträge der aktuellen Generation
        self._paused: bool = False
        self._batch_total: int = 0
        self._batch_done: int = 0
        self._required_ram_mb: float = LOW_RAM_BEFORE_LLM_MB
        self._low_ram_since: float | None = None

        self._last_sample_ts: float = 0.0
        self._last_resources: SystemResources = self.resource_monitor.sample()
        self._last_budget: SchedulingBudget = compute_scheduling_budget(self._last_resources)
        self._ai_cooldown_until: float = 0.0

        # Periodischer Ressourcen- & Dispatch-Timer (nur aktiv, solange Arbeit ansteht)
        self._pump_timer = QTimer(self)
        self._pump_timer.setInterval(900)
        self._pump_timer.timeout.connect(self._on_pump_tick)

        # Idle-Timer zum automatischen Freigeben des KI-RAMs nach Leerlauf
        self._idle_timer = QTimer(self)
        self._idle_timer.setInterval(10_000)
        self._idle_timer.timeout.connect(self._check_idle_unload)
        self._idle_timer.start()

    @property
    def is_busy(self) -> bool:
        return bool(self._fast_queue or self._ai_queue or self._fast_active or self._ai_active)

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def ai_pending_count(self) -> int:
        return len(self._ai_queue) + len(self._ai_active)

    def enqueue(
        self,
        item_id: str,
        pdf_path: Path,
        settings: AppSettings,
        custom_journals: dict[str, str],
        *,
        pump_now: bool = True,
        refresh: bool = False,
    ) -> None:
        """Reiht eine PDF in die Fast-Lane-Queue ein."""
        if not self.is_busy:
            self._batch_total = 0
            self._batch_done = 0
            self._low_ram_since = None
            self._cancelled_ids.clear()

        self._cancelled_ids.discard(item_id)
        self._required_ram_mb = required_free_ram_mb(settings.local_llm_model_path, settings.local_llm_model)
        self._fast_queue.append(
            _FastJob(
                item_id=item_id,
                pdf_path=Path(pdf_path),
                settings=deepcopy(settings),
                custom_journals=dict(custom_journals),
                refresh=refresh,
            )
        )
        self._batch_total += 1
        if not self._pump_timer.isActive():
            self._pump_timer.start()
        if pump_now:
            self._pump(force_sample=False)

    def enqueue_many(
        self,
        jobs: list[tuple[str, Path]],
        settings: AppSettings,
        custom_journals: dict[str, str],
        *,
        refresh: bool = False,
    ) -> None:
        """Reiht einen ganzen Batch (z. B. 500 PDFs aus Unterordnern) effizient mit nur einem Pump-Lauf ein."""
        if not jobs:
            return
        snap_settings = deepcopy(settings)
        snap_journals = dict(custom_journals)
        self._required_ram_mb = required_free_ram_mb(snap_settings.local_llm_model_path, snap_settings.local_llm_model)
        if not self.is_busy:
            self._batch_total = 0
            self._batch_done = 0
            self._low_ram_since = None
            self._cancelled_ids.clear()
        for item_id, pdf_path in jobs:
            self._cancelled_ids.discard(item_id)
            self._fast_queue.append(
                _FastJob(
                    item_id=item_id,
                    pdf_path=Path(pdf_path),
                    settings=snap_settings,
                    custom_journals=snap_journals,
                    refresh=refresh,
                )
            )
            self._batch_total += 1
        if not self._pump_timer.isActive():
            self._pump_timer.start()
        self._pump(force_sample=True)

    def update_settings(self, settings: AppSettings, custom_journals: dict[str, str]) -> None:
        """Übernimmt geänderte Einstellungen in wartende Aufträge; „Online aus“ gilt sofort auch für laufende."""
        snap_settings = deepcopy(settings)
        snap_journals = dict(custom_journals)
        for _path, running_settings, _journals in self._fast_job_meta.values():
            running_settings.online_doi_lookup = snap_settings.online_doi_lookup
        for job in (*self._fast_queue, *self._ai_queue):
            job.settings = snap_settings
            job.custom_journals = snap_journals
        self._required_ram_mb = required_free_ram_mb(snap_settings.local_llm_model_path, snap_settings.local_llm_model)

    def pending_item_ids(self) -> set[str]:
        """IDs aller wartenden und laufenden Einträge."""
        return (
            {j.item_id for j in self._fast_queue}
            | {j.item_id for j in self._ai_queue}
            | self._fast_active
            | set(self._ai_active)
        )

    def pause(self) -> None:
        if not self._paused:
            self._paused = True
            self._emit_progress()

    def resume(self) -> None:
        if self._paused:
            self._paused = False
            self._pump(force_sample=True)

    def remove_item(self, item_id: str) -> None:
        """Entfernt einen einzelnen Eintrag aus den noch nicht gestarteten Queues."""
        self._cancelled_ids.add(item_id)
        removed = False
        if self._fast_queue:
            new_fast = deque(j for j in self._fast_queue if j.item_id != item_id)
            if len(new_fast) != len(self._fast_queue):
                self._fast_queue = new_fast
                removed = True
        if self._ai_queue:
            new_ai = deque(j for j in self._ai_queue if j.item_id != item_id)
            if len(new_ai) != len(self._ai_queue):
                self._ai_queue = new_ai
                removed = True
        if removed:
            self._batch_total = max(self._batch_done, self._batch_total - 1)
            if not self.is_busy:
                self._pump_timer.stop()
            self._emit_progress()

    def cancel_all(self) -> tuple[list[str], list[tuple[str, PaperMetadata, str]]]:
        """Bricht alle laufenden und wartenden Analysen ab.

        Rückgabe:
        - unstarted_ids: Items, die Stufe 1 noch nicht abgeschlossen hatten.
        - stage1_settled: Items aus der KI-Queue, die bereits ein gültiges Stufe-1-Ergebnis haben.
        """
        self._generation += 1
        self._cancel_signal.set()
        pdf_reader.abort(self._cancel_signal)
        self._cancel_signal = threading.Event()
        if self._ai_active:
            # Laufende KI-Anfrage wirklich beenden, statt ihr Ergebnis nur zu verwerfen
            LocalTitleLLM.unload()
        unstarted_ids: list[str] = [j.item_id for j in self._fast_queue] + list(self._fast_active)
        stage1_settled: list[tuple[str, PaperMetadata, str]] = [
            (j.item_id, j.fast_result.metadata, j.fast_target) for j in self._ai_queue
        ] + [
            (j.item_id, j.fast_result.metadata, j.fast_target) for j in self._ai_active.values()
        ]

        self._fast_queue.clear()
        self._ai_queue.clear()
        self._fast_active.clear()
        self._fast_job_meta.clear()
        self._ai_active.clear()
        self._cancelled_ids.clear()
        self._paused = False
        self._batch_total = 0
        self._batch_done = 0
        self._pump_timer.stop()
        self._emit_progress()
        return unstarted_ids, stage1_settled

    def shutdown(self, timeout_sec: float = 30.0) -> bool:
        """Sauberes Herunterfahren beim Schließen des Hauptfensters.

        Wartet auf laufende Worker: Würden Fenster und Scheduler abgebaut, während ein Worker noch seine
        Signale nutzt, stürzt der Prozess in Qt/shiboken ab (Segfault). False, wenn einer nicht fertig wird.
        """
        deadline = time.monotonic() + timeout_sec
        self._idle_timer.stop()
        self.cancel_all()
        LocalTitleLLM.begin_shutdown()
        pdf_reader.begin_shutdown()
        try:
            return all(
                pool.waitForDone(max(0, int((deadline - time.monotonic()) * 1000)))
                for pool in (self._fast_pool, self._ai_pool)
            )
        finally:
            LocalTitleLLM.end_shutdown()
            pdf_reader.end_shutdown()

    def _refresh_budget(self, *, force: bool = False) -> SchedulingBudget:
        now = time.monotonic()
        if force or (now - self._last_sample_ts) >= 0.75:
            self._last_resources = self.resource_monitor.sample()
            self._last_sample_ts = now
            self._last_budget = compute_scheduling_budget(
                self._last_resources,
                llm_loaded=LocalTitleLLM.is_loaded(),
                min_free_ram_before_llm_mb=self._required_ram_mb,
            )
            if self._last_budget.allow_ai:
                self._low_ram_since = None
            elif self._low_ram_since is None:
                self._low_ram_since = now
        return self._last_budget

    def _give_up_waiting_for_ram(self) -> bool:
        """True, wenn der RAM nie reichen kann oder schon länger als die Wartezeit knapp ist."""
        if self._last_resources.ram_total_mb < self._required_ram_mb:
            return True
        return self._low_ram_since is not None and time.monotonic() - self._low_ram_since >= self.low_ram_wait_seconds

    def _on_pump_tick(self) -> None:
        if not self.is_busy:
            self._pump_timer.stop()
            return
        self._pump(force_sample=True)

    def _pump(self, *, force_sample: bool = False) -> None:
        budget = self._refresh_budget(force=force_sample)

        if not self._paused:
            # 1) Fast Lane auffüllen (PyMuPDF + Crossref)
            while self._fast_queue and len(self._fast_active) < budget.fast_workers:
                job = self._fast_queue.popleft()
                if job.item_id in self._cancelled_ids:
                    continue
                self._fast_active.add(job.item_id)
                self._fast_job_meta[job.item_id] = (job.pdf_path, job.settings, job.custom_journals)
                worker = FastAnalyzeWorker(
                    generation=self._generation,
                    item_id=job.item_id,
                    pdf_path=job.pdf_path,
                    settings=job.settings,
                    custom_journals=job.custom_journals,
                    config_store=self.config_store,
                    refresh=job.refresh,
                    cancel_signal=self._cancel_signal,
                )
                wkey = f"fast:{self._generation}:{job.item_id}"
                self._live_workers[wkey] = worker
                worker.signals.finished.connect(self._on_fast_finished)
                worker.signals.failed.connect(self._on_fast_failed)
                self._fast_pool.start(worker)

            # 2) AI Lane (adaptiv nach freiem RAM & CPU-Last)
            if self._ai_queue:
                if not budget.allow_ai and not self._give_up_waiting_for_ram():
                    pass  # Der Zeitgeber prüft weiter; sobald wieder RAM frei ist, geht es mit der KI weiter
                elif not budget.allow_ai:
                    # Dauerhaft zu wenig RAM: statt Crash/Swap sauber auf 0-MB-Regel-Fallback abschließen
                    drained = 0
                    while self._ai_queue and drained < 16:
                        ajob = self._ai_queue.popleft()
                        if ajob.item_id in self._cancelled_ids:
                            continue
                        meta = ajob.fast_result.metadata
                        meta.rebuild_warnings(settings=ajob.settings)
                        target = build_filename(meta, ajob.settings, parent_dir=ajob.pdf_path.parent)
                        self._batch_done = min(self._batch_total, self._batch_done + 1)
                        self.item_finished.emit(ajob.item_id, meta, target, True)
                        drained += 1
                    if self._ai_queue:
                        QTimer.singleShot(50, self._on_cooldown_ready)
                else:
                    now = time.monotonic()
                    if now < self._ai_cooldown_until:
                        delay_ms = max(40, int((self._ai_cooldown_until - now) * 1000))
                        QTimer.singleShot(delay_ms, self._on_cooldown_ready)
                    else:
                        while self._ai_queue and not self._ai_active:
                            ajob = self._ai_queue.popleft()
                            if ajob.item_id in self._cancelled_ids:
                                continue
                            self._ai_active[ajob.item_id] = ajob
                            worker = AiEnrichWorker(
                                generation=self._generation,
                                item_id=ajob.item_id,
                                pdf_path=ajob.pdf_path,
                                fast_result=ajob.fast_result,
                                settings=ajob.settings,
                                custom_journals=ajob.custom_journals,
                                allow_ai=True,
                            )
                            wkey = f"ai:{self._generation}:{ajob.item_id}"
                            self._live_workers[wkey] = worker
                            worker.signals.finished.connect(self._on_ai_finished)
                            worker.signals.failed.connect(self._on_ai_failed)
                            self._ai_pool.start(worker)
                            if budget.ai_cooldown_ms > 0:
                                self._ai_cooldown_until = time.monotonic() + (budget.ai_cooldown_ms / 1000.0)
                                break

        if not self.is_busy:
            self._pump_timer.stop()
        self._emit_progress()

    def _on_cooldown_ready(self) -> None:
        if self.is_busy and not self._paused:
            self._pump(force_sample=False)

    def _on_fast_finished(
        self,
        generation: int,
        item_id: str,
        fast_result: FastExtractionResult,
        target_filename: str,
    ) -> None:
        self._live_workers.pop(f"fast:{generation}:{item_id}", None)
        if generation != self._generation:
            return  # Derselbe Eintrag kann inzwischen neu eingereiht sein
        if item_id in self._cancelled_ids:
            self._fast_active.discard(item_id)
            self._fast_job_meta.pop(item_id, None)
            return

        self._fast_active.discard(item_id)
        if fast_result.needs_ai:
            # Find original path/settings via lightweight snapshot stored? Better: store in _fast_meta
            meta_info = self._fast_job_meta.pop(item_id, None)
            if meta_info is None:
                self._batch_done = min(self._batch_total, self._batch_done + 1)
                self.item_finished.emit(item_id, fast_result.metadata, target_filename, False)
            else:
                pdf_path, settings, custom_journals = meta_info
                self.item_fast_preview.emit(item_id, fast_result.metadata, target_filename)
                self._ai_queue.append(
                    _AiJob(
                        item_id=item_id,
                        pdf_path=pdf_path,
                        fast_result=fast_result,
                        fast_target=target_filename,
                        settings=settings,
                        custom_journals=custom_journals,
                    )
                )
        else:
            self._fast_job_meta.pop(item_id, None)
            self._batch_done = min(self._batch_total, self._batch_done + 1)
            self.item_finished.emit(item_id, fast_result.metadata, target_filename, False)

        self._pump(force_sample=False)

    def _on_fast_failed(self, generation: int, item_id: str, error_msg: str) -> None:
        self._live_workers.pop(f"fast:{generation}:{item_id}", None)
        if generation != self._generation:
            return
        self._fast_job_meta.pop(item_id, None)
        if item_id in self._cancelled_ids:
            self._fast_active.discard(item_id)
            return
        self._fast_active.discard(item_id)
        self._batch_done = min(self._batch_total, self._batch_done + 1)
        self.item_failed.emit(item_id, error_msg)
        self._pump(force_sample=False)

    def _on_ai_finished(
        self,
        generation: int,
        item_id: str,
        metadata: PaperMetadata,
        target_filename: str,
    ) -> None:
        self._live_workers.pop(f"ai:{generation}:{item_id}", None)
        if generation != self._generation:
            return
        if item_id in self._cancelled_ids:
            self._ai_active.pop(item_id, None)
            return
        self._ai_active.pop(item_id, None)
        self._batch_done = min(self._batch_total, self._batch_done + 1)
        self.item_finished.emit(item_id, metadata, target_filename, False)
        self._pump(force_sample=False)

    def _on_ai_failed(self, generation: int, item_id: str, error_msg: str) -> None:
        self._live_workers.pop(f"ai:{generation}:{item_id}", None)
        if generation != self._generation:
            return
        ajob = self._ai_active.pop(item_id, None)
        if item_id in self._cancelled_ids:
            return
        self._batch_done = min(self._batch_total, self._batch_done + 1)
        if ajob is not None:
            # Selbst wenn KI-Schritt fehlschlägt, bleibt das saubere Stufe-1-Ergebnis erhalten!
            self.item_finished.emit(item_id, ajob.fast_result.metadata, ajob.fast_target, False)
        else:
            self.item_failed.emit(item_id, error_msg)
        self._pump(force_sample=False)

    def _check_idle_unload(self) -> None:
        if self.is_busy:
            return
        if LocalTitleLLM.unload_if_idle(self.idle_unload_seconds):
            self.idle_unloaded.emit()

    def _emit_progress(self) -> None:
        self.progress_changed.emit(
            self._batch_done,
            self._batch_total,
            self.ai_pending_count,
            self._last_budget.mode,
            self._last_resources,
            self._paused,
        )
