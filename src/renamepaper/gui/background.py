"""Führt langsame Aktionen (Extraktion, KI, Ordnersuche) außerhalb des GUI-Threads aus.

Hintergrund-Threads halten nie die letzte Referenz auf Qt-Objekte: Qt würde sie sonst im falschen Thread freigeben
und abstürzen. Alle Rückrufe bleiben deshalb in `_tasks`, das nur der GUI-Thread leert.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
import itertools
from queue import Empty, SimpleQueue
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal, Slot
import shiboken6

from ..applog import describe_error, log


@dataclass
class _Task:
    owner: QObject
    work: Callable[[], Any]
    on_done: Callable[[Any], None]
    on_error: Callable[[Exception], None]
    future: Future[None] | None = None


_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="renamepaper-bg")
_ids = itertools.count()
_tasks: dict[int, _Task] = {}
_results: SimpleQueue[tuple[int, Any, Exception | None]] = SimpleQueue()


class _Dispatcher(QObject):
    """Lebt für die gesamte Laufzeit im GUI-Thread und stellt dort die Ergebnisse zu."""

    ready = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.ready.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    @Slot()
    def _deliver(self) -> None:
        while True:
            try:
                task_id, result, error = _results.get_nowait()
            except Empty:
                return
            task = _tasks.pop(task_id, None)
            # Existiert das Fenster nicht mehr, verfällt das Ergebnis
            if task is None or not shiboken6.isValid(task.owner):
                continue
            if error is None:
                task.on_done(result)
            else:
                task.on_error(error)


_dispatcher: _Dispatcher | None = None


def run_in_background(
    owner: QObject,
    work: Callable[[], Any],
    on_done: Callable[[Any], None],
    on_error: Callable[[Exception], None],
) -> None:
    """Startet `work` in einem Hintergrund-Thread; die Rückrufe laufen im GUI-Thread. Nur von dort aufrufen."""
    global _dispatcher
    if _dispatcher is None:
        _dispatcher = _Dispatcher()
    task_id = next(_ids)
    task = _tasks[task_id] = _Task(owner, work, on_done, on_error)
    task.future = _executor.submit(_run, task_id, _dispatcher)


def _run(task_id: int, dispatcher: _Dispatcher) -> None:
    result, error = None, None
    try:
        result = _tasks[task_id].work()
    except Exception as exc:
        log.warning("Hintergrundaktion fehlgeschlagen: %s", describe_error(exc))
        error = exc
    _results.put((task_id, result, error))
    del result, error
    dispatcher.ready.emit()


def wait_for_background(timeout_sec: float = 30.0) -> bool:
    """Wartet beim Beenden auf laufende Aktionen; noch nicht begonnene entfallen. False, wenn eine nicht endet."""
    running = [t.future for t in _tasks.values() if t.future is not None and not t.future.cancel()]
    return not wait(running, timeout=timeout_sec).not_done
