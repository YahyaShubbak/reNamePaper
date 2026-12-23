"""Beendet einen Kindprozess auch dann, wenn die App selbst abstürzt oder hart beendet wird.

`atexit` läuft bei SIGTERM, SIGKILL oder einem Absturz nicht; ein KI-Server würde sonst mit mehreren GB RAM
weiterlaufen.

- Windows: Job Object, das alle zugeordneten Prozesse beendet, sobald die App ihr Handle verliert
- Linux/macOS: kleiner Shell-Prozess, der an einer Pipe der App wartet. Endet die App, schließt das System die
  Pipe, und der Wächter beendet den Kindprozess. (PR_SET_PDEATHSIG ist ungeeignet: Es löst schon aus, wenn der
  startende Thread endet.)
"""

from __future__ import annotations

import subprocess
import sys
from typing import Any

from .applog import describe_error, log

# Erst freundlich beenden, nach 2 s erzwingen
_WATCHDOG_SCRIPT = 'read -r _; kill -TERM "$1" 2>/dev/null || exit 0; sleep 2; kill -KILL "$1" 2>/dev/null'

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    def _create_job(proc: subprocess.Popen[Any]) -> Any:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
        ) or not kernel32.AssignProcessToJobObject(job, int(proc._handle)):  # type: ignore[attr-defined]
            error = ctypes.WinError(ctypes.get_last_error())
            kernel32.CloseHandle(job)
            raise error
        return job

    def _close_job(job: Any) -> None:
        ctypes.WinDLL("kernel32").CloseHandle(wintypes.HANDLE(job))


class _Guard:
    def __init__(self, proc: subprocess.Popen[Any]) -> None:
        self.proc = proc
        self._job: Any = None
        self._watchdog: subprocess.Popen[bytes] | None = None
        if sys.platform == "win32":
            self._job = _create_job(proc)
        else:
            # Eigene Sitzung: Signale an die Prozessgruppe der App (z. B. Strg+C) treffen den Wächter nicht
            self._watchdog = subprocess.Popen(
                ["/bin/sh", "-c", _WATCHDOG_SCRIPT, "sh", str(proc.pid)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )

    def close(self) -> None:
        if self._watchdog is not None:
            self._watchdog.kill()
            self._watchdog.wait()
            if self._watchdog.stdin is not None:
                self._watchdog.stdin.close()
        if self._job is not None and sys.platform == "win32":
            _close_job(self._job)


_guards: dict[int, _Guard] = {}


def tie_to_app(proc: subprocess.Popen[Any]) -> None:
    """Bindet einen Kindprozess an die Lebensdauer der App. Schlägt das fehl, läuft er ungesichert weiter."""
    try:
        _guards[id(proc)] = _Guard(proc)
    except OSError as exc:
        log.warning("KI-Server läuft ohne Wächter: %s", describe_error(exc))


def release(proc: subprocess.Popen[Any]) -> None:
    """Nach dem Ende des Kindprozesses aufrufen (seine Prozessnummer kann neu vergeben werden)."""
    guard = _guards.pop(id(proc), None)
    if guard is not None:
        guard.close()
