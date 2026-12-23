"""Protokolldatei für Fehler, die die Oberfläche nur knapp oder gar nicht meldet.

Ins Protokoll gehören Ursache und Ort eines Fehlers, nie PDF-Text oder der Schlüssel des KI-Servers.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import platform
import sys
import threading
from typing import Any

from . import __version__

log = logging.getLogger("renamepaper")
log.addHandler(logging.NullHandler())
log.propagate = False

LOG_FILE_NAME = "renamepaper.log"
_MAX_BYTES = 512 * 1024
_BACKUPS = 3


def log_dir(data_dir: Path) -> Path:
    return data_dir / "logs"


def describe_error(exc: BaseException) -> str:
    """Fehlerart und Meldung in einer Zeile."""
    text = " ".join(str(exc).split())
    return f"{type(exc).__name__}: {text[:300]}" if text else type(exc).__name__


def setup_logging(data_dir: Path) -> Path | None:
    """Schreibt ab jetzt nach <data_dir>/logs und protokolliert auch unbehandelte Fehler."""
    folder = log_dir(data_dir)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            folder / LOG_FILE_NAME, maxBytes=_MAX_BYTES, backupCount=_BACKUPS, encoding="utf-8", errors="replace"
        )
    except OSError:
        return None  # Ohne Protokoll läuft die App trotzdem
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    for old in [h for h in log.handlers if isinstance(h, RotatingFileHandler)]:
        log.removeHandler(old)
        old.close()
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.info("ReNamePaper %s, Python %s, %s", __version__, platform.python_version(), platform.platform())
    _install_exception_hooks()
    return folder / LOG_FILE_NAME


def _install_exception_hooks() -> None:
    if getattr(sys.excepthook, "_renamepaper", False):
        return
    previous = sys.excepthook
    previous_thread = threading.excepthook

    def hook(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
        if not issubclass(exc_type, KeyboardInterrupt):
            log.error("Unbehandelter Fehler", exc_info=(exc_type, exc, tb))
        previous(exc_type, exc, tb)

    def thread_hook(args: Any) -> None:
        if args.exc_value is not None:
            log.error("Unbehandelter Fehler im Thread", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        previous_thread(args)

    hook._renamepaper = True  # type: ignore[attr-defined]
    sys.excepthook = hook
    threading.excepthook = thread_hook
