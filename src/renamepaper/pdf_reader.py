"""Zugriff auf PDFs über einen eigenen Leseprozess mit Zeitlimit (siehe pdf_reader_child.py).

Der Prozess bleibt für weitere Dateien bestehen. Es liest immer nur einer, weil MuPDF nicht threadsicher ist.
"""

from __future__ import annotations

import atexit
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from typing import Any

from . import child_guard
from .applog import log
from .cancellation import current_signal, is_cancelled
from .errors import PdfReadError
from .file_lock import OWN_HELPER_PIDS, win_io_path

READ_TIMEOUT_SEC = 60.0
_START_TIMEOUT_SEC = 60.0
_STOP_TIMEOUT_SEC = 2.0
_HANG_MEMORY_SEC = 600.0

_CHILD_SCRIPT = Path(__file__).with_name("pdf_reader_child.py")
_ERRORS = {
    "missing": ("Die Datei wurde nicht gefunden.", "The file was not found."),
    "denied": ("Kein Zugriff auf die Datei.", "Access to the file was denied."),
    "empty": ("Die Datei ist leer (0 Byte).", "The file is empty (0 bytes)."),
    "damaged": ("Die Datei ist beschädigt oder keine PDF.", "The file is damaged or not a PDF."),
    "password": ("Die PDF ist passwortgeschützt.", "The PDF is password-protected."),
    "crashed": (
        "Die Datei ist vermutlich beschädigt: Beim Lesen ist die PDF-Bibliothek abgestürzt.",
        "The file is probably damaged: the PDF library crashed while reading it.",
    ),
    "timeout": (
        "Das Lesen dauert zu lange. Die Datei ist vermutlich beschädigt, oder das Laufwerk antwortet nicht.",
        "Reading takes too long. The file is probably damaged, or the drive does not respond.",
    ),
    "aborted": ("Das Lesen wurde abgebrochen.", "Reading was cancelled."),
    "no_reader": ("Der PDF-Leser lässt sich nicht starten.", "The PDF reader could not be started."),
}


def _error(reason: str) -> PdfReadError:
    de, en = _ERRORS.get(reason, _ERRORS["damaged"])
    return PdfReadError(de=de, en=en)


