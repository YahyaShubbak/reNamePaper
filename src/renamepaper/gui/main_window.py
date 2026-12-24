"""Hauptfenster für RenamePaper: Drag & Drop, Vorschau-Tabelle, Kontextmenü, Lock-Warteschlange, Undo & DE/EN-Sprachumschalter."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
import ctypes
from functools import lru_cache
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time

from PySide6.QtCore import QFile, QMimeData, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QFont,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, pdf_reader
from ..applog import describe_error, log
from ..cancellation import cancellable
from ..config import ConfigStore
from ..errors import LocalizedText, UserError, user_message
from ..extractor import copy_main_metadata_to_si, extract_paper_metadata
from ..file_lock import (
    format_lock_message,
    is_file_locked,
    get_locking_processes_many,
    suggest_unique_target,
    try_rename_pdf,
    win_io_path,
)
from ..formatter import build_filename, format_pattern_summary, sanitize_filename
from ..i18n import (
    format_metadata_warnings,
    format_review_hints,
    localize_source,
    make_flag_icon,
    norm_lang,
    status_label,
    tr,
)
from ..journals import abbreviate_journal
from ..local_llm import (
    LocalTitleLLM,
    get_model_spec,
    infer_model_short_name,
    is_model_ready,
    is_runtime_ready,
    normalize_model_key,
    ram_shortage,
    runtime_ready_if_known,
)
from ..models import AppSettings, DocumentType, PaperItem, PaperMetadata, RenameStatus
from ..resources import SystemResources
from ..title_shortener import summarize_title_detailed
from .background import run_in_background, wait_for_background
from .edit_dialog import EditPaperDialog
from .scheduler import AnalysisScheduler
from .settings_dialog import SettingsDialog, shutdown_downloads
from .styles import (
    apply_window_titlebar_theme,
    get_app_stylesheet,
    get_theme_palette,
    load_app_icon,
    normalize_theme,
)


_CLOSE_TIMEOUT_SEC = 30.0  # reicht für laufende Online-Abfragen (8 s je Adresse eines Dienstes)

COL_CHECK = 0
COL_STATUS = 1
COL_ORIGINAL = 2
COL_TARGET = 3
COL_INFO = 4


_SKIP_SCAN_DIRS: set[str] = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".pytest_cache",
    "__MACOSX",
}


def _force_exit() -> None:
    os._exit(0)


_SHELL_IDLIST_MIME = 'application/x-qt-windows-mime;value="Shell IDList Array"'
_FILENAMEW_MIME = 'application/x-qt-windows-mime;value="FileNameW"'
_WIN_SHELL32 = None


def _get_win_shell32():
    """Lädt shell32-Funktionen einmalig mit 64-bit-sicheren Signaturen für lange Windows-Pfade (> 260 Zeichen)."""
    global _WIN_SHELL32
    if _WIN_SHELL32 is None and sys.platform == "win32":
        shell32 = ctypes.windll.shell32
        shell32.ILCombine.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        shell32.ILCombine.restype = ctypes.c_void_p
        shell32.ILFree.argtypes = [ctypes.c_void_p]
        shell32.ILFree.restype = None
        shell32.SHGetPathFromIDListEx.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_uint,
            ctypes.c_uint,
        ]
        shell32.SHGetPathFromIDListEx.restype = ctypes.c_int
        shell32.SHParseDisplayName.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        shell32.SHParseDisplayName.restype = ctypes.c_long
        shell32.SHOpenFolderAndSelectItems.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_ulong,
        ]
        shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
        _WIN_SHELL32 = shell32
    return _WIN_SHELL32


def _win_strip_extended_prefix(path: Path | str) -> str:
    """Entfernt ggf. vorhandene \\\\?\\-Präfixe und normalisiert Windows-Pfade für Explorer/Shell-API."""
    s = os.path.abspath(str(path))
    if s.startswith("\\\\?\\UNC\\"):
        s = "\\\\" + s[8:]
    elif s.startswith("\\\\?\\"):
        s = s[4:]
    return os.path.normpath(s)


def _win_reveal_file(path: Path) -> bool:
    """Öffnet den Zielordner im Windows Explorer und markiert die Datei per Shell-API (sicher bei Leerzeichen/Kommas)."""
    if sys.platform != "win32":
        return False
    shell32 = _get_win_shell32()
    if shell32 is None:
        return False
    norm = _win_strip_extended_prefix(path)
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    ole32.CoInitializeEx.restype = ctypes.c_long
    hr_co = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    pidl = ctypes.c_void_p()
    try:
        hr_parse = shell32.SHParseDisplayName(norm, None, ctypes.byref(pidl), 0, None)
        if hr_parse != 0 or not pidl.value:
            return False
        hr_open = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
        return hr_open >= 0
    except Exception:
        return False
    finally:
        if pidl.value:
            shell32.ILFree(pidl)
        if hr_co in (0, 1):
            ole32.CoUninitialize()


def _parse_windows_shell_idlist_bytes(raw: bytes) -> list[str]:
    """Löst eine Windows CIDA ('Shell IDList Array') Binärstruktur in vollständige Pfade auf (auch > MAX_PATH)."""
    if sys.platform != "win32" or not raw or len(raw) < 12:
        return []
    try:
        cidl = struct.unpack_from("<I", raw, 0)[0]
        if cidl == 0 or cidl > 50000:
            return []
        header_end = 4 * (cidl + 2)
        if len(raw) < header_end:
            return []
        offsets = struct.unpack_from(f"<{cidl + 1}I", raw, 4)
        if any(off < header_end or off >= len(raw) for off in offsets):
            return []

        shell32 = _get_win_shell32()
        if shell32 is None:
            return []

        buf = ctypes.create_string_buffer(raw, len(raw))
        base_addr = ctypes.addressof(buf)
        parent_pidl = ctypes.c_void_p(base_addr + offsets[0])

        paths: list[str] = []
        out_buf = ctypes.create_unicode_buffer(4096)
        for idx in range(1, cidl + 1):
            child_pidl = ctypes.c_void_p(base_addr + offsets[idx])
            full_pidl = shell32.ILCombine(parent_pidl, child_pidl)
            if not full_pidl:
                continue
            try:
                ok = shell32.SHGetPathFromIDListEx(full_pidl, out_buf, len(out_buf), 0)
                if ok and out_buf.value:
                    paths.append(out_buf.value)
            finally:
                shell32.ILFree(full_pidl)
        return paths
    except Exception:
        return []


def _extract_dropped_paths(mime_data: QMimeData | None) -> list[str]:
    """Extrahiert alle lokalen Pfade aus einem Drop-Event (inkl. Windows-Fallback für Pfade > 260 Zeichen)."""
    if mime_data is None:
        return []

    paths: list[str] = []
    seen: set[str] = set()

    def _add(p: str) -> None:
        cleaned = (p or "").strip()
        if not cleaned:
            return
        key = os.path.normcase(cleaned)
        if key not in seen:
            seen.add(key)
            paths.append(cleaned)

    if mime_data.hasUrls():
        for url in mime_data.urls():
            if url.isLocalFile():
                _add(url.toLocalFile())

    if sys.platform == "win32":
        # Qt6 kann bei Windows-Drag&Drop mit Pfaden > MAX_PATH (260 Zeichen) urls() leer oder unvollständig lassen.
        # Shell IDList Array (CIDA) enthält immer alle Elemente inkl. beliebig langer Pfade.
        if mime_data.hasFormat(_SHELL_IDLIST_MIME):
            raw = bytes(mime_data.data(_SHELL_IDLIST_MIME))
            if len(raw) >= 4:
                cidl = struct.unpack_from("<I", raw, 0)[0]
                if not paths or (0 < cidl <= 50000 and cidl > len(paths)):
                    for sp in _parse_windows_shell_idlist_bytes(raw):
                        _add(sp)
        if not paths and mime_data.hasFormat(_FILENAMEW_MIME):
            raw_fw = bytes(mime_data.data(_FILENAMEW_MIME))
            if raw_fw:
                decoded = raw_fw.decode("utf-16-le", errors="ignore").split("\x00", 1)[0]
                _add(decoded)

    return paths


def _win_io_path(p: Path) -> Path:
    """Ergänzt unter Windows bei Pfaden >= 255 Zeichen bei Bedarf den \\\\?\\-Prefix."""
    return win_io_path(p)


def _path_exists_safe(p: Path) -> bool:
    try:
        if p.exists():
            return True
    except OSError:
        pass
    wp = _win_io_path(p)
    if wp != p:
        try:
            return wp.exists()
        except OSError:
            return False
    return False


def _delete_pdf_from_disk(path: Path, *, permanent: bool = False, lang: str = "de") -> tuple[str, str]:
    """Verschiebt eine PDF in den Papierkorb; nur mit `permanent` wird sie endgültig gelöscht.

    Rückgabe: ("deleted" | "no_trash" | "error", Meldung).
    """
    if path.suffix.lower() != ".pdf":
        return "error", tr(lang, "del_err_not_pdf")
    io_p = path if _path_exists_safe(path) else _win_io_path(path)
    try:
        # lstat: Auch ein Symlink, dessen Ziel fehlt, liegt noch im Ordner
        mode = os.lstat(io_p).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return "deleted", ""
    except OSError as exc:
        return "error", user_message(exc, lang)
    try:
        if not stat.S_ISLNK(mode) and not stat.S_ISREG(mode) or io_p.is_dir():
            return "error", tr(lang, "del_err_not_pdf")
        if permanent:
            io_p.unlink()
            return "deleted", ""
    except OSError as exc:
        return "error", user_message(exc, lang)

    trash_arg = _win_strip_extended_prefix(path) if sys.platform == "win32" else str(path)
    try:
        if QFile.moveToTrash(trash_arg) and not os.path.lexists(io_p):
            return "deleted", ""
    except Exception as exc:
        log.warning("Papierkorb nicht verfügbar: %s", describe_error(exc))
    # Fehlende Rechte oder eine geöffnete Datei behebt auch endgültiges Löschen nicht
    if sys.platform == "win32":
        locked, procs = is_file_locked(path)
        if locked:
            return "error", format_lock_message(procs, lang=lang) if procs else tr(lang, "del_err_denied")
    elif not os.access(path.parent, os.W_OK):
        return "error", tr(lang, "del_err_denied")
    return "no_trash", ""


@lru_cache(maxsize=20_000)
def _path_key(path: str) -> str:
    """Vergleichbare Form eines Pfads. Gemerkt, weil das Auflösen bei großen Listen sonst zehntausendfach anfällt."""
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except OSError:
        return os.path.normcase(path)


def _is_valid_pdf_filename(name: str) -> bool:
    """Prüft auf echte PDF-Dateinamen und ignoriert macOS-AppleDouble-Metadaten (._*.pdf)."""
    return bool(name) and name.lower().endswith(".pdf") and not name.startswith("._")


def _may_contain_pdf(raw_paths: list[str]) -> bool:
    """Vorprüfung beim Ziehen: PDF-Datei oder Ordner. Ordner werden erst nach dem Ablegen durchsucht."""
    for rp in raw_paths:
        name = Path(rp).name
        if _is_valid_pdf_filename(name) or (name not in _SKIP_SCAN_DIRS and _is_dir_safe(Path(rp))):
            return True
    return False


def _is_dir_safe(path: Path) -> bool:
    try:
        return path.is_dir() or _win_io_path(path).is_dir()
    except OSError:
        return False


def _probe_locked_files(paths: dict[str, Path]) -> dict[str, list[str] | None]:
    """Prüft vorgemerkte Dateien: Programme, die sie geöffnet haben, oder None bei nicht erreichbarem Ordner."""
    reachable = {item_id: path for item_id, path in paths.items() if _path_exists_safe(path.parent)}
    blocking = get_locking_processes_many(list(reachable.values()))
    return {item_id: blocking[path] if item_id in reachable else None for item_id, path in paths.items()}


def _scan_dropped_paths(
    raw_paths: list[str], cancelled: threading.Event | None = None
) -> tuple[list[Path], list[Path], int]:
    """Trennt abgelegte PDFs in oberste Ebene und Unterordner (ohne Symlink-Schleifen).

    Rückgabe: (top_level_pdfs, subfolder_pdfs, subfolder_dir_count)
    """
    top_pdfs: list[Path] = []
    sub_pdfs: list[Path] = []
    sub_dirs_with_pdfs: set[str] = set()
    seen: set[str] = set()

    for rp in raw_paths:
        p = Path(rp)
        io_p = p if _path_exists_safe(p) else None
        if io_p is None:
            continue
        try:
            check_p = p if p.exists() else _win_io_path(p)
            is_f = check_p.is_file()
            is_d = check_p.is_dir()
        except OSError:
            continue
        if is_f and _is_valid_pdf_filename(p.name):
            try:
                key = os.path.normcase(str(p.resolve()))
            except OSError:
                key = os.path.normcase(os.path.abspath(str(p)))
            if key not in seen:
                seen.add(key)
                top_pdfs.append(p)
        elif is_d:
            if p.name in _SKIP_SCAN_DIRS:
                continue
            base_resolved = os.path.normcase(_win_strip_extended_prefix(p))
            for root, dirs, files in os.walk(check_p, followlinks=False):
                if cancelled is not None and cancelled.is_set():
                    return [], [], 0
                dirs[:] = sorted(d for d in dirs if d not in _SKIP_SCAN_DIRS and not d.startswith("."))
                clean_root = Path(_win_strip_extended_prefix(root)) if sys.platform == "win32" else Path(root)
                root_key = os.path.normcase(str(clean_root))
                is_top = root_key == base_resolved
                for fname in sorted(files):
                    if not _is_valid_pdf_filename(fname):
                        continue
                    fpath = clean_root / fname
                    key = os.path.normcase(str(fpath))
                    if key in seen:
                        continue
                    seen.add(key)
                    if is_top:
                        top_pdfs.append(fpath)
                    else:
                        sub_pdfs.append(fpath)
                        sub_dirs_with_pdfs.add(root_key)

    return top_pdfs, sub_pdfs, len(sub_dirs_with_pdfs)


class DropZoneWidget(QFrame):
    """Interaktive Drag-&-Drop-Fläche für PDF-Dateien."""

    files_dropped = Signal(list)
    clicked = Signal()

    def __init__(self, lang: str = "de", theme: str = "light", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._drag_accepted = False
        self._idle_style = ""
        self._active_style = ""
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(74)
        self.setMaximumHeight(86)

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(2)

        self.title_lbl = QLabel()
        self.title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.sub_lbl = QLabel()
        self.sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout.addWidget(self.title_lbl)
        layout.addWidget(self.sub_lbl)
        self.set_theme(theme)
        self.set_language(lang)

    def set_theme(self, theme: str) -> None:
        p = get_theme_palette(theme)
        self._idle_style = (
            "DropZoneWidget {"
            f"  background-color: {p['drop_bg']};"
            f"  border: 1.5px dashed {p['border_strong']};"
            "  border-radius: 4px;"
            "}"
            "DropZoneWidget:hover {"
            f"  background-color: {p['drop_hover_bg']};"
            f"  border-color: {p['accent']};"
            "}"
        )
        self._active_style = (
            "DropZoneWidget {"
            f"  background-color: {p['drop_active_bg']};"
            f"  border: 1.5px dashed {p['accent']};"
            "  border-radius: 4px;"
            "}"
        )
        self.setStyleSheet(self._active_style if self._drag_accepted else self._idle_style)
        self.title_lbl.setStyleSheet(
            f"font-size: 14px; font-weight: 600; color: {p['text_body']}; background: transparent; border: none;"
        )
        self.sub_lbl.setStyleSheet(
            f"font-size: 12px; color: {p['text_muted']}; background: transparent; border: none;"
        )

    def set_language(self, lang: str) -> None:
        self._lang = lang
        self.title_lbl.setText(tr(lang, "drop_title"))
        self.set_status("")

    def set_status(self, text: str) -> None:
        """Zeigt einen Zwischenstand anstelle des Hinweistexts ("" stellt ihn wieder her)."""
        self.sub_lbl.setText(text or tr(self._lang, "drop_sub"))

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        paths = _extract_dropped_paths(event.mimeData())
        self._drag_accepted = _may_contain_pdf(paths)
        if self._drag_accepted:
            self.setStyleSheet(self._active_style)
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self._drag_accepted:
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._drag_accepted = False
        self.setStyleSheet(self._idle_style)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._drag_accepted = False
        self.setStyleSheet(self._idle_style)
        paths = _extract_dropped_paths(event.mimeData())
        if _may_contain_pdf(paths):
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
            return
        event.ignore()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class MainWindow(QMainWindow):
    """Hauptfenster von RenamePaper."""

    # Das Fenster schließt endgültig; danach nimmt es keine Dateien mehr an
    closing = Signal()

    def __init__(
        self,
        config_store: ConfigStore | None = None,
        initial_files: list[str] | None = None,
    ) -> None:
        super().__init__()
        self.config_store = config_store or ConfigStore()
        self.settings: AppSettings = self.config_store.load_settings()
        self.settings.language = norm_lang(self.settings.language)
        self.settings.theme = normalize_theme(self.settings.theme)
        self.custom_journals: dict[str, str] = self.config_store.load_custom_journals()

        self.items: list[PaperItem] = []
        self._row_by_id: dict[str, int] = {}
        # Fasst die Aktualisierung von Zählern und Knöpfen zusammen, wenn viele Ergebnisse kurz nacheinander eintreffen
        self._summary_timer = QTimer(self)
        self._summary_timer.setSingleShot(True)
        self._summary_timer.setInterval(100)
        self._summary_timer.timeout.connect(self._update_summary_and_buttons)
        self.undo_stack: list[list[tuple[Path, Path]]] = []
        self._table_updating = False
        self._drag_accepted = False
        self._closing_event = threading.Event()
        self._save_failure_shown = False
        self._summary_paused = False
        self._runtime_check_running = False
        self._last_sched_state: tuple[int, int, int, str, SystemResources | None, bool] = (0, 0, 0, "fast", None, False)

        # Adaptiver zweistufiger Analyse-Scheduler (Fast Lane + AI Lane + RAM/CPU-Steuerung + Idle-Unload)
        self.scheduler = AnalysisScheduler(self.config_store, parent=self)
        self.scheduler.item_fast_preview.connect(self._on_fast_preview)
        self.scheduler.item_finished.connect(self._on_analysis_finished)
        self.scheduler.item_failed.connect(self._on_analysis_failed)
        self.scheduler.progress_changed.connect(self._on_scheduler_progress)

        self.resize(980, 620)
        self.setMinimumSize(780, 460)
        self.setAcceptDrops(True)
        self.setWindowIcon(load_app_icon())

        self._apply_global_style()
        self._build_ui()
        self._apply_language()
        self._setup_shortcuts()

        # Timer zum automatischen Nachführen gesperrter/geöffneter PDFs
        self.lock_timer = QTimer(self)
        self.lock_timer.setInterval(self.settings.retry_interval_ms)
        self.lock_timer.timeout.connect(self._poll_pending_locks)
        self._lock_probe_running = False
        # Einstellungen laufender Hintergrundaktionen: „Online aus“ muss auch für sie sofort gelten
        self._background_settings: list[AppSettings] = []
        self._scans_running = 0
        if self.settings.always_on_top:
            self.ontop_cb.setChecked(True)

        self._restore_pending_renames()

        if self.config_store.damaged_files:
            QTimer.singleShot(0, self, self._report_damaged_config)

        if initial_files:
            paths_copy = list(initial_files)
            QTimer.singleShot(0, lambda: self.handle_dropped_paths(paths_copy))

    @property
    def lang(self) -> str:
        return norm_lang(self.settings.language)

    def _report_damaged_config(self) -> None:
        names = "\n".join(f"• {name} → {backup or '–'}" for name, backup in self.config_store.damaged_files.items())
        QMessageBox.warning(
            self,
            self._t("config_damaged_title"),
            self._t("config_damaged_body", names=names, folder=self.config_store.config_dir),
        )

    def _t(self, key: str, **kwargs) -> str:
        return tr(self.lang, key, **kwargs)

    def _localized(self, key: str) -> LocalizedText:
        return LocalizedText(self.lang, de=tr("de", key), en=tr("en", key))

    def _save(self, action: Callable[[], bool | None]) -> None:
        """Führt eine Speicheraktion aus. Scheitert sie (z. B. Datenträger voll), läuft die App weiter.

        Der Hinweis erscheint nur einmal, bis das Speichern wieder klappt. Liefert die Aktion False, gab es nichts zu
        speichern.
        """
        try:
            wrote = action() is not False
        except OSError as exc:
            log.error("Speichern fehlgeschlagen: %s", describe_error(exc))
            if not self._save_failure_shown and not self._closing_event.is_set():
                self._save_failure_shown = True
                message = self._t(
                    "save_err_body", folder=self.config_store.config_dir, reason=user_message(exc, self.lang)
                )
                QTimer.singleShot(0, self, lambda: QMessageBox.warning(self, self._t("save_err_title"), message))
        else:
            if wrote:
                self._save_failure_shown = False

    def _apply_global_style(self) -> None:
        theme = normalize_theme(self.settings.theme)
        self.settings.theme = theme
        css = get_app_stylesheet(theme)
        self.setStyleSheet(css)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(css)
        apply_window_titlebar_theme(self, theme)
        if hasattr(self, "drop_zone"):
            self.drop_zone.set_theme(theme)
        if hasattr(self, "llm_badge_btn"):
            self._update_llm_badge()
        if hasattr(self, "table") and self.items:
            for row, item in enumerate(self.items):
                self._populate_row(row, item)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_window_titlebar_theme(self, self.settings.theme)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # --- Kopfzeile ---
        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        app_lbl = QLabel("ReNamePaper")
        app_lbl.setObjectName("appTitle")
        self.fmt_lbl = QLabel()
        self.fmt_lbl.setObjectName("mutedSmall")
        title_col.addWidget(app_lbl)
        title_col.addWidget(self.fmt_lbl)
        top_bar.addLayout(title_col, 1)

        # Kompakte rahmenlose Flagge direkt neben Online DOI
        self.lang_btn = QPushButton()
        self.lang_btn.setObjectName("flagBtn")
        self.lang_btn.setFlat(True)
        self.lang_btn.setFixedSize(22, 18)
        self.lang_btn.setIconSize(QSize(18, 12))
        self.lang_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lang_btn.clicked.connect(self._on_toggle_language)
        top_bar.addWidget(self.lang_btn)

        self.online_cb = QCheckBox()
        self.online_cb.setChecked(self.settings.online_doi_lookup)
        self.online_cb.toggled.connect(self._on_online_toggled)
        top_bar.addWidget(self.online_cb)

        self.ontop_cb = QCheckBox()
        self.ontop_cb.toggled.connect(self._on_always_on_top_toggled)
        top_bar.addWidget(self.ontop_cb)

        self.llm_badge_btn = QPushButton()
        self.llm_badge_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.llm_badge_btn.clicked.connect(self._open_settings)
        top_bar.addWidget(self.llm_badge_btn)

        self.settings_btn = QPushButton()
        self.settings_btn.clicked.connect(self._open_settings)
        top_bar.addWidget(self.settings_btn)

        root.addLayout(top_bar)

        # --- Drag & Drop Zone ---
        self.drop_zone = DropZoneWidget(lang=self.lang, theme=self.settings.theme)
        self.drop_zone.files_dropped.connect(self.handle_dropped_paths)
        self.drop_zone.clicked.connect(self._open_file_dialog)
        root.addWidget(self.drop_zone)

        # --- Adaptiver Analyse-Fortschritt & Steuerung (nur bei aktiver Analyse sichtbar) ---
        self.sched_bar = QFrame()
        self.sched_bar.setObjectName("schedBar")
        sb_root = QVBoxLayout(self.sched_bar)
        sb_root.setContentsMargins(10, 7, 10, 8)
        sb_root.setSpacing(6)

        sb_top = QHBoxLayout()
        sb_top.setSpacing(8)
        self.sched_status_lbl = QLabel()
        self.sched_status_lbl.setObjectName("schedStatus")
        self.sched_pause_btn = QPushButton()
        self.sched_pause_btn.setFixedHeight(24)
        self.sched_pause_btn.clicked.connect(self._on_pause_resume_clicked)
        self.sched_cancel_btn = QPushButton()
        self.sched_cancel_btn.setFixedHeight(24)
        self.sched_cancel_btn.clicked.connect(self._on_cancel_analysis_clicked)
        sb_top.addWidget(self.sched_status_lbl, 1)
        sb_top.addWidget(self.sched_pause_btn)
        sb_top.addWidget(self.sched_cancel_btn)
        sb_root.addLayout(sb_top)

        self.sched_progress = QProgressBar()
        self.sched_progress.setFixedHeight(7)
        self.sched_progress.setTextVisible(False)
        sb_root.addWidget(self.sched_progress)

        self.sched_bar.hide()
        root.addWidget(self.sched_bar)

        # --- Kontextuelles Banner für gesperrte PDFs ---
        self.lock_banner = QFrame()
        self.lock_banner.setObjectName("lockBanner")
        lb_layout = QHBoxLayout(self.lock_banner)
        lb_layout.setContentsMargins(12, 7, 10, 7)
        self.lock_banner_lbl = QLabel()
        self.lock_banner_lbl.setWordWrap(True)
        self.lock_banner_lbl.setObjectName("lockBannerLbl")
        self.retry_now_btn = QPushButton()
        self.retry_now_btn.setFixedHeight(26)
        self.retry_now_btn.clicked.connect(lambda: self._poll_pending_locks())
        lb_layout.addWidget(self.lock_banner_lbl, 1)
        lb_layout.addWidget(self.retry_now_btn)
        self.lock_banner.hide()
        root.addWidget(self.lock_banner)

        # --- Hinweiszeile über der Tabelle ---
        table_hdr = QHBoxLayout()
        self.lbl_list = QLabel()
        self.lbl_list.setObjectName("sectionHeading")
        self.lbl_tip = QLabel()
        self.lbl_tip.setObjectName("mutedSmall")
        table_hdr.addWidget(self.lbl_list)
        table_hdr.addStretch(1)
        table_hdr.addWidget(self.lbl_tip)
        root.addLayout(table_hdr)

        # --- Vorschau-Tabelle ---
        self.table = QTableWidget(0, 5)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        self.table.itemChanged.connect(self._on_table_item_changed)

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(COL_CHECK, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(COL_CHECK, 34)
        for col, width in (
            (COL_STATUS, 112),
            (COL_ORIGINAL, 210),
            (COL_TARGET, 360),
            (COL_INFO, 220),
        ):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(col, width)
        hdr.setStretchLastSection(True)

        root.addWidget(self.table, 1)

        # --- Aktionsleiste unten ---
        bottom_bar = QHBoxLayout()
        bottom_bar.setSpacing(8)

        self.version_lbl = QLabel(f"v{__version__}")
        self.version_lbl.setObjectName("versionLabel")
        bottom_bar.addWidget(self.version_lbl)

        self.summary_lbl = QLabel()
        self.summary_lbl.setObjectName("subText")
        bottom_bar.addWidget(self.summary_lbl)
        bottom_bar.addStretch(1)

        self.clear_done_btn = QPushButton()
        self.clear_done_btn.clicked.connect(self._clear_done_items)
        bottom_bar.addWidget(self.clear_done_btn)

        self.clear_all_btn = QPushButton()
        self.clear_all_btn.clicked.connect(self._clear_all_items)
        bottom_bar.addWidget(self.clear_all_btn)

        self.undo_btn = QPushButton()
        self.undo_btn.setEnabled(False)
        self.undo_btn.clicked.connect(self._undo_last_batch)
        bottom_bar.addWidget(self.undo_btn)

        self.accept_all_btn = QPushButton()
        self.accept_all_btn.setObjectName("primaryBtn")
        self.accept_all_btn.setEnabled(False)
        self.accept_all_btn.clicked.connect(self._rename_all_selected)
        bottom_bar.addWidget(self.accept_all_btn)

        root.addLayout(bottom_bar)

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self.table, self._remove_selected_row)
        if sys.platform == "darwin":
            # Auf MacBooks sendet die Taste "Delete" (Rückschritt) Key_Backspace
            QShortcut(QKeySequence(Qt.Key.Key_Backspace), self.table, self._remove_selected_row)
        QShortcut(QKeySequence(Qt.Key.Key_F2), self.table, self._edit_selected_row)
        QShortcut(QKeySequence(Qt.Key.Key_Return), self.table, self._edit_selected_row)

    # --- Sprachumschaltung (DE <-> EN) ---

    def _on_toggle_language(self) -> None:
        self.settings.language = "en" if self.lang == "de" else "de"
        self._save(lambda: self.config_store.save_settings(self.settings))
        self._apply_language()

    def _apply_language(self) -> None:
        lang = self.lang
        self.setWindowTitle(self._t("window_title"))
        self.fmt_lbl.setText(format_pattern_summary(self.settings, lang))

        self.lang_btn.setIcon(make_flag_icon(lang))
        self.lang_btn.setToolTip(self._t("lang_btn_tip"))

        self.online_cb.setText(self._t("online_doi"))
        self.online_cb.setToolTip(self._t("online_doi_tip"))
        self.ontop_cb.setText(self._t("always_on_top"))
        self.settings_btn.setText(self._t("settings_btn"))

        self.drop_zone.set_language(lang)
        self.retry_now_btn.setText(self._t("check_now"))
        self.lbl_list.setText(self._t("preview_heading"))
        self.lbl_tip.setText(self._t("preview_tip"))

        self.table.setHorizontalHeaderLabels(
            [
                "",
                self._t("col_status"),
                self._t("col_original"),
                self._t("col_target"),
                self._t("col_info"),
            ]
        )

        self.clear_done_btn.setText(self._t("clear_done"))
        self.clear_all_btn.setText(self._t("clear_all"))
        self.undo_btn.setText(self._t("undo"))
        self.sched_cancel_btn.setText(self._t("btn_cancel_analysis"))
        self._refresh_scheduler_bar_labels()

        self._update_llm_badge()

        # Bestehende Tabellenzeilen in der neuen Sprache aktualisieren
        for row, item in enumerate(self.items):
            if isinstance(item.last_error, LocalizedText):
                item.last_error = item.last_error.in_lang(lang)
            if item.status == RenameStatus.ANALYZING:
                item.status_message = self._t("ai_queued_msg") if item.target_filename else self._t("analyzing_msg")
            elif item.status == RenameStatus.RENAMED:
                item.status_message = self._t("renamed_msg")
            elif item.status == RenameStatus.LOCKED_PENDING:
                item.status_message = format_lock_message(item.blocking_processes, lang=lang)
            elif item.status == RenameStatus.ERROR:
                if isinstance(item.status_message, LocalizedText):
                    item.status_message = item.status_message.in_lang(lang)
            else:
                # DB-Sitzplatzreservierungs-Suffix live zwischen _Sitzplatz (DE) und _Seat (EN) umschalten
                if (
                    item.metadata.doc_type == DocumentType.DOCUMENT
                    and not item.metadata.custom_filename
                    and "Sitzplatzreservierung" in item.metadata.source
                ):
                    old_sfx, new_sfx = ("_Sitzplatz", "_Seat") if lang == "en" else ("_Seat", "_Sitzplatz")
                    if item.metadata.title.endswith(old_sfx):
                        item.metadata.title = item.metadata.title[: -len(old_sfx)] + new_sfx
                        if item.metadata.full_title.endswith(old_sfx):
                            item.metadata.full_title = item.metadata.full_title[: -len(old_sfx)] + new_sfx
                        item.target_filename = (
                            build_filename(item.metadata, self.settings, parent_dir=item.current_path.parent)
                            or item.current_path.name
                        )
                self._recompute_item_status(item)
            self._populate_row(row, item)

        self._update_summary_and_buttons()

    # --- Fensterweites Drag & Drop ---

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        paths = _extract_dropped_paths(event.mimeData())
        self._drag_accepted = _may_contain_pdf(paths)
        if self._drag_accepted:
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self._drag_accepted:
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._drag_accepted = False
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._drag_accepted = False
        paths = _extract_dropped_paths(event.mimeData())
        if _may_contain_pdf(paths):
            self.handle_dropped_paths(paths)
            event.acceptProposedAction()
            return
        event.ignore()

    def open_from_other_instance(self, paths: list[str]) -> None:
        """Übernimmt Dateien eines zweiten Programmstarts und holt das Fenster nach vorn."""
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        if paths:
            # Nicht direkt: die Rückfrage zu Unterordnern würde den Empfang blockieren
            QTimer.singleShot(0, self, lambda: self.handle_dropped_paths(paths))

    def handle_dropped_paths(self, raw_paths: list[str]) -> None:
        """Verarbeitet abgelegte Dateien/Ordner und fragt bei Unterordnern gezielt nach."""
        if not any(_is_dir_safe(Path(rp)) for rp in raw_paths):
            self._load_scanned_pdfs(*_scan_dropped_paths(raw_paths))
            return
        # Ordner können groß sein oder auf langsamen Netzlaufwerken liegen
        self._scans_running += 1
        self.drop_zone.set_status(self._t("scan_running"))

        def finished() -> None:
            self._scans_running -= 1
            if not self._scans_running:
                self.drop_zone.set_status("")

        def done(result: tuple[list[Path], list[Path], int]) -> None:
            finished()
            if not result[0] and not result[1]:
                self.drop_zone.set_status(self._t("scan_no_pdfs"))
                QTimer.singleShot(4000, self, finished_hint)
            self._load_scanned_pdfs(*result)

        def finished_hint() -> None:
            if not self._scans_running:
                self.drop_zone.set_status("")

        run_in_background(
            self,
            lambda: _scan_dropped_paths(raw_paths, self._closing_event),
            done,
            lambda _exc: finished(),
        )

    def _load_scanned_pdfs(self, top_pdfs: list[Path], sub_pdfs: list[Path], sub_dir_count: int) -> None:
        if not top_pdfs and not sub_pdfs:
            return

        if not sub_pdfs:
            self.add_pdf_files(top_pdfs)
            return

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(self._t("subfolder_title"))
        if top_pdfs:
            total = len(top_pdfs) + len(sub_pdfs)
            box.setText(
                self._t("subfolder_body_both", top=len(top_pdfs), sub=len(sub_pdfs), dirs=sub_dir_count)
            )
            btn_all = box.addButton(self._t("subfolder_btn_all", n=total), QMessageBox.ButtonRole.AcceptRole)
            btn_top = box.addButton(self._t("subfolder_btn_top", n=len(top_pdfs)), QMessageBox.ButtonRole.ActionRole)
            btn_cancel = box.addButton(self._t("btn_cancel"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_all)
            box.exec()
            box.deleteLater()
            clicked = box.clickedButton()
            if clicked == btn_all:
                self.add_pdf_files(top_pdfs + sub_pdfs)
            elif clicked == btn_top:
                self.add_pdf_files(top_pdfs)
            elif clicked == btn_cancel:
                return
        else:
            box.setText(self._t("subfolder_body_only", sub=len(sub_pdfs), dirs=sub_dir_count))
            btn_sub = box.addButton(
                self._t("subfolder_btn_load_sub", n=len(sub_pdfs)), QMessageBox.ButtonRole.AcceptRole
            )
            box.addButton(self._t("btn_cancel"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_sub)
            box.exec()
            box.deleteLater()
            if box.clickedButton() == btn_sub:
                self.add_pdf_files(sub_pdfs)

    # --- Dateien hinzufügen & analysieren ---

    def _open_file_dialog(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            self._t("select_pdfs_title"),
            "",
            self._t("pdf_filter"),
        )
        if files:
            self.add_pdf_files([Path(f) for f in files])

    def add_pdf_files(self, paths: list[Path]) -> None:
        existing_keys: set[str] = set()
        for it in self.items:
            if _path_exists_safe(it.current_path):
                try:
                    existing_keys.add(os.path.normcase(str(it.current_path.resolve())))
                except OSError:
                    existing_keys.add(os.path.normcase(os.path.abspath(str(it.current_path))))
        jobs_to_enqueue: list[tuple[str, Path]] = []

        self.table.setUpdatesEnabled(False)
        try:
            for p in paths:
                try:
                    norm_key = os.path.normcase(str(p.resolve()))
                except OSError:
                    norm_key = os.path.normcase(os.path.abspath(str(p)))
                if norm_key in existing_keys:
                    continue
                existing_keys.add(norm_key)

                item = PaperItem(original_path=p)
                item.status = RenameStatus.ANALYZING
                item.status_message = self._t("analyzing_msg")
                self.items.append(item)
                row = self.table.rowCount()
                self.table.insertRow(row)
                self._populate_row(row, item)
                jobs_to_enqueue.append((item.id, item.current_path))
        finally:
            self.table.setUpdatesEnabled(True)

        if jobs_to_enqueue:
            self.scheduler.enqueue_many(jobs_to_enqueue, self.settings, self.custom_journals)
            self._update_summary_and_buttons()

    def _start_analysis(self, item: PaperItem) -> None:
        item.status = RenameStatus.ANALYZING
        item.status_message = self._t("analyzing_msg")
        self._refresh_item_row(item.id)
        self.scheduler.enqueue(item.id, item.current_path, self.settings, self.custom_journals, refresh=True)

    def _find_item(self, item_id: str) -> tuple[int, PaperItem] | tuple[None, None]:
        # Zeilen verschieben sich beim Entfernen: gemerkte Zeile prüfen und das Verzeichnis nur bei Bedarf neu bilden
        row = self._row_by_id.get(item_id, -1)
        if not (0 <= row < len(self.items) and self.items[row].id == item_id):
            self._row_by_id = {it.id: idx for idx, it in enumerate(self.items)}
            row = self._row_by_id.get(item_id, -1)
        return (row, self.items[row]) if row >= 0 else (None, None)

    def _on_fast_preview(self, item_id: str, metadata: PaperMetadata, target_filename: str) -> None:
        """Zeigt nach Stufe 1 (PyMuPDF/Crossref) sofort eine Vorschau an, während die KI-Queue noch läuft."""
        row, item = self._find_item(item_id)
        if item is None or row is None:
            return
        item.metadata = metadata
        self._apply_current_format(item)
        item.status = RenameStatus.ANALYZING
        item.status_message = self._t("ai_queued_msg")
        self._populate_row(row, item)

    def _apply_current_format(self, item: PaperItem) -> None:
        """Bildet den Zielnamen mit den aktuellen Einstellungen (sie können sich seit dem Start geändert haben)."""
        meta = item.metadata
        if meta.doc_type == DocumentType.PAPER and meta.journal_full:
            meta.journal = abbreviate_journal(
                meta.journal_full, short_hint=meta.journal, custom_overrides=self.custom_journals
            )
        item.target_filename = (
            build_filename(meta, self.settings, parent_dir=item.current_path.parent) or item.current_path.name
        )

    def _on_analysis_finished(
        self,
        item_id: str,
        metadata: PaperMetadata,
        target_filename: str,
        low_ram_fallback: bool = False,
    ) -> None:
        row, item = self._find_item(item_id)
        if item is None or row is None:
            return
        if metadata.doc_type == DocumentType.PAPER:
            j_full = (metadata.journal_full or metadata.journal).strip()
            j_abbr = metadata.journal.strip()
            if j_full and j_abbr:
                self._save(lambda: self._learn_journal(j_full, j_abbr))
        if item.last_error:
            item.selected = item.selected_before_error
            item.last_error = ""
        item.has_result = True
        item.metadata = metadata
        self._apply_current_format(item)
        # Falls SI mit einem bereits geladenen & fertigen Hauptpaper verknüpft ist, exakt dessen Titel/Metadaten übernehmen
        if item.metadata.is_supplemental and item.metadata.paired_main_path and not item.metadata.custom_filename:
            main_key = _path_key(str(item.metadata.paired_main_path))
            for other in self.items:
                if other.id == item.id or other.metadata.is_supplemental:
                    continue
                if other.status in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.UNCHANGED, RenameStatus.RENAMED) and (
                    main_key in (_path_key(str(other.original_path)), _path_key(str(other.current_path)))
                ):
                    item.metadata = copy_main_metadata_to_si(
                        other.metadata,
                        main_path=other.original_path,
                        si_page_count=item.metadata.page_count,
                    )
                    item.target_filename = (
                        build_filename(item.metadata, self.settings, parent_dir=item.current_path.parent)
                        or item.current_path.name
                    )
                    break
        self._recompute_item_status(item)
        if low_ram_fallback:
            tag = self._t("low_ram_fallback_tag")
            item.status_message = f"{item.status_message} · {tag}" if item.status_message else tag
        self._populate_row(row, item)
        if not item.metadata.is_supplemental:
            self._sync_paired_si_items(item)
        self._update_summary_soon()

    def _learn_journal(self, full_name: str, abbreviation: str) -> bool:
        updated_map, added = self.config_store.add_journal_if_missing(
            full_name, abbreviation, existing=self.custom_journals
        )
        if added:
            self.custom_journals = updated_map
        return added

    @staticmethod
    def _same_path(a: Path | str, b: Path | str) -> bool:
        return bool(a and b) and _path_key(str(a)) == _path_key(str(b))

    def _sync_paired_si_items(self, main_item: PaperItem) -> None:
        """Hält bereits geladene, mit diesem Hauptpaper verknüpfte SI-Dateien automatisch synchron."""
        main_keys = {_path_key(str(main_item.original_path)), _path_key(str(main_item.current_path))}
        for row, si_item in enumerate(self.items):
            if si_item.id == main_item.id or not si_item.metadata.is_supplemental:
                continue
            if si_item.status in (RenameStatus.RENAMED, RenameStatus.LOCKED_PENDING, RenameStatus.ANALYZING):
                continue
            if si_item.metadata.custom_filename or not si_item.metadata.paired_main_path:
                continue
            if _path_key(str(si_item.metadata.paired_main_path)) in main_keys:
                si_item.metadata = copy_main_metadata_to_si(
                    main_item.metadata,
                    main_path=main_item.original_path,
                    si_page_count=si_item.metadata.page_count,
                )
                si_item.target_filename = (
                    build_filename(si_item.metadata, self.settings, parent_dir=si_item.current_path.parent)
                    or si_item.current_path.name
                )
                self._recompute_item_status(si_item)
                self._populate_row(row, si_item)

    def _on_analysis_failed(self, item_id: str, error_msg: str) -> None:
        row, item = self._find_item(item_id)
        if item is None or row is None:
            return
        if isinstance(error_msg, LocalizedText):
            error_msg = error_msg.in_lang(self.lang)  # Die Sprache kann seit dem Start der Analyse gewechselt haben
        if not item.last_error:
            item.selected_before_error = item.selected
        item.last_error = error_msg
        item.status = RenameStatus.ERROR
        item.status_message = error_msg
        item.selected = False
        self._populate_row(row, item)
        self._update_summary_and_buttons()

    def _on_scheduler_progress(
        self,
        done: int,
        total: int,
        ai_pending: int,
        mode: str,
        resources: SystemResources,
        paused: bool,
    ) -> None:
        self._last_sched_state = (done, total, ai_pending, mode, resources, paused)
        if total <= 0 or (done >= total and not self.scheduler.is_busy):
            self.sched_bar.hide()
            self._update_summary_and_buttons()
            return
        self.sched_progress.setRange(0, max(1, total))
        self.sched_progress.setValue(min(done, total))
        self._refresh_scheduler_bar_labels()
        self.sched_bar.show()
        self._update_summary_soon()

    def _refresh_scheduler_bar_labels(self) -> None:
        done, total, ai_pending, mode, resources, paused = self._last_sched_state
        self.sched_pause_btn.setText(self._t("btn_resume") if paused else self._t("btn_pause"))
        if total <= 0:
            return
        if paused:
            parts = [self._t("sched_paused", done=done, total=total)]
        else:
            parts = [self._t("sched_progress", done=done, total=total)]
        if ai_pending > 0:
            parts.append(self._t("sched_ai_queue", n=ai_pending))
        if resources is not None and not paused:
            ram_gb = resources.ram_available_mb / 1024.0
            mode_key = "sched_mode_low_ram_no_ai" if mode == "low_ram" and not ai_pending else f"sched_mode_{mode}"
            parts.append(self._t(mode_key, cpu=resources.cpu_percent, ram=ram_gb))
        self.sched_status_lbl.setText("  ·  ".join(parts))

    def _on_pause_resume_clicked(self) -> None:
        if self.scheduler.is_paused:
            self.scheduler.resume()
        else:
            self.scheduler.pause()
        self._update_summary_and_buttons()

    def _on_cancel_analysis_clicked(self) -> None:
        unstarted_ids, stage1_settled = self.scheduler.cancel_all()
        # Items, die Stufe 1 bereits abgeschlossen hatten, sauber mit Stufe-1-Ergebnis übernehmen
        self._summary_paused = True  # nicht nach jedem der womöglich Tausenden Einträge neu zählen
        try:
            for item_id, meta, target in stage1_settled:
                self._on_analysis_finished(item_id, meta, target)
        finally:
            self._summary_paused = False
        # Noch nie analysierte Einträge entfernen; bei einer erneuten Analyse gilt wieder das vorherige Ergebnis
        unstarted_set = set(unstarted_ids)
        if unstarted_set:
            self.table.setUpdatesEnabled(False)
            try:
                for row in range(len(self.items) - 1, -1, -1):
                    item = self.items[row]
                    if item.id not in unstarted_set or item.status != RenameStatus.ANALYZING:
                        continue
                    if item.last_error:
                        item.status = RenameStatus.ERROR
                        item.status_message = item.last_error
                        self._populate_row(row, item)
                    elif item.has_result:
                        self._recompute_item_status(item)
                        self._populate_row(row, item)
                    else:
                        self.items.pop(row)
                        self.table.removeRow(row)
            finally:
                self.table.setUpdatesEnabled(True)
        self._update_summary_and_buttons()

    def _recompute_item_status(self, item: PaperItem) -> None:
        if item.status in (RenameStatus.RENAMED, RenameStatus.LOCKED_PENDING):
            return
        item.metadata.rebuild_warnings(settings=self.settings)
        if not item.target_filename:
            item.status = RenameStatus.WARNING
            item.status_message = (
                self._t("no_text_layer_msg") if item.metadata.no_text_layer else self._t("no_meta_msg")
            )
        elif item.target_filename == item.current_path.name:
            item.status = RenameStatus.UNCHANGED
            item.status_message = self._t("already_matching", source=localize_source(self.lang, item.metadata.source))
        elif item.metadata.has_unresolved_warnings:
            item.status = RenameStatus.WARNING
            warn_parts: list[str] = []
            if item.metadata.is_supplemental:
                warn_parts.append(self._t("si_badge"))
                if not item.metadata.paired_main_path:
                    warn_parts.append(self._t("si_unpaired_warn"))
            elif item.metadata.doc_type == DocumentType.BOOK:
                warn_parts.append(self._t("book_badge"))
            elif item.metadata.doc_type == DocumentType.DOCUMENT:
                warn_parts.append(self._t("doc_badge"))
            if item.metadata.no_text_layer:
                warn_parts.append(self._t("no_text_layer_warn"))
            warn_txt = format_metadata_warnings(self.lang, item.metadata)
            if warn_txt:
                warn_parts.append(warn_txt)
            item.status_message = " · ".join(warn_parts) or self._t("no_meta_msg")
        else:
            item.status = RenameStatus.READY
            parts = []
            if item.metadata.is_supplemental:
                parts.append(self._t("si_badge"))
            elif item.metadata.doc_type == DocumentType.BOOK:
                parts.append(self._t("book_badge"))
            elif item.metadata.doc_type == DocumentType.DOCUMENT:
                parts.append(self._t("doc_badge"))
            if item.metadata.source:
                parts.append(localize_source(self.lang, item.metadata.source))
            if item.metadata.title_summarized_by.endswith("(Abstract)"):
                parts.append(self._t("title_abstract_tag"))
            elif item.metadata.title_was_shortened and item.metadata.full_title:
                via = self._shortened_via_label(item.metadata.title_summarized_by)
                parts.append(
                    self._t(
                        "title_short_tag",
                        via=via,
                        full=len(item.metadata.full_title),
                        short=len(item.metadata.title),
                    )
                )
            if item.metadata.warnings_ignored and item.metadata.warnings:
                parts.append(self._t("warn_ignored_tag"))
            item.status_message = " · ".join(parts) or self._t("ready_msg")

        if item.status == RenameStatus.UNCHANGED or not item.target_filename:
            hint_txt = format_review_hints(self.lang, item.metadata)
            if hint_txt:
                item.status_message = f"{hint_txt} · {item.status_message}"

    # --- Tabellen-Rendering ---

    def _refresh_item_row(self, item_id: str) -> None:
        row, item = self._find_item(item_id)
        if row is not None and item is not None:
            self._populate_row(row, item)

    def _populate_row(self, row: int, item: PaperItem) -> None:
        self._table_updating = True
        try:
            chk_item = QTableWidgetItem()
            can_check = item.status not in (RenameStatus.RENAMED, RenameStatus.UNCHANGED)
            flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            if can_check:
                flags |= Qt.ItemFlag.ItemIsUserCheckable
            chk_item.setFlags(flags)
            chk_item.setCheckState(
                Qt.CheckState.Checked if (item.selected and can_check) else Qt.CheckState.Unchecked
            )
            self.table.setItem(row, COL_CHECK, chk_item)

            palette = get_theme_palette(self.settings.theme)
            fg_hex, bg_hex = palette["status_colors"][item.status]
            status_item = QTableWidgetItem(status_label(self.lang, item.status))
            status_item.setForeground(QBrush(QColor(fg_hex)))
            status_item.setBackground(QBrush(QColor(bg_hex)))
            s_font = QFont()
            s_font.setBold(True)
            status_item.setFont(s_font)
            status_item.setToolTip(item.status_message)
            self.table.setItem(row, COL_STATUS, status_item)

            orig_item = QTableWidgetItem(item.current_path.name)
            orig_item.setToolTip(str(item.current_path))
            orig_item.setForeground(QBrush(QColor(palette["text_sub"])))
            self.table.setItem(row, COL_ORIGINAL, orig_item)

            target_display = item.target_filename or "…"
            target_item = QTableWidgetItem(target_display)
            t_font = QFont()
            t_font.setBold(item.status in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.LOCKED_PENDING))
            target_item.setFont(t_font)
            tip_lines = [self._t("tip_new_name", name=target_display)]
            if item.metadata.full_title:
                tip_lines.append(self._t("tip_full_title", title=item.metadata.full_title))
            if item.metadata.doi:
                tip_lines.append(f"DOI: {item.metadata.doi}")
            target_item.setToolTip("\n".join(tip_lines))
            self.table.setItem(row, COL_TARGET, target_item)

            info_item = QTableWidgetItem(item.status_message)
            info_item.setToolTip(item.status_message)
            info_colors = palette["info_colors"]
            info_fg = info_colors.get(item.status, info_colors["default"])
            info_item.setForeground(QBrush(QColor(info_fg)))
            self.table.setItem(row, COL_INFO, info_item)

            self.table.setRowHeight(row, 34)
        finally:
            self._table_updating = False

    def _on_table_item_changed(self, table_item: QTableWidgetItem) -> None:
        if self._table_updating or table_item.column() != COL_CHECK:
            return
        row = table_item.row()
        if 0 <= row < len(self.items):
            self.items[row].selected = table_item.checkState() == Qt.CheckState.Checked
            self._update_summary_and_buttons()

    # --- Kontextmenü & Bearbeiten ---

    def _on_cell_double_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(self.items):
            self._edit_row(row)

    def _edit_selected_row(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self.items):
            self._edit_row(row)

    def _edit_row(self, row: int) -> None:
        item = self.items[row]
        if item.status == RenameStatus.ANALYZING:
            return
        if item.status == RenameStatus.RENAMED:
            QMessageBox.information(
                self,
                self._t("already_renamed_title"),
                self._t("already_renamed_body", name=item.current_path.name),
            )
            return

        dlg = EditPaperDialog(item, self.settings, parent=self)
        if dlg.exec() == EditPaperDialog.DialogCode.Accepted:
            meta, new_filename, remember_journal = dlg.get_result()
            item.metadata = meta
            item.target_filename = new_filename or item.current_path.name
            if item.status == RenameStatus.ERROR:
                item.status = RenameStatus.READY
            # Die Angaben des Nutzers gelten als Ergebnis, auch wenn die Analyse gescheitert war
            item.has_result = True
            if item.last_error:
                item.last_error = ""
                item.selected = item.selected_before_error
            if remember_journal:
                full_j, abbr_j = remember_journal

                def remember() -> None:
                    self.custom_journals = self.config_store.set_custom_journal(full_j, abbr_j)

                self._save(remember)
            self._recompute_item_status(item)
            if item.status == RenameStatus.LOCKED_PENDING:
                self._save_pending_renames()
            self._populate_row(row, item)
            if not item.metadata.is_supplemental:
                self._sync_paired_si_items(item)
            if remember_journal:
                self._reformat_pending_items(
                    resummarize_titles=False,
                    exclude_ids={item.id},
                    flash_changed=True,
                )
            else:
                self._update_summary_and_buttons()

    def _selected_rows(self) -> list[int]:
        sel_model = self.table.selectionModel()
        if sel_model is None:
            return []
        return sorted({idx.row() for idx in sel_model.selectedRows() if 0 <= idx.row() < len(self.items)})

    def _show_context_menu(self, pos: QPoint) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0 or row >= len(self.items):
            return
        selected_rows = self._selected_rows()
        if row not in selected_rows:
            self.table.selectRow(row)
            selected_rows = [row]

        multi = len(selected_rows) > 1
        menu = QMenu(self)

        if multi:
            renamable_rows = [
                r for r in selected_rows
                if self.items[r].status in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.ERROR)
            ]
            if renamable_rows:
                ren_sel = QAction(self._t("ctx_rename_selected", n=len(renamable_rows)), menu)
                f = ren_sel.font()
                f.setBold(True)
                ren_sel.setFont(f)
                ren_sel.triggered.connect(lambda _c=False, rs=list(renamable_rows): self._rename_rows(rs))
                menu.addAction(ren_sel)

            checkable_rows = [
                r for r in selected_rows
                if self.items[r].status not in (RenameStatus.RENAMED, RenameStatus.UNCHANGED)
            ]
            if checkable_rows:
                if any(not self.items[r].selected for r in checkable_rows):
                    chk_act = QAction(self._t("ctx_check_selected", n=len(checkable_rows)), menu)
                    chk_act.triggered.connect(lambda _c=False, rs=list(checkable_rows): self._set_rows_checked(rs, True))
                    menu.addAction(chk_act)
                if any(self.items[r].selected for r in checkable_rows):
                    unchk_act = QAction(self._t("ctx_uncheck_selected", n=len(checkable_rows)), menu)
                    unchk_act.triggered.connect(lambda _c=False, rs=list(checkable_rows): self._set_rows_checked(rs, False))
                    menu.addAction(unchk_act)

            warn_rows = [
                r for r in selected_rows
                if self.items[r].metadata.has_unresolved_warnings and self.items[r].status == RenameStatus.WARNING
            ]
            if warn_rows:
                ign_act = QAction(self._t("ctx_ignore_warn_n", n=len(warn_rows)), menu)
                ign_act.triggered.connect(lambda _c=False, rs=list(warn_rows): self._ignore_warnings_rows(rs))
                menu.addAction(ign_act)

            editable_rows = [r for r in selected_rows if self.items[r].status != RenameStatus.RENAMED]
            if editable_rows:
                if any(self.items[r].metadata.doc_type != DocumentType.PAPER for r in editable_rows):
                    as_paper = QAction(self._t("ctx_as_paper_n", n=len(editable_rows)), menu)
                    as_paper.triggered.connect(
                        lambda _c=False, rs=list(editable_rows): self._set_doc_type_rows(rs, DocumentType.PAPER)
                    )
                    menu.addAction(as_paper)
                if any(self.items[r].metadata.doc_type != DocumentType.BOOK for r in editable_rows):
                    as_book = QAction(self._t("ctx_as_book_n", n=len(editable_rows)), menu)
                    as_book.triggered.connect(
                        lambda _c=False, rs=list(editable_rows): self._set_doc_type_rows(rs, DocumentType.BOOK)
                    )
                    menu.addAction(as_book)
                if any(self.items[r].metadata.doc_type != DocumentType.DOCUMENT for r in editable_rows):
                    as_doc = QAction(self._t("ctx_as_document_n", n=len(editable_rows)), menu)
                    as_doc.triggered.connect(
                        lambda _c=False, rs=list(editable_rows): self._set_doc_type_rows(rs, DocumentType.DOCUMENT)
                    )
                    menu.addAction(as_doc)

                reanalyze_n = QAction(self._t("ctx_reanalyze_n", n=len(editable_rows)), menu)
                reanalyze_n.triggered.connect(
                    lambda _c=False, ids=[self.items[r].id for r in editable_rows]: self._reanalyze_item_ids(ids)
                )
                menu.addAction(reanalyze_n)

            menu.addSeparator()

            remove_action = QAction(self._t("ctx_remove_n", n=len(selected_rows)), menu)
            remove_action.triggered.connect(lambda _c=False, rs=list(selected_rows): self._remove_rows(rs))
            menu.addAction(remove_action)

            delete_action = QAction(self._t("ctx_delete_disk_n", n=len(selected_rows)), menu)
            delete_action.triggered.connect(lambda _c=False, rs=list(selected_rows): self._delete_rows_from_disk(rs))
            menu.addAction(delete_action)

            menu.exec(self.table.viewport().mapToGlobal(pos))
            menu.deleteLater()
            return

        item = self.items[row]

        edit_action = QAction(self._t("ctx_edit"), menu)
        f = edit_action.font()
        f.setBold(True)
        edit_action.setFont(f)
        edit_action.setEnabled(item.status not in (RenameStatus.ANALYZING, RenameStatus.RENAMED))
        edit_action.triggered.connect(lambda: self._edit_row(row))
        menu.addAction(edit_action)

        if item.status in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.ERROR):
            rename_one = QAction(self._t("ctx_rename_one"), menu)
            rename_one.triggered.connect(lambda: self._rename_single_row(row))
            menu.addAction(rename_one)

        if item.metadata.has_unresolved_warnings and item.status == RenameStatus.WARNING:
            ignore_action = QAction(self._t("ctx_ignore_warn"), menu)
            ignore_action.triggered.connect(lambda: self._ignore_warning(row))
            menu.addAction(ignore_action)

        if item.status == RenameStatus.LOCKED_PENDING:
            retry_action = QAction(self._t("ctx_retry_lock"), menu)
            retry_action.triggered.connect(lambda: self._retry_single_locked(row))
            menu.addAction(retry_action)

            cancel_wait = QAction(self._t("ctx_cancel_wait"), menu)
            cancel_wait.triggered.connect(lambda: self._cancel_locked_wait(row))
            menu.addAction(cancel_wait)

        if item.status != RenameStatus.RENAMED:
            if item.metadata.doc_type != DocumentType.PAPER:
                as_paper_one = QAction(self._t("ctx_as_paper"), menu)
                as_paper_one.triggered.connect(lambda: self._set_doc_type_rows([row], DocumentType.PAPER))
                menu.addAction(as_paper_one)
            if item.metadata.doc_type != DocumentType.BOOK:
                as_book_one = QAction(self._t("ctx_as_book"), menu)
                as_book_one.triggered.connect(lambda: self._set_doc_type_rows([row], DocumentType.BOOK))
                menu.addAction(as_book_one)
            if item.metadata.doc_type != DocumentType.DOCUMENT:
                as_doc_one = QAction(self._t("ctx_as_document"), menu)
                as_doc_one.triggered.connect(lambda: self._set_doc_type_rows([row], DocumentType.DOCUMENT))
                menu.addAction(as_doc_one)

            si_lbl = self._t("ctx_unmark_si") if item.metadata.is_supplemental else self._t("ctx_mark_si")
            si_toggle_action = QAction(si_lbl, menu)
            si_toggle_action.triggered.connect(lambda: self._toggle_supplemental(row))
            menu.addAction(si_toggle_action)

            other_papers = [
                other
                for other in self.items
                if other.id != item.id
                and not other.metadata.is_supplemental
                and other.status != RenameStatus.ANALYZING
            ]
            if other_papers:
                link_menu = menu.addMenu(self._t("ctx_link_main"))
                for cand in other_papers[:12]:
                    label = cand.target_filename or cand.current_path.name
                    if len(label) > 64:
                        label = label[:61] + "…"
                    act = QAction(label, link_menu)
                    act.triggered.connect(
                        lambda _checked=False, r=row, cid=cand.id: self._link_si_to_loaded_item(r, cid)
                    )
                    link_menu.addAction(act)
                link_menu.addSeparator()
                pick_act = QAction(self._t("ctx_link_main_pick"), link_menu)
                pick_act.triggered.connect(lambda: self._link_si_to_file_dialog(row))
                link_menu.addAction(pick_act)
            else:
                link_action = QAction(self._t("ctx_link_main"), menu)
                link_action.triggered.connect(lambda: self._link_si_to_file_dialog(row))
                menu.addAction(link_action)

            reanalyze_action = QAction(self._t("ctx_reanalyze"), menu)
            reanalyze_action.triggered.connect(lambda: self._start_analysis(item))
            menu.addAction(reanalyze_action)

        menu.addSeparator()

        open_pdf_action = QAction(self._t("ctx_open_pdf"), menu)
        open_pdf_action.triggered.connect(lambda: self._open_pdf(item.current_path))
        menu.addAction(open_pdf_action)

        if sys.platform == "win32":
            reveal_label = self._t("ctx_reveal_win")
        elif sys.platform == "darwin":
            reveal_label = self._t("ctx_reveal_mac")
        else:
            reveal_label = self._t("ctx_reveal_unix")
        reveal_action = QAction(reveal_label, menu)
        reveal_action.triggered.connect(lambda: self._reveal_in_explorer(item.current_path))
        menu.addAction(reveal_action)

        menu.addSeparator()

        remove_action = QAction(self._t("ctx_remove"), menu)
        remove_action.triggered.connect(lambda: self._remove_row(row))
        menu.addAction(remove_action)

        delete_action = QAction(self._t("ctx_delete_disk"), menu)
        delete_action.triggered.connect(lambda: self._delete_rows_from_disk([row]))
        menu.addAction(delete_action)

        menu.exec(self.table.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def _set_rows_checked(self, rows: list[int], checked: bool) -> None:
        for r in rows:
            if 0 <= r < len(self.items):
                it = self.items[r]
                if it.status not in (RenameStatus.RENAMED, RenameStatus.UNCHANGED):
                    it.selected = checked
                    self._populate_row(r, it)
        self._update_summary_and_buttons()

    def _ignore_warnings_rows(self, rows: list[int]) -> None:
        for r in rows:
            if 0 <= r < len(self.items):
                item = self.items[r]
                item.metadata.warnings_ignored = True
                self._recompute_item_status(item)
                self._populate_row(r, item)
        self._update_summary_and_buttons()

    def _set_doc_type_rows(self, rows: list[int], doc_type: DocumentType) -> None:
        for r in rows:
            if 0 <= r < len(self.items):
                item = self.items[r]
                if item.status == RenameStatus.RENAMED:
                    continue
                item.metadata.doc_type = doc_type
                if doc_type == DocumentType.DOCUMENT:
                    item.metadata.is_supplemental = False
                    item.metadata.paired_main_path = ""
                item.metadata.warnings_ignored = False
                item.target_filename = (
                    build_filename(item.metadata, self.settings, parent_dir=item.current_path.parent)
                    or item.current_path.name
                )
                self._recompute_item_status(item)
                self._populate_row(r, item)
        self._update_summary_and_buttons()

    def _reanalyze_item_ids(self, item_ids: list[str]) -> None:
        jobs: list[tuple[str, Path]] = []
        for iid in item_ids:
            row, item = self._find_item(iid)
            if item is None or row is None or item.status == RenameStatus.RENAMED:
                continue
            item.status = RenameStatus.ANALYZING
            item.status_message = self._t("analyzing_msg")
            self._populate_row(row, item)
            jobs.append((item.id, item.current_path))
        if jobs:
            self.scheduler.enqueue_many(jobs, self.settings, self.custom_journals, refresh=True)
            self._update_summary_and_buttons()

    def _rename_rows(self, rows: list[int]) -> None:
        candidates = [
            self.items[r]
            for r in rows
            if 0 <= r < len(self.items)
            and self.items[r].status in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.ERROR)
        ]
        if not candidates:
            return
        self._confirm_and_rename_candidates(candidates)

    def _ignore_warning(self, row: int) -> None:
        item = self.items[row]
        item.metadata.warnings_ignored = True
        self._recompute_item_status(item)
        self._populate_row(row, item)
        self._update_summary_and_buttons()

    def _toggle_supplemental(self, row: int) -> None:
        item = self.items[row]
        item.metadata.is_supplemental = not item.metadata.is_supplemental
        if not item.metadata.is_supplemental:
            item.metadata.paired_main_path = ""
        item.metadata.custom_filename = ""
        item.target_filename = (
            build_filename(item.metadata, self.settings, parent_dir=item.current_path.parent)
            or item.current_path.name
        )
        self._recompute_item_status(item)
        self._populate_row(row, item)
        self._update_summary_and_buttons()

    def _link_si_to_loaded_item(self, row: int, main_item_id: str) -> None:
        if row < 0 or row >= len(self.items):
            return
        _, main_item = self._find_item(main_item_id)
        if main_item is None:
            return
        si_item = self.items[row]
        si_item.metadata = copy_main_metadata_to_si(
            main_item.metadata,
            main_path=main_item.original_path,
            si_page_count=si_item.metadata.page_count,
        )
        si_item.target_filename = (
            build_filename(si_item.metadata, self.settings, parent_dir=si_item.current_path.parent)
            or si_item.current_path.name
        )
        self._recompute_item_status(si_item)
        self._populate_row(row, si_item)
        self._update_summary_and_buttons()

    def _link_si_to_file_dialog(self, row: int) -> None:
        if row < 0 or row >= len(self.items):
            return
        si_item = self.items[row]
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            self._t("link_main_dialog_title"),
            str(si_item.current_path.parent),
            self._t("pdf_filter"),
        )
        if not chosen:
            return
        main_path = Path(chosen)
        if self._same_path(main_path, si_item.current_path) or self._same_path(main_path, si_item.original_path):
            QMessageBox.warning(self, self._t("link_main_dialog_title"), self._t("link_main_self_warn"))
            return
        # Prüfen, ob das ausgewählte Hauptpaper bereits in der Tabelle liegt
        for other in self.items:
            if other.id != si_item.id and (
                self._same_path(main_path, other.current_path) or self._same_path(main_path, other.original_path)
            ):
                self._link_si_to_loaded_item(row, other.id)
                return
        self._link_si_to_external_file(si_item, main_path)

    def _link_si_to_external_file(self, si_item: PaperItem, main_path: Path) -> None:
        """Liest ein nicht geladenes Hauptpaper im Hintergrund (Netz und KI können dauern) und übernimmt es."""
        settings = deepcopy(self.settings)
        journals = dict(self.custom_journals)
        self._background_settings.append(settings)
        low_ram = threading.Event()
        item_id = si_item.id
        si_item.status = RenameStatus.ANALYZING
        si_item.status_message = self._t("link_main_running_msg")
        self._refresh_item_row(item_id)
        self._update_summary_and_buttons()

        def work() -> PaperMetadata:
            if settings.local_llm_enabled and ram_shortage(settings.local_llm_model_path, settings.local_llm_model):
                settings.local_llm_enabled = False
                low_ram.set()
            with LocalTitleLLM.job(), cancellable(self._closing_event):
                return extract_paper_metadata(
                    main_path, settings=settings, custom_journals=journals, config_store=self.config_store
                )

        def finish(main_meta: PaperMetadata | None) -> bool:
            self._background_settings.remove(settings)
            row, item = self._find_item(item_id)
            # Inzwischen entfernt, neu analysiert oder umbenannt
            if item is None or item.status != RenameStatus.ANALYZING:
                return False
            if main_meta is not None:
                item.metadata = copy_main_metadata_to_si(
                    main_meta, main_path=main_path, si_page_count=item.metadata.page_count
                )
                item.target_filename = (
                    build_filename(item.metadata, self.settings, parent_dir=item.current_path.parent)
                    or item.current_path.name
                )
            self._recompute_item_status(item)
            if low_ram.is_set():
                item.status_message = f"{item.status_message} · {self._t('low_ram_fallback_tag')}"
            self._populate_row(row, item)
            self._update_summary_and_buttons()
            return True

        def failed(_exc: Exception) -> None:
            if finish(None):
                QMessageBox.warning(
                    self, self._t("link_main_dialog_title"), self._t("link_main_failed", name=main_path.name)
                )

        run_in_background(self, work, lambda meta: finish(meta) and None, failed)

    def _cancel_locked_wait(self, row: int) -> None:
        item = self.items[row]
        item.status = RenameStatus.READY
        item.blocking_processes = []
        self._recompute_item_status(item)
        self._populate_row(row, item)
        self._save_pending_renames()
        self._update_summary_and_buttons()

    def _open_pdf(self, path: Path) -> None:
        io_p = path if _path_exists_safe(path) else path
        if sys.platform == "win32":
            io_p = path if path.exists() else _win_io_path(path)
        if not io_p.is_file() or path.suffix.lower() != ".pdf":
            QMessageBox.warning(self, self._t("file_missing_title"), self._t("file_missing_body", path=path))
            return
        if sys.platform == "win32":
            os.startfile(str(io_p))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            opener = shutil.which("xdg-open")
            if opener:
                subprocess.Popen([opener, str(path)])
            else:
                QMessageBox.warning(self, self._t("no_opener_title"), self._t("no_opener_body"))

    def _reveal_in_explorer(self, path: Path) -> None:
        if sys.platform == "win32":
            if _path_exists_safe(path):
                if _win_reveal_file(path):
                    return
                norm = _win_strip_extended_prefix(path).replace('"', "")
                # /select, muss außerhalb der Anführungszeichen stehen, sonst öffnet explorer.exe den Standardordner!
                subprocess.Popen(f'explorer.exe /select,"{norm}"')
            elif _path_exists_safe(path.parent):
                os.startfile(_win_strip_extended_prefix(path.parent))  # type: ignore[attr-defined]
            return

        if sys.platform == "darwin":
            if path.exists():
                subprocess.Popen(["open", "-R", str(path.resolve())])
            elif path.parent.exists():
                subprocess.Popen(["open", str(path.parent.resolve())])
            return

        if path.exists() and shutil.which("gdbus"):
            try:
                file_uri = path.resolve().as_uri().replace("'", "%27")
                res = subprocess.run(
                    [
                        "gdbus",
                        "call",
                        "--session",
                        "--dest",
                        "org.freedesktop.FileManager1",
                        "--object-path",
                        "/org/freedesktop/FileManager1",
                        "--method",
                        "org.freedesktop.FileManager1.ShowItems",
                        f"['{file_uri}']",
                        "",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                )
                if res.returncode == 0:
                    return
            except Exception:
                pass

        opener = shutil.which("xdg-open")
        if opener and path.parent.exists():
            subprocess.Popen([opener, str(path.parent)])

    # --- Umbenennen, Kollisionen, Lock-Warteschlange & Undo ---

    def _rename_single_row(self, row: int) -> None:
        if 0 <= row < len(self.items):
            self._execute_rename_batch([self.items[row]])

    def _rename_all_selected(self) -> None:
        analyzing = any(it.status == RenameStatus.ANALYZING for it in self.items)
        if self.scheduler.is_paused and analyzing:
            candidates = [
                it for it in self.items
                if it.selected and it.status == RenameStatus.READY
            ]
        else:
            candidates = [
                it for it in self.items
                if it.selected
                and it.status in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.LOCKED_PENDING, RenameStatus.ERROR)
            ]
        if not candidates:
            return
        self._confirm_and_rename_candidates(candidates)

    def _confirm_and_rename_candidates(self, candidates: list[PaperItem]) -> None:
        warn_items = [it for it in candidates if it.metadata.has_unresolved_warnings]
        if warn_items and self.settings.confirm_on_warnings:
            preview_lines = "\n".join(
                f"• {it.current_path.name} ({format_metadata_warnings(self.lang, it.metadata)})"
                for it in warn_items[:6]
            )
            if len(warn_items) > 6:
                preview_lines += "\n" + self._t("warn_dialog_more", n=len(warn_items) - 6)

            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle(self._t("warn_dialog_title"))
            box.setText(self._t("warn_dialog_text", n=len(warn_items)))
            box.setInformativeText(self._t("warn_dialog_info", lines=preview_lines))
            ignore_btn = box.addButton(self._t("warn_dialog_ignore_btn"), QMessageBox.ButtonRole.AcceptRole)
            cancel_btn = box.addButton(self._t("warn_dialog_cancel_btn"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(cancel_btn)
            box.exec()
            box.deleteLater()
            if box.clickedButton() != ignore_btn:
                return
            for it in warn_items:
                it.metadata.warnings_ignored = True

        self._execute_rename_batch(candidates)

    def _ask_collision_resolution(
        self,
        target_name: str,
        unique_name: str,
        *,
        show_apply_all: bool,
    ) -> tuple[bool, bool]:
        """Fragt bei Dateinamen-Kollision nach und bietet bei Batches 'Für alle anwenden' an."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(self._t("collision_title"))
        box.setText(self._t("collision_body", name=target_name, unique=unique_name))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.Yes)
        apply_cb: QCheckBox | None = None
        if show_apply_all:
            apply_cb = QCheckBox(self._t("collision_apply_all"), box)
            box.setCheckBox(apply_cb)
        ans = box.exec()
        accept = ans == QMessageBox.StandardButton.Yes
        apply_all = bool(apply_cb.isChecked()) if apply_cb is not None else False
        box.deleteLater()
        return accept, apply_all

    def _execute_rename_batch(self, candidates: list[PaperItem]) -> None:
        renamed_pairs: list[tuple[Path, Path]] = []
        newly_locked: list[PaperItem] = []
        collision_apply_all: bool | None = None

        def fail(item: PaperItem, message: str) -> None:
            item.status = RenameStatus.ERROR
            item.status_message = message
            self._refresh_item_row(item.id)

        for idx, item in enumerate(candidates):
            if not item.target_filename:
                fail(item, self._localized("invalid_target_msg"))
                continue

            target = item.target_path
            res = try_rename_pdf(item.current_path, target, lang=self.lang)

            if res.outcome == "collision":
                try:
                    unique_target = suggest_unique_target(target)
                except UserError as exc:
                    fail(item, LocalizedText(self.lang, de=exc.de, en=exc.en))
                    continue
                if collision_apply_all is None:
                    accept, apply_all = self._ask_collision_resolution(
                        target.name,
                        unique_target.name,
                        show_apply_all=(len(candidates) > 1 and idx < len(candidates) - 1),
                    )
                    if apply_all:
                        collision_apply_all = accept
                else:
                    accept = collision_apply_all

                if accept:
                    item.target_filename = unique_target.name
                    res = try_rename_pdf(item.current_path, unique_target, lang=self.lang)
                else:
                    fail(item, res.message)
                    continue

            if res.outcome == "renamed":
                old_p = item.current_path
                item.current_path = res.target
                item.status = RenameStatus.RENAMED
                item.status_message = self._t("renamed_msg")
                item.blocking_processes = []
                item.selected = False
                renamed_pairs.append((res.target, old_p))
            elif res.outcome == "unchanged":
                item.status = RenameStatus.UNCHANGED
                item.status_message = res.message
                item.selected = False
            elif res.outcome == "locked":
                item.status = RenameStatus.LOCKED_PENDING
                item.blocking_processes = res.blocking_processes
                item.status_message = res.message
                newly_locked.append(item)
            else:
                item.status = RenameStatus.ERROR
                item.status_message = res.message

            self._refresh_item_row(item.id)

        if renamed_pairs:
            self.undo_stack.append(renamed_pairs)

        self._save_pending_renames()
        self._update_summary_and_buttons()

        if newly_locked:
            self._ensure_lock_timer_running()
            locked_names = "\n".join(
                f"• {it.current_path.name}"
                + (f" ({', '.join(it.blocking_processes[:2])})" if it.blocking_processes else "")
                for it in newly_locked[:6]
            )
            QMessageBox.warning(
                self,
                self._t("locked_dialog_title"),
                self._t("locked_dialog_body", names=locked_names),
            )

    def _retry_single_locked(self, row: int) -> None:
        if 0 <= row < len(self.items):
            self._process_pending_locks({self.items[row].id})

    def _poll_pending_locks(self) -> None:
        """Prüft vorgemerkte Dateien im Hintergrund und benennt die frei gewordenen um."""
        waiting = {it.id: it.current_path for it in self.items if it.status == RenameStatus.LOCKED_PENDING}
        if not waiting:
            self._process_pending_locks()
            return
        if self._lock_probe_running:
            return
        self._lock_probe_running = True

        def done(blocking: dict[str, list[str] | None]) -> None:
            self._lock_probe_running = False
            free: set[str] = set()
            for item_id, procs in blocking.items():
                _, item = self._find_item(item_id)
                if item is None or item.status != RenameStatus.LOCKED_PENDING:
                    continue
                if procs is not None and not procs:
                    free.add(item_id)
                    continue
                message = (
                    self._t("pending_unreachable_msg") if procs is None else format_lock_message(procs, lang=self.lang)
                )
                if item.status_message != message:
                    item.status_message = message
                    item.blocking_processes = procs or []
                    self._refresh_item_row(item_id)
            if free:
                self._process_pending_locks(free)

        def failed(_exc: Exception) -> None:
            self._lock_probe_running = False

        run_in_background(self, lambda: _probe_locked_files(waiting), done, failed)

    def _process_pending_locks(self, only_ids: set[str] | None = None) -> None:
        locked_items = [
            it for it in self.items
            if it.status == RenameStatus.LOCKED_PENDING
            and (only_ids is None or it.id in only_ids)
        ]
        if not locked_items:
            if not any(it.status == RenameStatus.LOCKED_PENDING for it in self.items):
                self.lock_timer.stop()
            self._update_summary_and_buttons()
            return

        completed_pairs: list[tuple[Path, Path]] = []
        for item in locked_items:
            res = None
            if _path_exists_safe(item.current_path.parent):
                res = try_rename_pdf(item.current_path, item.target_path, lang=self.lang)
            if res is None or res.outcome == "unreachable":
                # Laufwerk nicht verbunden oder Zugriff verweigert: vorgemerkt lassen, bis die Datei erreichbar ist
                message = self._t("pending_unreachable_msg")
                if item.status_message != message:
                    item.status_message = message
                    item.blocking_processes = []
                    self._refresh_item_row(item.id)
                continue
            if res.outcome == "renamed":
                old_p = item.current_path
                item.current_path = res.target
                item.status = RenameStatus.RENAMED
                item.status_message = self._t("renamed_auto_msg")
                item.blocking_processes = []
                item.selected = False
                completed_pairs.append((res.target, old_p))
            elif res.outcome == "unchanged":
                item.status = RenameStatus.UNCHANGED
                item.status_message = res.message
                item.selected = False
            elif res.outcome == "locked":
                item.blocking_processes = res.blocking_processes
                item.status_message = res.message
            else:
                item.status = RenameStatus.ERROR
                item.status_message = res.message
            self._refresh_item_row(item.id)

        if completed_pairs:
            self.undo_stack.append(completed_pairs)

        self._save_pending_renames()
        if not any(it.status == RenameStatus.LOCKED_PENDING for it in self.items):
            self.lock_timer.stop()
        self._update_summary_and_buttons()

    def _ensure_lock_timer_running(self) -> None:
        if any(it.status == RenameStatus.LOCKED_PENDING for it in self.items):
            if not self.lock_timer.isActive():
                self.lock_timer.start()

    def _save_pending_renames(self) -> None:
        pending = [
            {"source": str(it.current_path), "target": str(it.target_path)}
            for it in self.items
            if it.status == RenameStatus.LOCKED_PENDING
        ]
        self._save(lambda: self.config_store.save_pending_renames(pending))

    def _restore_pending_renames(self) -> None:
        saved = self.config_store.load_pending_renames()
        if not saved:
            return
        restored = 0
        for entry in saved:
            src = Path(entry["source"])
            tgt = Path(entry["target"])
            # Nicht erreichbare Ordner (Netzlaufwerk, fehlende Rechte) bleiben vorgemerkt
            if src.suffix.lower() != ".pdf" or _is_dir_safe(src):
                continue
            if not self._same_path(src.parent, tgt.parent):
                continue
            safe_target_name = sanitize_filename(tgt.name)
            if not safe_target_name:
                continue
            item = PaperItem(original_path=src)
            item.target_filename = safe_target_name
            item.status = RenameStatus.LOCKED_PENDING
            item.status_message = self._t("restored_pending_msg")
            item.metadata.source = "Queue" if self.lang == "en" else "Warteschlange"
            self.items.append(item)
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._populate_row(row, item)
            restored += 1

        if restored:
            self._process_pending_locks()
            self._ensure_lock_timer_running()
            self._update_summary_and_buttons()

    def _undo_last_batch(self) -> None:
        if not self.undo_stack:
            return
        batch = self.undo_stack.pop()
        failed: list[str] = []
        retryable: list[tuple[Path, Path]] = []
        restored_count = 0

        for new_path, old_path in reversed(batch):
            res = try_rename_pdf(new_path, old_path, lang=self.lang)
            if res.outcome == "renamed":
                restored_count += 1
                for row, it in enumerate(self.items):
                    if it.current_path == new_path:
                        it.current_path = old_path
                        it.status = RenameStatus.READY
                        it.selected = True
                        self._recompute_item_status(it)
                        self._populate_row(row, it)
                        break
            else:
                failed.append(f"{new_path.name}: {res.message}")
                if res.outcome != "missing":  # Datei existiert nicht mehr: ein neuer Versuch wäre zwecklos
                    retryable.append((new_path, old_path))

        if retryable:
            self.undo_stack.append(retryable[::-1])
        self._update_summary_and_buttons()
        if failed:
            QMessageBox.warning(
                self,
                self._t("undo_partial_title"),
                self._t("undo_partial_body", ok=restored_count, failed="\n".join(failed)),
            )

    # --- Listenverwaltung & Einstellungen ---

    def _remove_selected_row(self) -> None:
        rows = self._selected_rows()
        if not rows:
            cur = self.table.currentRow()
            if 0 <= cur < len(self.items):
                rows = [cur]
        if rows:
            self._remove_rows(rows)

    def _remove_row(self, row: int) -> None:
        self._remove_rows([row])

    def _remove_rows(self, rows: list[int]) -> None:
        valid = sorted({r for r in rows if 0 <= r < len(self.items)}, reverse=True)
        if not valid:
            return
        for r in valid:
            removed = self.items.pop(r)
            self.scheduler.remove_item(removed.id)
            self.table.removeRow(r)
        self._save_pending_renames()
        self._update_summary_and_buttons()

    def _confirm_delete_from_disk(self, targets: list[PaperItem]) -> bool:
        """Zeigt eine ausdrückliche Warnung vor dem Löschen vom Datenträger (Standard-Button: Abbrechen)."""
        return self._ask_delete(targets, "del_disk")

    def _confirm_permanent_delete(self, targets: list[PaperItem]) -> bool:
        """Fragt gesondert nach, wenn Dateien nicht in den Papierkorb passen und endgültig weg wären."""
        return self._ask_delete(targets, "del_perm")

    def _ask_delete(self, targets: list[PaperItem], prefix: str) -> bool:
        if len(targets) == 1:
            preview = f"• {targets[0].current_path.name}\n({targets[0].current_path.parent})"
            headline = self._t(f"{prefix}_text_one")
        else:
            lines = [f"• {it.current_path.name}" for it in targets[:8]]
            if len(targets) > 8:
                lines.append(self._t("warn_dialog_more", n=len(targets) - 8))
            preview = "\n".join(lines)
            headline = self._t(f"{prefix}_text_many", n=len(targets))

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(self._t(f"{prefix}_title"))
        box.setText(headline)
        box.setInformativeText(self._t(f"{prefix}_body", files=preview))
        delete_btn = box.addButton(self._t(f"{prefix}_confirm_btn"), QMessageBox.ButtonRole.DestructiveRole)
        cancel_btn = box.addButton(self._t("btn_cancel"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_btn)
        box.setEscapeButton(cancel_btn)
        box.exec()
        box.deleteLater()
        return box.clickedButton() == delete_btn

    def _delete_rows_from_disk(self, rows: list[int]) -> None:
        valid = sorted({r for r in rows if 0 <= r < len(self.items)})
        if not valid:
            return
        targets = [self.items[r] for r in valid]
        if not self._confirm_delete_from_disk(targets):
            return

        deleted: list[PaperItem] = []
        without_trash: list[PaperItem] = []
        failed: list[str] = []

        def delete(items: list[PaperItem], *, permanent: bool) -> None:
            for item in items:
                outcome, err = _delete_pdf_from_disk(item.current_path, permanent=permanent, lang=self.lang)
                if outcome == "deleted":
                    deleted.append(item)
                elif outcome == "no_trash":
                    without_trash.append(item)
                else:
                    failed.append(f"• {item.current_path.name}: {err}")

        delete(targets, permanent=False)
        if without_trash and self._confirm_permanent_delete(without_trash):
            delete(without_trash, permanent=True)

        deleted_keys: set[str] = set()
        for item in deleted:
            try:
                deleted_keys.add(os.path.normcase(str(item.current_path.resolve())))
            except OSError:
                deleted_keys.add(os.path.normcase(os.path.abspath(str(item.current_path))))
            self.scheduler.remove_item(item.id)
            # Während der Rückfrage kann sich die Tabelle geändert haben
            row, _ = self._find_item(item.id)
            if row is not None:
                self.items.pop(row)
                self.table.removeRow(row)

        # Gelöschte Dateien aus dem Undo-Stack entfernen
        if deleted_keys and self.undo_stack:
            cleaned_stack: list[list[tuple[Path, Path]]] = []
            for batch in self.undo_stack:
                kept = []
                for new_p, old_p in batch:
                    try:
                        k_new = os.path.normcase(str(new_p.resolve()))
                    except OSError:
                        k_new = os.path.normcase(os.path.abspath(str(new_p)))
                    if k_new not in deleted_keys:
                        kept.append((new_p, old_p))
                if kept:
                    cleaned_stack.append(kept)
            self.undo_stack = cleaned_stack

        self._save_pending_renames()
        self._update_summary_and_buttons()

        if failed:
            QMessageBox.warning(
                self,
                self._t("del_disk_err_title"),
                self._t("del_disk_err_body", failed="\n".join(failed)),
            )

    def _clear_done_items(self) -> None:
        for row in range(len(self.items) - 1, -1, -1):
            if self.items[row].status in (RenameStatus.RENAMED, RenameStatus.UNCHANGED):
                self.items.pop(row)
                self.table.removeRow(row)
        self._update_summary_and_buttons()

    def _clear_all_items(self) -> None:
        locked = sum(1 for it in self.items if it.status == RenameStatus.LOCKED_PENDING)
        if locked:
            ans = QMessageBox.question(
                self,
                self._t("clear_locked_title"),
                self._t("clear_locked_body", n=locked),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self.scheduler.cancel_all()
        self.items.clear()
        self.table.setRowCount(0)
        self.lock_timer.stop()
        self._save_pending_renames()
        self._update_summary_and_buttons()

    def _on_online_toggled(self, checked: bool) -> None:
        self.settings.online_doi_lookup = checked
        self._push_settings_to_running_jobs()
        self._save(lambda: self.config_store.save_settings(self.settings))

    def _on_always_on_top_toggled(self, checked: bool) -> None:
        self.settings.always_on_top = checked
        self._save(lambda: self.config_store.save_settings(self.settings))
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        self.show()

    def _open_settings(self) -> None:
        old_theme = normalize_theme(self.settings.theme)
        old_title_cfg = (
            self.settings.max_title_length,
            self.settings.always_summarize_from_abstract,
            self.settings.local_llm_enabled,
            self.settings.local_llm_use_abstract,
            normalize_model_key(self.settings.local_llm_model),
            self.settings.local_llm_model_path,
        )
        journals_before = dict(self.custom_journals)
        dlg = SettingsDialog(self.settings, self.custom_journals, parent=self)
        if dlg.exec() == SettingsDialog.DialogCode.Accepted:
            # Journale, die laufende Analysen bei offenem Dialog gelernt haben, kennt der Dialog nicht
            learned = {k: v for k, v in self.custom_journals.items() if k not in journals_before}
            self.settings, edited_journals = dlg.get_results()
            self.custom_journals = {**learned, **edited_journals}
            self.settings.theme = normalize_theme(self.settings.theme)
            self._save(lambda: self.config_store.save_settings(self.settings))
            self._save(lambda: self.config_store.save_custom_journals(self.custom_journals))
            self.online_cb.blockSignals(True)
            self.online_cb.setChecked(self.settings.online_doi_lookup)
            self.online_cb.blockSignals(False)
            self.fmt_lbl.setText(format_pattern_summary(self.settings, self.lang))
            if self.settings.theme != old_theme:
                self._apply_global_style()
            else:
                self._update_llm_badge()
            new_title_cfg = (
                self.settings.max_title_length,
                self.settings.always_summarize_from_abstract,
                self.settings.local_llm_enabled,
                self.settings.local_llm_use_abstract,
                normalize_model_key(self.settings.local_llm_model),
                self.settings.local_llm_model_path,
            )
            title_cfg_changed = old_title_cfg != new_title_cfg
            self._push_settings_to_running_jobs()
            if title_cfg_changed:
                # Laufende Aufträge haben Titel und KI-Modell noch nach den alten Einstellungen gewählt
                self._restart_running_analyses()
            if title_cfg_changed and self.settings.local_llm_enabled:
                self._reanalyze_pending_items_async()
            else:
                self._reformat_pending_items(resummarize_titles=title_cfg_changed)

    def _push_settings_to_running_jobs(self) -> None:
        self.scheduler.update_settings(self.settings, self.custom_journals)
        for running in self._background_settings:
            running.online_doi_lookup = self.settings.online_doi_lookup

    def _restart_running_analyses(self) -> None:
        pending = self.scheduler.pending_item_ids()
        jobs = [(it.id, it.current_path) for it in self.items if it.id in pending]
        if not jobs:
            return
        was_paused = self.scheduler.is_paused
        self.scheduler.cancel_all()
        if was_paused:
            self.scheduler.pause()
        self.scheduler.enqueue_many(jobs, self.settings, self.custom_journals)

    def _reanalyze_pending_items_async(self) -> None:
        """Startet für noch nicht umbenannte Einträge eine nicht-blockierende Neu-Analyse über den Scheduler."""
        jobs: list[tuple[str, Path]] = []
        for row, item in enumerate(self.items):
            if (
                item.status in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.UNCHANGED)
                and not item.metadata.custom_filename
                and _path_exists_safe(item.current_path)
            ):
                item.status = RenameStatus.ANALYZING
                item.status_message = self._t("updating_preview_msg")
                self._populate_row(row, item)
                jobs.append((item.id, item.current_path))
        if jobs:
            self.scheduler.enqueue_many(jobs, self.settings, self.custom_journals)
            self._update_summary_and_buttons()

    def _shortened_via_label(self, method: str) -> str:
        """KI-Kürzungen tragen modellunabhängig das Suffix '(Lokal)', Regel-Kürzungen 'Regeln (Offline)'."""
        return self._t("via_ai") if method.endswith("(Lokal)") else self._t("via_rules")

    def _check_ai_runtime(self) -> None:
        """Probestart der KI im Hintergrund: Er kann Sekunden dauern, etwa bei einem Virenscan."""
        if self._runtime_check_running:
            return
        self._runtime_check_running = True

        def done(ready: bool) -> None:
            self._runtime_check_running = False
            self._update_llm_badge(ready)

        run_in_background(self, is_runtime_ready, done, lambda _exc: done(False))

    def _update_llm_badge(self, runtime_ready: bool | None = None) -> None:
        if runtime_ready is None and self.settings.local_llm_enabled:
            runtime_ready = runtime_ready_if_known()
        p = get_theme_palette(self.settings.theme)
        model_key = normalize_model_key(self.settings.local_llm_model)
        spec = get_model_spec(model_key)
        short_name = infer_model_short_name(self.settings.local_llm_model_path, model_key)
        display_name = short_name if self.settings.local_llm_model_path.strip() else spec.display_name
        if not self.settings.local_llm_enabled:
            self.llm_badge_btn.setText(self._t("llm_off"))
            self.llm_badge_btn.setToolTip(self._t("llm_off_tip"))
            self.llm_badge_btn.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {p['llm_off_fg']}; border: 1px solid {p['border']}; "
                "border-radius: 4px; padding: 4px 8px; font-size: 12px; }"
                f"QPushButton:hover {{ background: {p['bg_hover']}; }}"
            )
        elif runtime_ready and is_model_ready(self.settings.local_llm_model_path, model_key):
            abs_hint = " + Abstract" if self.settings.local_llm_use_abstract else ""
            self.llm_badge_btn.setText(self._t("llm_ready", model=short_name))
            self.llm_badge_btn.setToolTip(
                self._t(
                    "llm_ready_tip",
                    display=display_name,
                    abs_hint=abs_hint,
                    max_len=self.settings.max_title_length,
                )
            )
            self.llm_badge_btn.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {p['llm_ready_fg']}; border: 1px solid {p['border']}; "
                "border-radius: 4px; padding: 4px 8px; font-size: 12px; font-weight: 500; }"
                f"QPushButton:hover {{ background: {p['bg_hover']}; }}"
            )
        else:
            # Ohne Modell bleibt es bei „fehlt“; geprüft wird nur, wenn es allein an der Runtime hängt
            checking = runtime_ready is None and is_model_ready(self.settings.local_llm_model_path, model_key)
            self.llm_badge_btn.setText(self._t("llm_checking" if checking else "llm_missing"))
            self.llm_badge_btn.setToolTip(
                self._t("llm_checking_tip") if checking else self._t("llm_missing_tip", display=display_name)
            )
            if checking:
                self._check_ai_runtime()
            self.llm_badge_btn.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {p['llm_missing_fg']}; border: 1px solid {p['border']}; "
                "border-radius: 4px; padding: 4px 8px; font-size: 12px; font-weight: 500; }"
                f"QPushButton:hover {{ background: {p['bg_hover']}; }}"
            )

    def _reformat_pending_items(
        self,
        *,
        resummarize_titles: bool = True,
        exclude_ids: set[str] | None = None,
        flash_changed: bool = True,
    ) -> None:
        """Aktualisiert Vorschau-Dateinamen aller noch nicht umbenannten Einträge nach Einstellungs- oder Journal-Änderung.

        Wenn sich Vorschau-Dateinamen ändern und flash_changed=True ist, zeigen die betroffenen Zeilen kurz
        sichtbar 'Analysiere… / Aktualisiere Vorschau…' an, bevor die neuen Namen übernommen werden.
        """
        skip_ids = exclude_ids or set()
        pending_updates: list[tuple[str, str, str, bool, str, str]] = []

        for row, item in enumerate(self.items):
            if item.id in skip_ids:
                continue
            if item.status not in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.UNCHANGED):
                continue

            old_target = item.target_filename
            new_journal = item.metadata.journal
            if (
                item.metadata.doc_type == DocumentType.PAPER
                and (item.metadata.journal_full or item.metadata.journal)
                and not item.metadata.custom_filename
            ):
                if not item.metadata.journal_full and item.metadata.journal:
                    item.metadata.journal_full = item.metadata.journal
                new_journal = abbreviate_journal(
                    item.metadata.journal_full,
                    short_hint="",
                    custom_overrides=self.custom_journals,
                )

            new_title = item.metadata.title
            new_was_short = item.metadata.title_was_shortened
            new_method = item.metadata.title_summarized_by
            if resummarize_titles and (item.metadata.full_title or item.metadata.abstract) and not item.metadata.custom_filename:
                new_title, new_was_short, new_method = summarize_title_detailed(
                    item.metadata.full_title,
                    max_length=self.settings.max_title_length,
                    abstract=item.metadata.abstract,
                    keywords=item.metadata.keywords,
                    local_llm_enabled=self.settings.local_llm_enabled,
                    local_llm_use_abstract=self.settings.local_llm_use_abstract,
                    local_llm_model=self.settings.local_llm_model,
                    local_llm_model_path=self.settings.local_llm_model_path,
                    always_use_abstract=self.settings.always_summarize_from_abstract,
                )

            # Neuen Zieldateinamen über eine temporäre Vorschau-Kopie berechnen
            orig_j, orig_t = item.metadata.journal, item.metadata.title
            item.metadata.journal = new_journal
            item.metadata.title = new_title
            new_target = (
                build_filename(item.metadata, self.settings, parent_dir=item.current_path.parent)
                or item.current_path.name
            )

            changed = (new_target != old_target) or (new_journal != orig_j) or (new_title != orig_t)
            if flash_changed and changed:
                # Kurz sichtbar als "in progress" anzeigen, dann sanft übernehmen
                item.metadata.journal = orig_j
                item.metadata.title = orig_t
                item.status = RenameStatus.ANALYZING
                item.status_message = self._t("updating_preview_msg")
                self._populate_row(row, item)
                pending_updates.append((item.id, new_journal, new_title, new_was_short, new_method, new_target))
            else:
                item.metadata.title_was_shortened = new_was_short
                item.metadata.title_summarized_by = new_method
                item.target_filename = new_target
                self._recompute_item_status(item)
                self._populate_row(row, item)

        self._update_summary_and_buttons()

        if pending_updates:
            QTimer.singleShot(280, lambda batch=pending_updates: self._commit_reformat_batch(batch))

    def _commit_reformat_batch(
        self,
        batch: list[tuple[str, str, str, bool, str, str]],
    ) -> None:
        """Schließt den kurzen 'Aktualisiere Vorschau…'-Übergang ab und übernimmt die neuen Vorschau-Namen."""
        for item_id, new_journal, new_title, new_was_short, new_method, new_target in batch:
            row, item = self._find_item(item_id)
            if item is None or row is None:
                continue
            if item.status != RenameStatus.ANALYZING:
                continue
            item.metadata.journal = new_journal
            item.metadata.title = new_title
            item.metadata.title_was_shortened = new_was_short
            item.metadata.title_summarized_by = new_method
            item.target_filename = new_target
            self._recompute_item_status(item)
            self._populate_row(row, item)
        self._update_summary_and_buttons()

    def _update_summary_soon(self) -> None:
        if self._summary_paused:
            return
        if not self.scheduler.is_busy:
            self._update_summary_and_buttons()
        elif not self._summary_timer.isActive():
            self._summary_timer.start()

    def _update_summary_and_buttons(self) -> None:
        self._summary_timer.stop()
        total = len(self.items)
        analyzing = sum(1 for it in self.items if it.status == RenameStatus.ANALYZING)
        warnings = sum(1 for it in self.items if it.status == RenameStatus.WARNING)
        locked = sum(1 for it in self.items if it.status == RenameStatus.LOCKED_PENDING)
        done = sum(1 for it in self.items if it.status == RenameStatus.RENAMED)
        actionable = sum(
            1 for it in self.items
            if it.selected
            and it.status in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.LOCKED_PENDING, RenameStatus.ERROR)
        )

        if total == 0:
            self.summary_lbl.setText(self._t("no_files"))
        else:
            parts = [self._t("sum_files", n=total)]
            if analyzing:
                parts.append(self._t("sum_analyzing", n=analyzing))
            if warnings:
                parts.append(self._t("sum_warnings", n=warnings))
            if locked:
                parts.append(self._t("sum_locked", n=locked))
            if done:
                parts.append(self._t("sum_done", n=done))
            self.summary_lbl.setText("  ·  ".join(parts))

        if locked > 0:
            self.lock_banner_lbl.setText(self._t("lock_banner", count=locked))
            self.lock_banner.show()
        else:
            self.lock_banner.hide()

        paused_partial = self.scheduler.is_paused and analyzing > 0
        if paused_partial:
            ready_selected = sum(
                1 for it in self.items
                if it.selected and it.status == RenameStatus.READY
            )
            self.accept_all_btn.setEnabled(ready_selected > 0)
            self.accept_all_btn.setText(
                self._t("accept_ready_n", n=ready_selected) if ready_selected > 0 else self._t("accept_all")
            )
        else:
            self.accept_all_btn.setEnabled(actionable > 0 and analyzing == 0)
            self.accept_all_btn.setText(
                self._t("accept_all_n", n=actionable) if actionable > 0 else self._t("accept_all")
            )
        self.clear_done_btn.setEnabled(
            any(it.status in (RenameStatus.RENAMED, RenameStatus.UNCHANGED) for it in self.items)
        )
        self.clear_all_btn.setEnabled(total > 0)
        self.undo_btn.setEnabled(bool(self.undo_stack))

    def closeEvent(self, event) -> None:
        locked = sum(1 for it in self.items if it.status == RenameStatus.LOCKED_PENDING)
        if locked > 0:
            self._save_pending_renames()
            ans = QMessageBox.question(
                self,
                self._t("close_locked_title"),
                self._t("close_locked_body", n=locked),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self.lock_timer.stop()
        self.closing.emit()
        # Sofort ausblenden: shutdown() wartet auf laufende Analysen (z. B. eine offene DOI-Abfrage)
        self.hide()
        shutdown_downloads()
        self._closing_event.set()
        for running in self._background_settings:
            running.online_doi_lookup = False
        LocalTitleLLM.begin_shutdown()
        pdf_reader.begin_shutdown()
        deadline = time.monotonic() + _CLOSE_TIMEOUT_SEC
        finished = wait_for_background(_CLOSE_TIMEOUT_SEC)
        if not self.scheduler.shutdown(max(0.0, deadline - time.monotonic())) or not finished:
            # Ein Thread hängt in einem Aufruf, der nie zurückkehrt (z. B. totes Netzlaufwerk). Alles ist gespeichert;
            # ohne harten Abbruch bliebe die App unsichtbar im Speicher.
            log.error("Beenden erzwungen: Eine Aktion antwortet nicht mehr")
            _force_exit()
        super().closeEvent(event)
