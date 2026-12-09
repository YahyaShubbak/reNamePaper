"""Sicheres Umbenennen auf Windows inkl. Lock-Erkennung (Restart Manager API) und Warteschlange."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import os
from pathlib import Path
import sys
import uuid

ERROR_MORE_DATA = 234
CCH_RM_MAX_APP_NAME = 255
CCH_RM_MAX_SVC_NAME = 63
CCH_RM_SESSION_KEY = 32

# Windows-Fehlercodes für gesperrte / geöffnete Dateien
_LOCK_WINERRORS: set[int] = {5, 32, 33}  # ACCESS_DENIED, SHARING_VIOLATION, LOCK_VIOLATION


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class _RM_UNIQUE_PROCESS(ctypes.Structure):
    _fields_ = [
        ("dwProcessId", wintypes.DWORD),
        ("ProcessStartTime", _FILETIME),
    ]


class _RM_PROCESS_INFO(ctypes.Structure):
    _fields_ = [
        ("Process", _RM_UNIQUE_PROCESS),
        ("strAppName", ctypes.c_wchar * (CCH_RM_MAX_APP_NAME + 1)),
        ("strServiceShortName", ctypes.c_wchar * (CCH_RM_MAX_SVC_NAME + 1)),
        ("ApplicationType", wintypes.DWORD),
        ("AppStatus", wintypes.ULONG),
        ("TSSessionId", wintypes.DWORD),
        ("bRestartable", wintypes.BOOL),
    ]


def get_locking_processes(path: Path) -> list[str]:
    """Ermittelt unter Windows über die Restart Manager API, welche Programme eine Datei sperren."""
    if sys.platform != "win32":
        return []
    try:
        rstrtmgr = ctypes.WinDLL("rstrtmgr")
    except OSError:
        return []

    session_handle = wintypes.DWORD(0)
    session_key = ctypes.create_unicode_buffer(CCH_RM_SESSION_KEY + 1)

    res = rstrtmgr.RmStartSession(ctypes.byref(session_handle), 0, session_key)
    if res != 0:
        return []

    try:
        file_array = (ctypes.c_wchar_p * 1)(str(path.resolve()))
        res = rstrtmgr.RmRegisterResources(
            session_handle,
            1,
            file_array,
            0,
            None,
            0,
            None,
        )
        if res != 0:
            return []

        needed = wintypes.UINT(0)
        count = wintypes.UINT(0)
        reasons = wintypes.DWORD(0)

        res = rstrtmgr.RmGetList(
            session_handle,
            ctypes.byref(needed),
            ctypes.byref(count),
            None,
            ctypes.byref(reasons),
        )
        if res != ERROR_MORE_DATA or needed.value == 0:
            return []

        buf_size = needed.value + 4
        proc_info = (_RM_PROCESS_INFO * buf_size)()
        count = wintypes.UINT(buf_size)
        res = rstrtmgr.RmGetList(
            session_handle,
            ctypes.byref(needed),
            ctypes.byref(count),
            proc_info,
            ctypes.byref(reasons),
        )
        if res != 0:
            return []

        names: list[str] = []
        for i in range(count.value):
            app_name = proc_info[i].strAppName.strip()
            if app_name and app_name not in names:
                names.append(app_name)
        return names
    except Exception:
        return []
    finally:
        try:
            rstrtmgr.RmEndSession(session_handle)
        except Exception:
            pass


@dataclass
class RenameResult:
    outcome: str  # "renamed" | "unchanged" | "locked" | "collision" | "missing" | "error"
    source: Path
    target: Path
    message: str = ""
    blocking_processes: list[str] = field(default_factory=list)


def _is_same_path_case_insensitive(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))
    except OSError:
        return False


def suggest_unique_target(target: Path) -> Path:
    """Erzeugt einen eindeutigen Zieldateinamen wie 'Name (2).pdf', falls die Datei schon existiert."""
    if not target.exists():
        return target
    stem = target.stem
    suffix = target.suffix
    parent = target.parent
    counter = 2
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def is_file_locked(path: Path) -> tuple[bool, list[str]]:
    """Prüft nicht-destruktiv, ob eine Datei derzeit exklusiv gesperrt ist."""
    if not path.exists():
        return False, []
    try:
        with open(path, "r+b"):
            return False, []
    except PermissionError:
        return True, get_locking_processes(path)
    except OSError as exc:
        if getattr(exc, "winerror", None) in _LOCK_WINERRORS:
            return True, get_locking_processes(path)
        return False, []


def try_rename_pdf(source: Path, target: Path) -> RenameResult:
    """Versucht eine PDF-Datei sicher umzubenennen, ohne bestehende Dateien zu überschreiben."""
    source = Path(source)
    target = Path(target)

    if not source.exists():
        return RenameResult(
            outcome="missing",
            source=source,
            target=target,
            message="Quelldatei wurde nicht gefunden (evtl. verschoben oder gelöscht).",
        )

    # Exakt identischer Name
    if str(source.resolve()) == str(target.resolve()) and source.name == target.name:
        return RenameResult(
            outcome="unchanged",
            source=source,
            target=target,
            message="Dateiname entspricht bereits dem Zielnamen.",
        )

    # Nur Groß-/Kleinschreibung geändert (auf Windows via 2-Step-Rename)
    case_only = _is_same_path_case_insensitive(source, target) and source.name != target.name
    if not case_only and target.exists():
        return RenameResult(
            outcome="collision",
            source=source,
            target=target,
            message=f"Zieldatei existiert bereits: {target.name}",
        )

    try:
        if case_only:
            tmp = source.with_name(f".__rp_tmp_{uuid.uuid4().hex[:8]}_{source.name}")
            os.rename(source, tmp)
            try:
                os.rename(tmp, target)
            except Exception:
                # Rollback versuchen
                try:
                    os.rename(tmp, source)
                except Exception:
                    pass
                raise
        else:
            os.rename(source, target)

        return RenameResult(
            outcome="renamed",
            source=source,
            target=target,
            message="Erfolgreich umbenannt.",
        )
    except PermissionError:
        procs = get_locking_processes(source)
        return RenameResult(
            outcome="locked",
            source=source,
            target=target,
            message=_format_lock_message(procs),
            blocking_processes=procs,
        )
    except OSError as exc:
        if getattr(exc, "winerror", None) in _LOCK_WINERRORS:
            procs = get_locking_processes(source)
            return RenameResult(
                outcome="locked",
                source=source,
                target=target,
                message=_format_lock_message(procs),
                blocking_processes=procs,
            )
        return RenameResult(
            outcome="error",
            source=source,
            target=target,
            message=f"Fehler beim Umbenennen: {exc}",
        )


def _format_lock_message(procs: list[str]) -> str:
    if procs:
        app_list = ", ".join(procs[:2])
        return f"PDF ist noch geöffnet ({app_list}) – bitte schließen. Wird automatisch umbenannt."
    return "PDF ist noch geöffnet – bitte schließen. Wird nach dem Schließen automatisch umbenannt."
