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
from typing import Any

from . import child_guard
from .applog import log
from .errors import PdfReadError
from .file_lock import OWN_HELPER_PIDS, win_io_path

READ_TIMEOUT_SEC = 60.0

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

    def stop(self) -> None:
        self.proc.kill()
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
_closing = threading.Event()


def read_pdf(pdf_path: Path, what: str) -> dict[str, Any]:
    """Liest eine PDF; `what` ist „front“ oder „first_page“. Wirft PdfReadError mit verständlicher Ursache."""
    global _reader
    request = {"what": what, "path": str(win_io_path(pdf_path))}
    with _lock:
        if _closing.is_set():
            raise _error("aborted")
        if _reader is not None and (_reader.aborted or _reader.proc.poll() is not None):
            _reader.stop()  # zwischen zwei Dateien beendet
            _reader = None
        if _reader is None:
            try:
                _reader = _ReaderProcess()
            except OSError as exc:
                log.error("PDF-Leser nicht gestartet: %s", type(exc).__name__)
                raise _error("no_reader") from exc
        reader = _reader
        try:
            reply = reader.ask(request, READ_TIMEOUT_SEC)
        except queue.Empty:
            reply = {"error": "timeout"}
        if reply is None or reply.get("error") == "timeout":
            reader.stop()
            _reader = None
            reason = "aborted" if reader.aborted else ("crashed" if reply is None else "timeout")
            if reason != "aborted":
                log.error("PDF-Leser beendet (%s, Exit %s)", reason, reader.proc.returncode)
            raise _error(reason)
    if "error" in reply:
        raise _error(reply["error"])
    return reply


def abort() -> None:
    """Bricht einen laufenden Lesevorgang sofort ab; danach geht es mit einem neuen Prozess weiter."""
    reader = _reader
    if reader is not None:
        reader.aborted = True
        reader.proc.kill()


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
