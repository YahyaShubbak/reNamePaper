"""Sicheres Umbenennen auf Windows, Linux und macOS inkl. Lock-Erkennung (Restart Manager / /proc / lsof)."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
import errno
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import uuid

from .applog import describe_error, log
from .errors import LocalizedText, UserError, user_message

if sys.platform == "win32":
    from ctypes import wintypes

ERROR_MORE_DATA = 234
CCH_RM_MAX_APP_NAME = 255
CCH_RM_MAX_SVC_NAME = 63
CCH_RM_SESSION_KEY = 32

# Eigene Hilfsprozesse (PDF-Leser): Sie zählen nicht als fremdes Programm, das eine Datei geöffnet hat
OWN_HELPER_PIDS: set[int] = set()

# Windows-Fehlercodes für gesperrte / geöffnete Dateien
_SHARING_WINERRORS: set[int] = {32, 33}  # SHARING_VIOLATION, LOCK_VIOLATION: sicher noch geöffnet
_LOCK_WINERRORS: set[int] = {5, *_SHARING_WINERRORS}  # zusätzlich ACCESS_DENIED: geöffnet oder fehlende Rechte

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


def _scan_linux_open_files(paths: list[Path], proc_root: Path = Path("/proc")) -> dict[Path, list[str]]:
    """Ermittelt über /proc/<pid>/fd in einem Durchlauf, welche Nutzerprozesse die Dateien geöffnet haben."""
    found: dict[Path, list[str]] = {path: [] for path in paths}
    targets: dict[str, list[Path]] = {}
    for path in found:
        try:
            targets.setdefault(os.path.realpath(str(path)), []).append(path)
        except OSError:
            continue
    names = {os.path.basename(target) for target in targets}
    own_pids = {str(pid) for pid in (os.getpid(), *OWN_HELPER_PIDS)}

    try:
        entries = list(os.scandir(proc_root))
    except OSError:
        return found

    for entry in entries:
        pid = entry.name
        if not pid.isdigit() or pid in own_pids:
            continue
        try:
            fds = list(os.scandir(Path(entry.path) / "fd"))
        except OSError:
            continue

        opened: set[str] = set()
        for fd_entry in fds:
            try:
                link_target = os.readlink(fd_entry.path)
            except OSError:
                continue
            # Gelöschte Suffixe (" (deleted)") ignorieren, nur aktive Pfade vergleichen. Der Kernel liefert
            # aufgelöste Pfade; realpath nur bei gleichem Dateinamen, sonst dauert jede Prüfung zu lange.
            if link_target in targets:
                opened.add(link_target)
            elif os.path.basename(link_target) in names:
                resolved = os.path.realpath(link_target)
                if resolved in targets:
                    opened.add(resolved)
        if not opened:
            continue

        try:
            proc_name = (Path(entry.path) / "comm").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            proc_name = f"PID {pid}"
        if not proc_name or proc_name.lower() in _IGNORED_LINUX_PROCS:
            continue
        for target in opened:
            for path in targets[target]:
                if proc_name not in found[path]:
                    found[path].append(proc_name)

    return found


def _get_linux_locking_processes(path: Path, proc_root: Path = Path("/proc")) -> list[str]:
    """Ermittelt unter Linux, welche Nutzerprozesse eine PDF aktuell geöffnet haben."""
    return _scan_linux_open_files([path], proc_root)[path]


def _parse_macos_lsof_output(output: str, *, own_pid: int | None = None) -> list[str]:
    """Parst die maschinenlesbare Ausgabe von `lsof -F pc -- <path>` und filtert macOS-Indexer."""
    if not output:
        return []
    own_pids = {os.getpid() if own_pid is None else own_pid, *OWN_HELPER_PIDS}
    found: list[str] = []
    cur_pid: int | None = None
    for raw_line in output.splitlines():
        if not raw_line:
            continue
        tag, val = raw_line[0], raw_line[1:]
        if tag == "p":
            cur_pid = int(val) if val.isdigit() else None
        elif tag == "c":
            if cur_pid in own_pids:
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


def get_locking_processes_many(paths: list[Path]) -> dict[Path, list[str]]:
    """Wie get_locking_processes() für viele Dateien; unter Linux kostet das nur einen Durchlauf."""
    if sys.platform.startswith("linux"):
        return _scan_linux_open_files(paths)
    return {path: get_locking_processes(path) for path in paths}


@dataclass
class RenameResult:
    # "renamed" | "unchanged" | "locked" | "collision" | "missing" | "unreachable" | "error"
    outcome: str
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
    raise UserError(
        de=f"Für {target.name} wurde kein freier Dateiname gefunden.", en=f"No free file name was found for {target.name}."
    )


_RENAME_UNSUPPORTED = (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP)


def _rename_exclusive(source: Path, target: Path) -> bool:
    """Atomares Umbenennen, das ein vorhandenes Ziel nie ersetzt. False, wenn System oder Laufwerk es nicht kann."""
    src, dst = os.fsencode(source), os.fsencode(target)
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform == "darwin":
            func = libc.renamex_np
            func.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
            args: tuple[object, ...] = (src, dst, 4)  # RENAME_EXCL
        else:
            func = libc.renameat2
            func.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            args = (-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    except (OSError, AttributeError):
        return False
    if func(*args) == 0:
        return True
    err = ctypes.get_errno()
    if err in _RENAME_UNSUPPORTED:
        return False
    raise OSError(err, os.strerror(err), str(source), None, str(target))


def _atomic_rename_no_overwrite(source: Path, target: Path) -> None:
    """Benennt source -> target um, ohne auf POSIX bestehende Dateien/Symlinks still zu ueberschreiben."""
    if sys.platform == "win32":
        # Windows os.rename schlaegt bei existierendem Ziel mit FileExistsError fehl (kein Ueberschreiben)
        os.rename(win_io_path(source), win_io_path(target))
        return

    # Auf POSIX (Linux/macOS) ueberschreibt os.rename still bestehende Dateien
    if _rename_exclusive(source, target):
        return

    # Ersatz fuer Laufwerke ohne diese Funktion: os.link schlaegt atomar mit FileExistsError fehl
    try:
        if source.is_symlink():
            # os.link wuerde dem Symlink folgen und einen zweiten Namen fuer das Original anlegen
            raise OSError(errno.EOPNOTSUPP, "symlink")
        os.link(source, target)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno in (errno.EXDEV, errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS, errno.EMLINK, errno.EACCES):
            # Weder exklusives Umbenennen noch Hardlinks (manche Netzlaufwerke): nur noch Prüfen und Umbenennen möglich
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
    try:
        if not io_path.exists():
            return False, []
    except OSError:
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
    lang_key = "en" if _is_en(lang) else "de"
    src_io = win_io_path(source)
    tgt_io = win_io_path(target)

    try:
        source_info = os.stat(src_io)
    except (FileNotFoundError, NotADirectoryError):
        return RenameResult(
            outcome="missing",
            source=source,
            target=target,
            message=LocalizedText(
                lang_key,
                de="Quelldatei wurde nicht gefunden (evtl. verschoben oder gelöscht).",
                en="Source file was not found (it may have been moved or deleted).",
            ),
        )
    except OSError as exc:
        # Ordner ohne Zugriffsrecht oder getrenntes Netzlaufwerk: Das darf die übrigen Dateien nicht aufhalten
        log.warning("Umbenennen nicht möglich: %s", describe_error(exc))
        return RenameResult(
            outcome="unreachable",
            source=source,
            target=target,
            message=LocalizedText(lang_key, de=user_message(exc, "de"), en=user_message(exc, "en")),
        )

    if not stat.S_ISREG(source_info.st_mode):
        return RenameResult(
            outcome="error",
            source=source,
            target=target,
            message=LocalizedText(
                lang_key,
                de="Quelle ist keine reguläre Datei.",
                en="Source is not a regular file.",
            ),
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
            message=LocalizedText(
                lang_key,
                de=f"Ungültiger Ziel-PDF-Dateiname: {target.name}",
                en=f"Invalid target PDF filename: {target.name}",
            ),
        )

    same_parent = _norm_dir_key(source.parent) == _norm_dir_key(target.parent)
    if not same_parent:
        return RenameResult(
            outcome="error",
            source=source,
            target=target,
            message=LocalizedText(
                lang_key,
                de="Sicherheitsabbruch: Zielpfad liegt außerhalb des Quellordners.",
                en="Security abort: target path is outside the source folder.",
            ),
        )

    # Exakt identischer Name
    if _norm_dir_key(source) == _norm_dir_key(target) and source.name == target.name:
        return RenameResult(
            outcome="unchanged",
            source=source,
            target=target,
            message=LocalizedText(
                lang_key,
                de="Dateiname entspricht bereits dem Zielnamen.",
                en="Filename already matches the target name.",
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
            message=LocalizedText(
                lang_key,
                de=f"Zieldatei existiert bereits: {target.name}",
                en=f"Target file already exists: {target.name}",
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
            message=LocalizedText(lang_key, de="Erfolgreich umbenannt.", en="Renamed successfully."),
        )
    except FileExistsError:
        return RenameResult(
            outcome="collision",
            source=source,
            target=target,
            message=LocalizedText(
                lang_key,
                de=f"Zieldatei existiert bereits: {target.name}",
                en=f"Target file already exists: {target.name}",
            ),
        )
    except OSError as exc:
        winerror = getattr(exc, "winerror", None)
        denied = isinstance(exc, PermissionError) or exc.errno == errno.EROFS
        procs = get_locking_processes(source) if denied or winerror in _LOCK_WINERRORS else []
        # "Zugriff verweigert" (EACCES, WinError 5) heißt ohne blockierendes Programm: fehlende Rechte, nicht "geöffnet"
        if procs or winerror in _SHARING_WINERRORS:
            return RenameResult(
                outcome="locked",
                source=source,
                target=target,
                message=format_lock_message(procs, lang=lang),
                blocking_processes=procs,
            )
        log.warning("Umbenennen fehlgeschlagen: %s", describe_error(exc))
        if denied:
            message = format_denied_message(source, lang=lang)
        else:
            message = LocalizedText(lang_key, de=f"Fehler beim Umbenennen: {exc}", en=f"Rename failed: {exc}")
        return RenameResult(outcome="error", source=source, target=target, message=message)


def format_denied_message(source: Path, *, lang: str = "de") -> str:
    """Meldung für fehlende Rechte (schreibgeschützter Ordner oder geschützte Datei)."""
    lang_key = "en" if _is_en(lang) else "de"
    folder = source.parent.name or str(source.parent)
    if not os.access(win_io_path(source.parent), os.W_OK):
        return LocalizedText(
            lang_key,
            de=f"Keine Schreibrechte im Ordner „{folder}“. Die Datei wurde nicht umbenannt.",
            en=f"No write permission in folder “{folder}”. The file was not renamed.",
        )
    return LocalizedText(
        lang_key,
        de="Zugriff verweigert: Die Datei ist geschützt oder auf einem anderen Rechner geöffnet. Sie wurde nicht umbenannt.",
        en="Access denied: the file is protected or open on another computer. It was not renamed.",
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
