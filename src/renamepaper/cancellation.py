"""Abbruchsignal für die Analyse, die im aktuellen Thread läuft.

Lesevorgänge und Online-Abfragen liegen tief im Extraktor. Sie fragen hier nach, ob ihr Ergebnis noch gebraucht wird,
statt nach „Abbrechen“ oder beim Beenden Zeitlimits und Wartezeiten auszusitzen.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import threading

_local = threading.local()


@contextmanager
def cancellable(signal: threading.Event) -> Iterator[None]:
    """Alles in diesem Block gilt als abgebrochen, sobald `signal` gesetzt ist."""
    previous = current_signal()
    _local.signal = signal
    try:
        yield
    finally:
        _local.signal = previous


def current_signal() -> threading.Event | None:
    return getattr(_local, "signal", None)


def is_cancelled() -> bool:
    signal = current_signal()
    return signal is not None and signal.is_set()