class _ReaderProcess:
    def __init__(self) -> None:
        python = Path(sys.executable)
        if sys.platform == "win32" and python.name.lower() == "pythonw.exe":
            python = python.with_name("python.exe") if python.with_name("python.exe").is_file() else python
        self.proc = subprocess.Popen(
            # -P: Der Ordner des Skripts darf keine gleichnamigen Bibliotheken verdecken
            [str(python), "-P", str(_CHILD_SCRIPT), str(int(READ_TIMEOUT_SEC) + 10)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.aborted = False
        OWN_HELPER_PIDS.add(self.proc.pid)
        if sys.platform == "win32":
            child_guard.tie_to_app(self.proc)
        self._replies: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        with self.proc.stdout as stream:
            for line in stream:
                self._replies.put(line)
        self._replies.put(b"")  # Prozess beendet

    def wait_until_ready(self) -> bool:
        try:
            return self._replies.get(timeout=_START_TIMEOUT_SEC) != b""
        except queue.Empty:
            return False

    def ask(self, request: dict[str, str], timeout: float) -> dict[str, Any] | None:
        """Antwort des Prozesses oder None, wenn er sich beendet hat. Wirft queue.Empty nach dem Zeitlimit."""
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.write(json.dumps(request).encode("ascii") + b"\n")
            self.proc.stdin.flush()
        except OSError:
            return None
        line = self._replies.get(timeout=timeout)
        return json.loads(line) if line.endswith(b"\n") else None

    def _kill(self) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass  # Windows: wird bereits beendet

    def abort(self) -> None:
        """Beendet den Prozess und weckt `ask`, auch wenn er wegen eines toten Laufwerks nicht enden kann."""
        self.aborted = True
        self._kill()
        self._replies.put(b"")

    def stop(self) -> None:
        self._kill()
        try:
            self.proc.wait(_STOP_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            # Wartet der Prozess auf ein totes Laufwerk, kann ihn nicht einmal das System beenden. Er bleibt zurück,
            # bis das Laufwerk antwortet oder getrennt wird; bis dahin hält er die Datei womöglich geöffnet.
            log.error("PDF-Leser reagiert nicht auf das Beenden und wird aufgegeben")
            threading.Thread(target=self._clean_up, daemon=True).start()
        else:
            self._clean_up()

    def _clean_up(self) -> None:
        self.proc.wait()
        if self.proc.stdin is not None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        child_guard.release(self.proc)
        OWN_HELPER_PIDS.discard(self.proc.pid)


_lock = threading.Lock()
_reader: _ReaderProcess | None = None
_reading_for: threading.Event | None = None  # Abbruchsignal der Analyse, für die gerade gelesen wird
_closing = threading.Event()
_timed_out: dict[str, float] = {}


def _check_still_wanted() -> None:
    if _closing.is_set() or is_cancelled():
        raise _error("aborted")


def read_pdf(pdf_path: Path, what: str) -> dict[str, Any]:
    """Liest eine PDF; `what` ist „front“ oder „first_page“. Wirft PdfReadError mit verständlicher Ursache."""
    global _reading_for
    request = {"what": what, "path": str(win_io_path(pdf_path))}
    with _lock:
        _reading_for = current_signal()
        try:
            return _read_locked(request, what)
        finally:
            _reading_for = None


def _read_locked(request: dict[str, str], what: str) -> dict[str, Any]:
    global _reader
    path = request["path"]
    _check_still_wanted()
    # Beim Vergleich mit Nachbardateien nicht für jedes Supplement erneut auf dieselbe hängende Datei warten
    if what == "first_page" and time.monotonic() - _timed_out.get(path, -_HANG_MEMORY_SEC) < _HANG_MEMORY_SEC:
        raise _error("timeout")
    if _reader is not None and (_reader.aborted or _reader.proc.poll() is not None):
        _reader.stop()  # zwischen zwei Dateien beendet
        _reader = None
    if _reader is None:
        try:
            _reader = _ReaderProcess()
        except OSError as exc:
            log.error("PDF-Leser nicht gestartet: %s", type(exc).__name__)
            raise _error("no_reader") from exc
        # Ein Abbruch, der vor dieser Zuweisung kam, fand noch keinen Prozess vor, den er beenden konnte
        ready = not _closing.is_set() and not is_cancelled() and _reader.wait_until_ready()
        if not ready:
            reader, _reader = _reader, None
            reader.stop()
            _check_still_wanted()
            if reader.aborted:
                raise _error("aborted")
            log.error("PDF-Leser startet nicht (Exit %s)", reader.proc.returncode)
            raise _error("no_reader")
    reader = _reader
    try:
        reply = reader.ask(request, READ_TIMEOUT_SEC)
    except queue.Empty:
        reply = {"error": "timeout"}
    if reply is None or reply.get("error") == "timeout":
        reader.stop()
        _reader = None
        reason = "aborted" if reader.aborted else ("crashed" if reply is None else "timeout")
        if reason == "timeout":
            _timed_out[path] = time.monotonic()
        if reason != "aborted":
            log.error("PDF-Leser beendet (%s, Exit %s)", reason, reader.proc.returncode)
        raise _error(reason)
    _timed_out.pop(path, None)
    if "error" in reply:
        raise _error(reply["error"])
    return reply


def abort(signal: threading.Event | None = None) -> None:
    """Bricht einen laufenden Lesevorgang sofort ab; danach geht es mit einem neuen Prozess weiter.

    Mit `signal` nur, wenn für diese (bereits als abgebrochen markierte) Analyse gelesen wird.
    """
    reader = _reader
    if reader is not None and (signal is None or _reading_for is signal):
        reader.abort()


def begin_shutdown() -> None:
    """Bricht ab und lässt bis `end_shutdown()` keine neuen Lesevorgänge zu."""
    _closing.set()
    abort()


def end_shutdown() -> None:
    _closing.clear()


def _stop_at_exit() -> None:
    begin_shutdown()
    if _reader is not None:
        _reader.stop()


atexit.register(_stop_at_exit)
