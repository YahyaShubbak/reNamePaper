"""Sicheres Umbenennen auf Windows, Linux und macOS inkl. Lock-Erkennung (Restart Manager / /proc / lsof)."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
import errno
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid

if sys.platform == "win32":
    from ctypes import wintypes

ERROR_MORE_DATA = 234
CCH_RM_MAX_APP_NAME = 255
CCH_RM_MAX_SVC_NAME = 63
CCH_RM_SESSION_KEY = 32

# Windows-Fehlercodes für gesperrte / geöffnete Dateien
_LOCK_WINERRORS: set[int] = {5, 32, 33}  # ACCESS_DENIED, SHARING_VIOLATION, LOCK_VIOLATION

# Harmlose Linux-Hintergrund-Indexer, die eine PDF nicht als "vom Nutzer geöffnet" blockieren sollen
_IGNORED_LINUX_PROCS: set[str] = {
    "tracker-miner-f",
    "tracker-extract",
    "localsearch-3",
    "baloo_file",
    "baloo_file_extr",
    "gvfsd-metadata",
    "tumblerd",
}

# Harmlose macOS-Hintergrundprozesse (Spotlight, QuickLook, Cloud-Sync), die nicht blockieren sollen
_IGNORED_MACOS_PROCS: set[str] = {
    "mds",
    "mds_stores",
    "mdworker",
    "mdworker_shared",
    "corespotlightd",
    "spotlight",
    "quicklookuiservice",
    "qlmanage",
    "finder",
    "bird",
    "cloudd",
    "fileproviderd",
    "revisiond",
    "fseventsd",
    "backupd",
    "tmutil",
}


if sys.platform == "win32":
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


def win_io_path(path: Path) -> Path:
    """Ergänzt unter Windows bei Pfaden >= 255 Zeichen bei Bedarf den \\\\?\\-Präfix für Datei-I/O."""
    if sys.platform != "win32":
        return path
    s = str(path)
    if s.startswith("\\\\?\\"):
        return path
    abs_s = os.path.abspath(s)
    if len(abs_s) >= 255:
        if abs_s.startswith("\\\\"):
            return Path("\\\\?\\UNC\\" + abs_s[2:])
        return Path("\\\\?\\" + abs_s)
    return path


def _norm_dir_key(path: Path) -> str:
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = os.path.abspath(str(path))
    if resolved.startswith("\\\\?\\UNC\\"):
        resolved = "\\\\" + resolved[8:]
    elif resolved.startswith("\\\\?\\"):
        resolved = resolved[4:]
    return os.path.normcase(os.path.normpath(resolved))


def _is_en(lang: str | None) -> bool:
    return bool(lang and lang.strip().lower().startswith("en"))


def _get_windows_locking_processes(path: Path) -> list[str]:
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
        try:
            rm_path = str(path.resolve())
        except OSError:
            rm_path = os.path.abspath(str(path))
        file_array = (ctypes.c_wchar_p * 1)(rm_path)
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


def _get_linux_locking_processes(path: Path, proc_root: Path = Path("/proc")) -> list[str]:
    """Ermittelt unter Linux über /proc/<pid>/fd, welche Nutzerprozesse eine PDF aktuell geöffnet haben."""
    if not proc_root.is_dir():
        return []

    try:
        target_real = os.path.realpath(str(path))
    except OSError:
        return []

    my_pid = str(os.getpid())
    found: list[str] = []

    try:
        entries = list(os.scandir(proc_root))
    except OSError:
        return []

    for entry in entries:
        pid = entry.name
        if not pid.isdigit() or pid == my_pid:
            continue
        fd_dir = Path(entry.path) / "fd"
        try:
            fds = list(os.scandir(fd_dir))
        except OSError:
            continue

        matched = False
        for fd_entry in fds:
            try:
                link_target = os.readlink(fd_entry.path)
            except OSError:
                continue
            # Gelöschte Suffixe (" (deleted)") ignorieren, nur aktive Pfade vergleichen
            if link_target == target_real or os.path.realpath(link_target) == target_real:
                matched = True
                break

        if not matched:
            continue

        comm_path = Path(entry.path) / "comm"
        try:
            proc_name = comm_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            proc_name = f"PID {pid}"

        if proc_name.lower() in _IGNORED_LINUX_PROCS:
            continue
        if proc_name and proc_name not in found:
            found.append(proc_name)

    return found


def _parse_macos_lsof_output(output: str, *, own_pid: int | None = None) -> list[str]:
    """Parst die maschinenlesbare Ausgabe von `lsof -F pc -- <path>` und filtert macOS-Indexer."""
    if not output:
        return []
    me = os.getpid() if own_pid is None else own_pid
    found: list[str] = []
    cur_pid: int | None = None
    for raw_line in output.splitlines():
        if not raw_line:
            continue
        tag, val = raw_line[0], raw_line[1:]
        if tag == "p":
            cur_pid = int(val) if val.isdigit() else None
        elif tag == "c":
            if cur_pid == me:
                continue
            # lsof maskiert Leerzeichen in Prozessnamen als \x20
            name = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), val).strip()
            if not name or name.lower() in _IGNORED_MACOS_PROCS:
                continue
            if name not in found:
                found.append(name)
    return found


def _get_macos_locking_processes(path: Path) -> list[str]:
    """Ermittelt unter macOS über `lsof`, welche Nutzerprogramme (z. B. Preview, Skim, Acrobat) eine PDF öffnen."""
    lsof_exe = shutil.which("lsof") or ("/usr/sbin/lsof" if os.path.exists("/usr/sbin/lsof") else None)
    if not lsof_exe:
        return []
    try:
        target = str(path.resolve())
    except OSError:
        target = str(path)
    try:
        res = subprocess.run(
            [lsof_exe, "-F", "pc", "--", target],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.0,
        )
    except Exception:
        return []
    return _parse_macos_lsof_output(res.stdout)


def get_locking_processes(path: Path) -> list[str]:
    """Ermittelt plattformübergreifend, welche Programme eine Datei derzeit geöffnet haben."""
    if sys.platform == "win32":
        return _get_windows_locking_processes(path)
    if sys.platform.startswith("linux"):
        return _get_linux_locking_processes(path)
    if sys.platform == "darwin":
        return _get_macos_locking_processes(path)
    return []


@dataclass
class RenameResult:
    outcome: str  # "renamed" | "unchanged" | "locked" | "collision" | "missing" | "error"
    source: Path
    target: Path
    message: str = ""
    blocking_processes: list[str] = field(default_factory=list)


def _is_same_path_case_insensitive(a: Path, b: Path) -> bool:
    try:
        # Hinweis: os.path.normcase() ist auf macOS/POSIX eine No-Op -> .casefold() nutzen!
        return os.path.abspath(str(a)).casefold() == os.path.abspath(str(b)).casefold()
    except OSError:
        return False


def suggest_unique_target(target: Path) -> Path:
    """Erzeugt einen eindeutigen Zieldateinamen wie 'Name (2).pdf', falls die Datei schon existiert."""
    if not os.path.lexists(win_io_path(target)):
        return target
    stem = target.stem
    suffix = target.suffix
    parent = target.parent
    for counter in range(2, 10_000):
        candidate = parent / f"{stem} ({counter}){suffix}"
        if not os.path.lexists(win_io_path(candidate)):
            return candidate
    raise RuntimeError(f"Konnte keinen eindeutigen Zieldateinamen fuer {target.name} erzeugen.")


def _atomic_rename_no_overwrite(source: Path, target: Path) -> None:
    """Benennt source -> target um, ohne auf POSIX bestehende Dateien/Symlinks still zu ueberschreiben."""
    if sys.platform == "win32":
        # Windows os.rename schlaegt bei existierendem Ziel mit FileExistsError fehl (kein Ueberschreiben)
        os.rename(win_io_path(source), win_io_path(target))
        return

    # Auf POSIX (Linux/macOS) ueberschreibt os.rename still bestehende Dateien;
    # os.link schlaegt atomar mit FileExistsError fehl und verhindert TOCTOU-Datenverlust.
    try:
        os.link(source, target)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno in (errno.EXDEV, errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS, errno.EMLINK, errno.EACCES):
            # Dateisystem ohne Hardlinks (z. B. FAT32/exFAT/CIFS): letzter lexists-Check vor Fallback
            if os.path.lexists(target):
                raise FileExistsError(errno.EEXIST, "Target already exists", str(target)) from exc
            os.rename(source, target)
            return
        raise
    else:
        try:
            os.unlink(source)
        except Exception:
            # Falls unlink fehlschlaegt, Link zurueckrollen damit kein Duplikat bleibt
            try:
                os.unlink(target)
            except OSError:
                pass
            raise


def is_file_locked(path: Path) -> tuple[bool, list[str]]:
    """Prüft nicht-destruktiv, ob eine Datei derzeit geöffnet bzw. gesperrt ist."""
    io_path = win_io_path(path)
    if not io_path.exists():
        return False, []
    if sys.platform.startswith("linux"):
        procs = _get_linux_locking_processes(path)
        return (bool(procs), procs)
    if sys.platform == "darwin":
        procs = _get_macos_locking_processes(path)
        return (bool(procs), procs)
    try:
        with open(io_path, "r+b"):
            return False, []
    except PermissionError:
        return True, get_locking_processes(path)
    except OSError as exc:
        if getattr(exc, "winerror", None) in _LOCK_WINERRORS:
            return True, get_locking_processes(path)
        return False, []


def try_rename_pdf(source: Path, target: Path, *, lang: str = "de") -> RenameResult:
    """Versucht eine PDF-Datei sicher umzubenennen, ohne bestehende Dateien zu überschreiben
    und ohne den Ursprungsordner zu verlassen.
    """
    source = Path(source)
    target = Path(target)
    en = _is_en(lang)
    src_io = win_io_path(source)
    tgt_io = win_io_path(target)

    if not src_io.exists():
        return RenameResult(
            outcome="missing",
            source=source,
            target=target,
            message=(
                "Source file was not found (it may have been moved or deleted)."
                if en
                else "Quelldatei wurde nicht gefunden (evtl. verschoben oder gelöscht)."
            ),
        )

    if not src_io.is_file():
        return RenameResult(
            outcome="error",
            source=source,
            target=target,
            message="Source is not a regular file." if en else "Quelle ist keine reguläre Datei.",
        )

    # Schutz vor Path-Traversal, Verzeichniswechsel oder fehlerhafter Dateiendung
    if (
        not target.name
        or target.name in (".", "..")
        or "/" in target.name
        or "\\" in target.name
        or target.suffix.lower() != ".pdf"
    ):
        return RenameResult(
            outcome="error",
            source=source,
            target=target,
            message=(
                f"Invalid target PDF filename: {target.name}"
                if en
                else f"Ungültiger Ziel-PDF-Dateiname: {target.name}"
            ),
        )

    same_parent = _norm_dir_key(source.parent) == _norm_dir_key(target.parent)
    if not same_parent:
        return RenameResult(
            outcome="error",
            source=source,
            target=target,
            message=(
                "Security abort: target path is outside the source folder."
                if en
                else "Sicherheitsabbruch: Zielpfad liegt außerhalb des Quellordners."
            ),
        )

    # Exakt identischer Name
    if _norm_dir_key(source) == _norm_dir_key(target) and source.name == target.name:
        return RenameResult(
            outcome="unchanged",
            source=source,
            target=target,
            message=(
                "Filename already matches the target name."
                if en
                else "Dateiname entspricht bereits dem Zielnamen."
            ),
        )

    # Case-only-Umbenennung (z. B. paper.pdf -> Paper.pdf auf case-insensitivem NTFS/APFS).
    # os.path.samefile() schützt zusätzlich case-sensitive APFS-Volumes vor Überschreiben einer Zweitdatei.
    is_case_insensitive_os = sys.platform in ("win32", "darwin")
    target_exists = os.path.lexists(tgt_io)
    case_only = False
    if is_case_insensitive_os and source.name != target.name and _is_same_path_case_insensitive(source, target):
        if target_exists:
            try:
                case_only = os.path.samefile(src_io, tgt_io)
            except OSError:
                case_only = False
    if not case_only and target_exists:
        return RenameResult(
            outcome="collision",
            source=source,
            target=target,
            message=(
                f"Target file already exists: {target.name}"
                if en
                else f"Zieldatei existiert bereits: {target.name}"
            ),
        )

    # Unter Linux und macOS erlaubt POSIX ein Umbenennen offener Dateien; wir prüfen proaktiv
    # (/proc bzw. lsof), damit offene PDFs (z. B. Preview/Evince/Okular/Acrobat) sauber warten.
    if sys.platform.startswith("linux") or sys.platform == "darwin":
        open_procs = get_locking_processes(source)
        if open_procs:
            return RenameResult(
                outcome="locked",
                source=source,
                target=target,
                message=format_lock_message(open_procs, lang=lang),
                blocking_processes=open_procs,
            )

    try:
        if case_only:
            tmp = source.with_name(f".__rp_tmp_{uuid.uuid4().hex[:8]}_{source.name}")
            while os.path.lexists(win_io_path(tmp)):
                tmp = source.with_name(f".__rp_tmp_{uuid.uuid4().hex[:8]}_{source.name}")
            tmp_io = win_io_path(tmp)
            os.rename(src_io, tmp_io)
            try:
                os.rename(tmp_io, tgt_io)
            except Exception:
                try:
                    os.rename(tmp_io, src_io)
                except Exception:
                    pass
                raise
        else:
            _atomic_rename_no_overwrite(source, target)

        return RenameResult(
            outcome="renamed",
            source=source,
            target=target,
            message="Renamed successfully." if en else "Erfolgreich umbenannt.",
        )
    except FileExistsError:
        return RenameResult(
            outcome="collision",
            source=source,
            target=target,
            message=(
                f"Target file already exists: {target.name}"
                if en
                else f"Zieldatei existiert bereits: {target.name}"
            ),
        )
    except PermissionError:
        procs = get_locking_processes(source)
        return RenameResult(
            outcome="locked",
            source=source,
            target=target,
            message=format_lock_message(procs, lang=lang),
            blocking_processes=procs,
        )
    except OSError as exc:
        if getattr(exc, "winerror", None) in _LOCK_WINERRORS:
            procs = get_locking_processes(source)
            return RenameResult(
                outcome="locked",
                source=source,
                target=target,
                message=format_lock_message(procs, lang=lang),
                blocking_processes=procs,
            )
        return RenameResult(
            outcome="error",
            source=source,
            target=target,
            message=(f"Rename failed: {exc}" if en else f"Fehler beim Umbenennen: {exc}"),
        )


def format_lock_message(procs: list[str], *, lang: str = "de") -> str:
    en = _is_en(lang)
    if procs:
        app_list = ", ".join(procs[:2])
        if en:
            return f"PDF is still open ({app_list}) – please close it. It will be renamed automatically."
        return f"PDF ist noch geöffnet ({app_list}) – bitte schließen. Wird automatisch umbenannt."
    if en:
        return "PDF is still open – please close it. It will be renamed automatically once closed."
    return "PDF ist noch geöffnet – bitte schließen. Wird nach dem Schließen automatisch umbenannt."


# Abwärtskompatibler Alias
_format_lock_message = format_lock_message
