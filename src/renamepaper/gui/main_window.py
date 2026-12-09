"""Hauptfenster für RenamePaper: Drag & Drop, Vorschau-Tabelle, Kontextmenü, Lock-Warteschlange & Undo."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

from PySide6.QtCore import QPoint, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QDragEnterEvent, QDropEvent, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..config import ConfigStore
from ..file_lock import suggest_unique_target, try_rename_pdf
from ..formatter import build_filename
from ..journals import abbreviate_journal
from ..local_llm import MODEL_DISPLAY_NAME, MODEL_SHORT_NAME, LocalTitleLLM, is_llama_cpp_available, is_model_ready
from ..models import AppSettings, DocumentType, PaperItem, PaperMetadata, RenameStatus
from ..title_shortener import summarize_title_detailed
from .edit_dialog import EditPaperDialog
from .settings_dialog import SettingsDialog
from .workers import AnalyzePdfWorker


COL_CHECK = 0
COL_STATUS = 1
COL_ORIGINAL = 2
COL_TARGET = 3
COL_INFO = 4

_STATUS_META: dict[RenameStatus, tuple[str, str, str]] = {
    # status: (label, text_color, bg_color)
    RenameStatus.ANALYZING: ("⏳ Analysiere...", "#1d4ed8", "#eff6ff"),
    RenameStatus.READY: ("● Bereit", "#15803d", "#f0fdf4"),
    RenameStatus.WARNING: ("⚠ Warnung", "#b45309", "#fffbeb"),
    RenameStatus.LOCKED_PENDING: ("🔒 Gesperrt", "#c2410c", "#fff7ed"),
    RenameStatus.RENAMED: ("✅ Umbenannt", "#047857", "#ecfdf5"),
    RenameStatus.UNCHANGED: ("— Unverändert", "#475569", "#f8fafc"),
    RenameStatus.ERROR: ("✖ Fehler", "#b91c1c", "#fef2f2"),
}


def _collect_pdf_paths(raw_paths: list[str]) -> list[Path]:
    """Extrahiert alle PDF-Pfade aus abgelegten Dateien und Ordnern."""
    pdfs: list[Path] = []
    seen: set[str] = set()
    for rp in raw_paths:
        p = Path(rp)
        if not p.exists():
            continue
        if p.is_file() and p.suffix.lower() == ".pdf":
            key = os.path.normcase(str(p.resolve()))
            if key not in seen:
                seen.add(key)
                pdfs.append(p)
        elif p.is_dir():
            for child in sorted(p.iterdir()):
                if child.is_file() and child.suffix.lower() == ".pdf":
                    key = os.path.normcase(str(child.resolve()))
                    if key not in seen:
                        seen.add(key)
                        pdfs.append(child)
    return pdfs


class DropZoneWidget(QFrame):
    """Interaktive Drag-&-Drop-Fläche für PDF-Dateien."""

    files_dropped = Signal(list)
    clicked = Signal()

    _IDLE_STYLE = (
        "DropZoneWidget {"
        "  background-color: #f8fafc;"
        "  border: 2px dashed #94a3b8;"
        "  border-radius: 10px;"
        "}"
        "DropZoneWidget:hover {"
        "  background-color: #f1f5f9;"
        "  border-color: #3b82f6;"
        "}"
    )
    _ACTIVE_STYLE = (
        "DropZoneWidget {"
        "  background-color: #eff6ff;"
        "  border: 2px dashed #2563eb;"
        "  border-radius: 10px;"
        "}"
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(92)
        self.setMaximumHeight(110)
        self.setStyleSheet(self._IDLE_STYLE)

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(4)

        title = QLabel("📄  PDF-Paper hier per Drag & Drop ablegen")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 15px; font-weight: 600; color: #0f172a; background: transparent; border: none;")

        sub = QLabel("Einzelne Dateien, mehrere PDFs oder ganze Ordner — oder hier klicken zum Auswählen")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setStyleSheet("font-size: 12px; color: #64748b; background: transparent; border: none;")

        layout.addWidget(title)
        layout.addWidget(sub)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            urls = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if _collect_pdf_paths(urls):
                self.setStyleSheet(self._ACTIVE_STYLE)
                event.acceptProposedAction()
                return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self.setStyleSheet(self._IDLE_STYLE)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self.setStyleSheet(self._IDLE_STYLE)
        if event.mimeData().hasUrls():
            urls = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            pdfs = _collect_pdf_paths(urls)
            if pdfs:
                self.files_dropped.emit(pdfs)
                event.acceptProposedAction()
                return
        event.ignore()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class MainWindow(QMainWindow):
    """Hauptfenster von RenamePaper."""

    def __init__(
        self,
        config_store: ConfigStore | None = None,
        initial_files: list[str] | None = None,
    ) -> None:
        super().__init__()
        self.config_store = config_store or ConfigStore()
        self.settings: AppSettings = self.config_store.load_settings()
        self.custom_journals: dict[str, str] = self.config_store.load_custom_journals()

        self.items: list[PaperItem] = []
        self.undo_stack: list[list[tuple[Path, Path]]] = []  # Liste von Batches: [(new_path, old_path)]
        self._table_updating = False

        self.thread_pool = QThreadPool.globalInstance()
        self.thread_pool.setMaxThreadCount(4)

        self.setWindowTitle("RenamePaper – PDF Paper Umbenennen")
        self.resize(960, 620)
        self.setMinimumSize(760, 460)
        self.setAcceptDrops(True)

        self._apply_global_style()
        self._build_ui()
        self._setup_shortcuts()

        # Timer zum automatischen Nachführen gesperrter/geöffneter PDFs
        self.lock_timer = QTimer(self)
        self.lock_timer.setInterval(self.settings.retry_interval_ms)
        self.lock_timer.timeout.connect(self._process_pending_locks)

        # Gespeicherte "Always on top"-Einstellung anwenden
        if self.settings.always_on_top:
            self.ontop_cb.setChecked(True)

        # Evtl. aus voriger Sitzung verbliebene gesperrte Umbenennungen wiederherstellen
        self._restore_pending_renames()

        # Evtl. per Kommandozeile / Drag auf start.bat übergebene Dateien laden
        if initial_files:
            pdfs = _collect_pdf_paths(initial_files)
            if pdfs:
                self.add_pdf_files(pdfs)

    def _apply_global_style(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget {
                background-color: #ffffff;
                color: #0f172a;
                font-family: "Segoe UI", "Inter", "Ubuntu", "Noto Sans", "DejaVu Sans", sans-serif;
                font-size: 13px;
            }
            QTableWidget {
                background-color: #ffffff;
                alternate-background-color: #f8fafc;
                border: 1px solid #e2e8f0;
                border-radius: 8px;
                gridline-color: #f1f5f9;
                selection-background-color: #dbeafe;
                selection-color: #0f172a;
                outline: none;
            }
            QHeaderView::section {
                background-color: #f8fafc;
                color: #334155;
                font-weight: 600;
                font-size: 12px;
                padding: 7px 8px;
                border: none;
                border-bottom: 1px solid #e2e8f0;
                border-right: 1px solid #f1f5f9;
            }
            QPushButton {
                background-color: #f1f5f9;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: 6px;
                padding: 6px 12px;
                font-weight: 500;
            }
            QPushButton:hover {
                background-color: #e2e8f0;
            }
            QPushButton:disabled {
                color: #94a3b8;
                background-color: #f8fafc;
                border-color: #e2e8f0;
            }
            QPushButton#primaryBtn {
                background-color: #2563eb;
                color: #ffffff;
                border: none;
                padding: 8px 18px;
                font-weight: 600;
            }
            QPushButton#primaryBtn:hover {
                background-color: #1d4ed8;
            }
            QPushButton#primaryBtn:disabled {
                background-color: #93c5fd;
                color: #eff6ff;
            }
            """
        )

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
        app_lbl = QLabel("RenamePaper")
        app_lbl.setStyleSheet("font-size: 17px; font-weight: 700; color: #0f172a;")
        fmt_lbl = QLabel("Paper: Jahr-Autor-Journal-Vol-Pages-Titel  ·  Buch: Jahr-Autor-Titel-Auflage")
        fmt_lbl.setStyleSheet("font-size: 11px; color: #64748b;")
        title_col.addWidget(app_lbl)
        title_col.addWidget(fmt_lbl)
        top_bar.addLayout(title_col, 1)

        self.online_cb = QCheckBox("Online DOI (Crossref)")
        self.online_cb.setChecked(self.settings.online_doi_lookup)
        self.online_cb.setToolTip(
            "Fragt gefundene DOIs bei api.crossref.org ab (Hybrid-Modus). "
            "Deaktivieren für reinen Offline-Betrieb."
        )
        self.online_cb.toggled.connect(self._on_online_toggled)
        top_bar.addWidget(self.online_cb)

        self.ontop_cb = QCheckBox("Immer im Vordergrund")
        self.ontop_cb.toggled.connect(self._on_always_on_top_toggled)
        top_bar.addWidget(self.ontop_cb)

        self.llm_badge_btn = QPushButton()
        self.llm_badge_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.llm_badge_btn.clicked.connect(self._open_settings)
        top_bar.addWidget(self.llm_badge_btn)

        settings_btn = QPushButton("⚙ Einstellungen")
        settings_btn.clicked.connect(self._open_settings)
        top_bar.addWidget(settings_btn)

        root.addLayout(top_bar)
        self._update_llm_badge()

        # --- Drag & Drop Zone ---
        self.drop_zone = DropZoneWidget()
        self.drop_zone.files_dropped.connect(self.add_pdf_files)
        self.drop_zone.clicked.connect(self._open_file_dialog)
        root.addWidget(self.drop_zone)

        # --- Kontextuelles Banner für gesperrte PDFs ---
        self.lock_banner = QFrame()
        self.lock_banner.setStyleSheet(
            "QFrame { background-color: #fff7ed; border: 1px solid #fdba74; border-radius: 7px; }"
        )
        lb_layout = QHBoxLayout(self.lock_banner)
        lb_layout.setContentsMargins(12, 7, 10, 7)
        self.lock_banner_lbl = QLabel()
        self.lock_banner_lbl.setWordWrap(True)
        self.lock_banner_lbl.setStyleSheet("color: #9a3412; font-size: 12px; font-weight: 500; border: none; background: transparent;")
        retry_now_btn = QPushButton("Jetzt prüfen")
        retry_now_btn.setFixedHeight(26)
        retry_now_btn.clicked.connect(self._process_pending_locks)
        lb_layout.addWidget(self.lock_banner_lbl, 1)
        lb_layout.addWidget(retry_now_btn)
        self.lock_banner.hide()
        root.addWidget(self.lock_banner)

        # --- Hinweiszeile über der Tabelle ---
        table_hdr = QHBoxLayout()
        lbl_list = QLabel("Vorschau der neuen Dateinamen")
        lbl_list.setStyleSheet("font-weight: 600; color: #334155;")
        lbl_tip = QLabel("Tipp: Rechtsklick oder Doppelklick auf eine Zeile zum Bearbeiten")
        lbl_tip.setStyleSheet("font-size: 11px; color: #64748b;")
        table_hdr.addWidget(lbl_list)
        table_hdr.addStretch(1)
        table_hdr.addWidget(lbl_tip)
        root.addLayout(table_hdr)

        # --- Vorschau-Tabelle ---
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["", "Status", "Aktueller Dateiname", "Vorgeschlagener neuer Name", "Hinweis / Quelle"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        self.table.itemChanged.connect(self._on_table_item_changed)

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(COL_CHECK, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(COL_CHECK, 34)
        hdr.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(COL_STATUS, 118)
        hdr.setSectionResizeMode(COL_ORIGINAL, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(COL_ORIGINAL, 210)
        hdr.setSectionResizeMode(COL_TARGET, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(COL_INFO, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(COL_INFO, 230)

        root.addWidget(self.table, 1)

        # --- Aktionsleiste unten ---
        bottom_bar = QHBoxLayout()
        bottom_bar.setSpacing(8)

        self.summary_lbl = QLabel("Keine Dateien geladen")
        self.summary_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        bottom_bar.addWidget(self.summary_lbl)
        bottom_bar.addStretch(1)

        self.clear_done_btn = QPushButton("Erledigte entfernen")
        self.clear_done_btn.clicked.connect(self._clear_done_items)
        bottom_bar.addWidget(self.clear_done_btn)

        self.clear_all_btn = QPushButton("Liste leeren")
        self.clear_all_btn.clicked.connect(self._clear_all_items)
        bottom_bar.addWidget(self.clear_all_btn)

        self.undo_btn = QPushButton("↩ Rückgängig")
        self.undo_btn.setEnabled(False)
        self.undo_btn.clicked.connect(self._undo_last_batch)
        bottom_bar.addWidget(self.undo_btn)

        self.accept_all_btn = QPushButton("Alle akzeptieren & umbenennen")
        self.accept_all_btn.setObjectName("primaryBtn")
        self.accept_all_btn.setEnabled(False)
        self.accept_all_btn.clicked.connect(self._rename_all_selected)
        bottom_bar.addWidget(self.accept_all_btn)

        root.addLayout(bottom_bar)
        self._update_summary_and_buttons()

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self.table, self._remove_selected_row)
        QShortcut(QKeySequence(Qt.Key.Key_F2), self.table, self._edit_selected_row)
        QShortcut(QKeySequence(Qt.Key.Key_Return), self.table, self._edit_selected_row)

    # --- Fensterweites Drag & Drop ---

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            urls = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if _collect_pdf_paths(urls):
                event.acceptProposedAction()
                return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls():
            urls = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            pdfs = _collect_pdf_paths(urls)
            if pdfs:
                self.add_pdf_files(pdfs)
                event.acceptProposedAction()
                return
        event.ignore()

    # --- Dateien hinzufügen & analysieren ---

    def _open_file_dialog(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "PDF-Paper auswählen",
            "",
            "PDF-Dateien (*.pdf)",
        )
        if files:
            self.add_pdf_files([Path(f) for f in files])

    def add_pdf_files(self, paths: list[Path]) -> None:
        existing_keys = {os.path.normcase(str(it.current_path.resolve())) for it in self.items if it.current_path.exists()}
        added_any = False

        for p in paths:
            try:
                norm_key = os.path.normcase(str(p.resolve()))
            except OSError:
                continue
            if norm_key in existing_keys:
                continue
            existing_keys.add(norm_key)

            item = PaperItem(original_path=p)
            self.items.append(item)
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._populate_row(row, item)
            self._start_analysis(item)
            added_any = True

        if added_any:
            self._update_summary_and_buttons()

    def _start_analysis(self, item: PaperItem) -> None:
        item.status = RenameStatus.ANALYZING
        item.status_message = "Analysiere PDF..."
        self._refresh_item_row(item.id)

        worker = AnalyzePdfWorker(
            item_id=item.id,
            pdf_path=item.current_path,
            settings=self.settings,
            custom_journals=self.custom_journals,
            config_store=self.config_store,
        )
        worker.signals.finished.connect(self._on_analysis_finished)
        worker.signals.failed.connect(self._on_analysis_failed)
        self.thread_pool.start(worker)

    def _find_item(self, item_id: str) -> tuple[int, PaperItem] | tuple[None, None]:
        for idx, it in enumerate(self.items):
            if it.id == item_id:
                return idx, it
        return None, None

    def _on_analysis_finished(self, item_id: str, metadata: PaperMetadata, target_filename: str) -> None:
        row, item = self._find_item(item_id)
        if item is None or row is None:
            return
        item.metadata = metadata
        item.target_filename = target_filename or item.current_path.name
        self._recompute_item_status(item)
        self._populate_row(row, item)
        self._update_summary_and_buttons()

    def _on_analysis_failed(self, item_id: str, error_msg: str) -> None:
        row, item = self._find_item(item_id)
        if item is None or row is None:
            return
        item.status = RenameStatus.ERROR
        item.status_message = error_msg
        item.selected = False
        self._populate_row(row, item)
        self._update_summary_and_buttons()

    def _recompute_item_status(self, item: PaperItem) -> None:
        if item.status in (RenameStatus.RENAMED, RenameStatus.LOCKED_PENDING):
            return
        item.metadata.rebuild_warnings()
        if not item.target_filename:
            item.status = RenameStatus.WARNING
            item.status_message = "Keine Metadaten erkannt – bitte manuell bearbeiten"
        elif item.target_filename == item.current_path.name:
            item.status = RenameStatus.UNCHANGED
            item.status_message = f"{item.metadata.source} · Name bereits passend"
        elif item.metadata.has_unresolved_warnings:
            item.status = RenameStatus.WARNING
            prefix = "📚 Buch · " if item.metadata.doc_type == DocumentType.BOOK else ""
            item.status_message = f"{prefix}{item.metadata.warnings[0]}"
        else:
            item.status = RenameStatus.READY
            parts = []
            if item.metadata.doc_type == DocumentType.BOOK:
                parts.append("📚 Buch")
            if item.metadata.source:
                parts.append(item.metadata.source)
            if item.metadata.title_was_shortened and item.metadata.full_title:
                via = "KI" if "Qwen" in item.metadata.title_summarized_by else "Regeln"
                parts.append(f"Titel ({via}: {len(item.metadata.full_title)}→{len(item.metadata.title)})")
            if item.metadata.warnings_ignored and item.metadata.warnings:
                parts.append("Warnung ignoriert")
            item.status_message = " · ".join(parts) or "Bereit zum Umbenennen"

    # --- Tabellen-Rendering ---

    def _refresh_item_row(self, item_id: str) -> None:
        row, item = self._find_item(item_id)
        if row is not None and item is not None:
            self._populate_row(row, item)

    def _populate_row(self, row: int, item: PaperItem) -> None:
        self._table_updating = True
        try:
            # Col 0: Checkbox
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

            # Col 1: Status
            lbl, fg_hex, bg_hex = _STATUS_META[item.status]
            status_item = QTableWidgetItem(lbl)
            status_item.setForeground(QBrush(QColor(fg_hex)))
            status_item.setBackground(QBrush(QColor(bg_hex)))
            s_font = QFont()
            s_font.setBold(True)
            status_item.setFont(s_font)
            status_item.setToolTip(item.status_message)
            self.table.setItem(row, COL_STATUS, status_item)

            # Col 2: Aktueller Name
            orig_item = QTableWidgetItem(item.current_path.name)
            orig_item.setToolTip(str(item.current_path))
            orig_item.setForeground(QBrush(QColor("#475569")))
            self.table.setItem(row, COL_ORIGINAL, orig_item)

            # Col 3: Neuer Name
            target_display = item.target_filename if item.status != RenameStatus.ANALYZING else "…"
            target_item = QTableWidgetItem(target_display)
            t_font = QFont()
            t_font.setBold(item.status in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.LOCKED_PENDING))
            target_item.setFont(t_font)
            tip_lines = [f"Neuer Name: {target_display}"]
            if item.metadata.full_title:
                tip_lines.append(f"Voller Titel: {item.metadata.full_title}")
            if item.metadata.doi:
                tip_lines.append(f"DOI: {item.metadata.doi}")
            target_item.setToolTip("\n".join(tip_lines))
            self.table.setItem(row, COL_TARGET, target_item)

            # Col 4: Hinweis / Quelle
            info_item = QTableWidgetItem(item.status_message)
            info_item.setToolTip(item.status_message)
            if item.status == RenameStatus.WARNING:
                info_item.setForeground(QBrush(QColor("#b45309")))
            elif item.status == RenameStatus.LOCKED_PENDING:
                info_item.setForeground(QBrush(QColor("#c2410c")))
            elif item.status == RenameStatus.ERROR:
                info_item.setForeground(QBrush(QColor("#b91c1c")))
            else:
                info_item.setForeground(QBrush(QColor("#64748b")))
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
                "Bereits umbenannt",
                f"Diese Datei wurde bereits umbenannt in:\n{item.current_path.name}",
            )
            return

        dlg = EditPaperDialog(item, self.settings, parent=self)
        if dlg.exec() == EditPaperDialog.DialogCode.Accepted:
            meta, new_filename, remember_journal = dlg.get_result()
            item.metadata = meta
            item.target_filename = new_filename or item.current_path.name
            if item.status == RenameStatus.ERROR:
                item.status = RenameStatus.READY
            if remember_journal:
                full_j, abbr_j = remember_journal
                self.custom_journals = self.config_store.set_custom_journal(full_j, abbr_j)
            self._recompute_item_status(item)
            if item.status == RenameStatus.LOCKED_PENDING:
                self._save_pending_renames()
            self._populate_row(row, item)
            self._update_summary_and_buttons()

    def _show_context_menu(self, pos: QPoint) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0 or row >= len(self.items):
            return
        self.table.selectRow(row)
        item = self.items[row]

        menu = QMenu(self)

        edit_action = QAction("✏️  Bearbeiten…", self)
        f = edit_action.font()
        f.setBold(True)
        edit_action.setFont(f)
        edit_action.setEnabled(item.status not in (RenameStatus.ANALYZING, RenameStatus.RENAMED))
        edit_action.triggered.connect(lambda: self._edit_row(row))
        menu.addAction(edit_action)

        if item.status in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.ERROR):
            rename_one = QAction("✅  Nur diese Datei umbenennen", self)
            rename_one.triggered.connect(lambda: self._rename_single_row(row))
            menu.addAction(rename_one)

        if item.metadata.has_unresolved_warnings and item.status == RenameStatus.WARNING:
            ignore_action = QAction("✓  Warnung ignorieren", self)
            ignore_action.triggered.connect(lambda: self._ignore_warning(row))
            menu.addAction(ignore_action)

        if item.status == RenameStatus.LOCKED_PENDING:
            retry_action = QAction("🔁  Umbenennen jetzt erneut versuchen", self)
            retry_action.triggered.connect(lambda: self._retry_single_locked(row))
            menu.addAction(retry_action)

            cancel_wait = QAction("⏹  Warten auf Schließen abbrechen", self)
            cancel_wait.triggered.connect(lambda: self._cancel_locked_wait(row))
            menu.addAction(cancel_wait)

        if item.status != RenameStatus.RENAMED:
            switch_lbl = (
                "📄  Als Paper behandeln"
                if item.metadata.doc_type == DocumentType.BOOK
                else "📚  Als Buch behandeln"
            )
            switch_type_action = QAction(switch_lbl, self)
            switch_type_action.triggered.connect(lambda: self._toggle_doc_type(row))
            menu.addAction(switch_type_action)

            reanalyze_action = QAction("🔄  Erneut analysieren", self)
            reanalyze_action.triggered.connect(lambda: self._start_analysis(item))
            menu.addAction(reanalyze_action)

        menu.addSeparator()

        open_pdf_action = QAction("📄  PDF öffnen", self)
        open_pdf_action.triggered.connect(lambda: self._open_pdf(item.current_path))
        menu.addAction(open_pdf_action)

        reveal_label = "📁  Im Explorer anzeigen" if sys.platform == "win32" else "📁  Im Dateimanager anzeigen"
        reveal_action = QAction(reveal_label, self)
        reveal_action.triggered.connect(lambda: self._reveal_in_explorer(item.current_path))
        menu.addAction(reveal_action)

        menu.addSeparator()

        remove_action = QAction("🗑️  Aus Liste entfernen", self)
        remove_action.triggered.connect(lambda: self._remove_row(row))
        menu.addAction(remove_action)

        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _ignore_warning(self, row: int) -> None:
        item = self.items[row]
        item.metadata.warnings_ignored = True
        self._recompute_item_status(item)
        self._populate_row(row, item)
        self._update_summary_and_buttons()

    def _toggle_doc_type(self, row: int) -> None:
        item = self.items[row]
        item.metadata.doc_type = (
            DocumentType.PAPER if item.metadata.doc_type == DocumentType.BOOK else DocumentType.BOOK
        )
        item.metadata.warnings_ignored = False
        item.target_filename = (
            build_filename(item.metadata, self.settings, parent_dir=item.current_path.parent)
            or item.current_path.name
        )
        self._recompute_item_status(item)
        self._populate_row(row, item)
        self._update_summary_and_buttons()

    def _cancel_locked_wait(self, row: int) -> None:
        item = self.items[row]
        item.status = RenameStatus.READY
        item.blocking_processes = []
        self._recompute_item_status(item)
        self._populate_row(row, item)
        self._save_pending_renames()
        self._update_summary_and_buttons()

    def _open_pdf(self, path: Path) -> None:
        if not path.exists():
            QMessageBox.warning(self, "Datei fehlt", f"Die Datei existiert nicht mehr:\n{path}")
            return
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            opener = shutil.which("xdg-open")
            if opener:
                subprocess.Popen([opener, str(path)])
            else:
                QMessageBox.warning(
                    self,
                    "Kein PDF-Starter gefunden",
                    "Bitte installiere 'xdg-utils' (xdg-open), um PDFs direkt zu öffnen.",
                )

    def _reveal_in_explorer(self, path: Path) -> None:
        if sys.platform == "win32":
            if path.exists():
                subprocess.Popen(["explorer", f"/select,{path}"])
            elif path.parent.exists():
                subprocess.Popen(["explorer", str(path.parent)])
            return

        if sys.platform == "darwin":
            if path.exists():
                subprocess.Popen(["open", "-R", str(path)])
            elif path.parent.exists():
                subprocess.Popen(["open", str(path.parent)])
            return

        # Linux: erst FreeDesktop DBus FileManager1 (markiert die Datei direkt in Nautilus/Dolphin/Thunar/Nemo)
        if path.exists() and shutil.which("gdbus"):
            try:
                file_uri = path.resolve().as_uri()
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

        # Fallback: übergeordneten Ordner mit xdg-open öffnen
        opener = shutil.which("xdg-open")
        if opener and path.parent.exists():
            subprocess.Popen([opener, str(path.parent)])

    # --- Umbenennen, Kollisionen, Lock-Warteschlange & Undo ---

    def _rename_single_row(self, row: int) -> None:
        if 0 <= row < len(self.items):
            self._execute_rename_batch([self.items[row]])

    def _rename_all_selected(self) -> None:
        candidates = [
            it for it in self.items
            if it.selected
            and it.status in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.LOCKED_PENDING, RenameStatus.ERROR)
        ]
        if not candidates:
            return

        # Warnprüfung bei fehlenden Feldern
        warn_items = [it for it in candidates if it.metadata.has_unresolved_warnings]
        if warn_items and self.settings.confirm_on_warnings:
            preview_lines = "\n".join(
                f"• {it.current_path.name} ({it.metadata.warnings[0]})" for it in warn_items[:6]
            )
            if len(warn_items) > 6:
                preview_lines += f"\n… und {len(warn_items) - 6} weitere"

            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("Fehlende Angaben erkannt")
            box.setText(
                f"Bei {len(warn_items)} Datei(en) konnten nicht alle Angaben automatisch erkannt werden."
            )
            box.setInformativeText(
                f"{preview_lines}\n\n"
                "Möchtest du die fehlenden Angaben ignorieren und trotzdem umbenennen, "
                "oder erst per Rechtsklick/Doppelklick nachtragen?"
            )
            ignore_btn = box.addButton("Fehlende ignorieren && umbenennen", QMessageBox.ButtonRole.AcceptRole)
            cancel_btn = box.addButton("Abbrechen (erst bearbeiten)", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(cancel_btn)
            box.exec()
            if box.clickedButton() != ignore_btn:
                return
            for it in warn_items:
                it.metadata.warnings_ignored = True

        self._execute_rename_batch(candidates)

    def _execute_rename_batch(self, candidates: list[PaperItem]) -> None:
        renamed_pairs: list[tuple[Path, Path]] = []
        newly_locked: list[PaperItem] = []

        for item in candidates:
            if not item.target_filename:
                item.status = RenameStatus.ERROR
                item.status_message = "Kein gültiger Zielname vorhanden – bitte bearbeiten."
                self._refresh_item_row(item.id)
                continue

            target = item.target_path
            res = try_rename_pdf(item.current_path, target)

            if res.outcome == "collision":
                unique_target = suggest_unique_target(target)
                choice = QMessageBox.question(
                    self,
                    "Dateiname existiert bereits",
                    f"Im Ordner existiert bereits eine Datei mit dem Namen:\n{target.name}\n\n"
                    f"Soll stattdessen automatisch umbenannt werden in:\n{unique_target.name}?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if choice == QMessageBox.StandardButton.Yes:
                    item.target_filename = unique_target.name
                    res = try_rename_pdf(item.current_path, unique_target)
                else:
                    item.status = RenameStatus.ERROR
                    item.status_message = res.message
                    self._refresh_item_row(item.id)
                    continue

            if res.outcome == "renamed":
                old_p = item.current_path
                item.current_path = res.target
                item.status = RenameStatus.RENAMED
                item.status_message = "Erfolgreich umbenannt"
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
                "PDF ist noch geöffnet",
                f"Folgende PDF-Datei(en) sind derzeit geöffnet und können noch nicht umbenannt werden:\n\n"
                f"{locked_names}\n\n"
                "Bitte schließe die PDF-Datei(en). RenamePaper überwacht sie automatisch im Hintergrund "
                "und überträgt den neuen Namen sofort nach dem Schließen.",
            )

    def _retry_single_locked(self, row: int) -> None:
        if 0 <= row < len(self.items):
            self._process_pending_locks(only_item_id=self.items[row].id)

    def _process_pending_locks(self, only_item_id: str | None = None) -> None:
        locked_items = [
            it for it in self.items
            if it.status == RenameStatus.LOCKED_PENDING
            and (only_item_id is None or it.id == only_item_id)
        ]
        if not locked_items:
            if not any(it.status == RenameStatus.LOCKED_PENDING for it in self.items):
                self.lock_timer.stop()
            self._update_summary_and_buttons()
            return

        completed_pairs: list[tuple[Path, Path]] = []
        for item in locked_items:
            res = try_rename_pdf(item.current_path, item.target_path)
            if res.outcome == "renamed":
                old_p = item.current_path
                item.current_path = res.target
                item.status = RenameStatus.RENAMED
                item.status_message = "Nachträglich automatisch umbenannt"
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
        try:
            self.config_store.save_pending_renames(pending)
        except OSError:
            pass

    def _restore_pending_renames(self) -> None:
        saved = self.config_store.load_pending_renames()
        if not saved:
            return
        restored = 0
        for entry in saved:
            src = Path(entry["source"])
            tgt = Path(entry["target"])
            if not src.exists():
                continue
            item = PaperItem(original_path=src)
            item.target_filename = tgt.name
            item.status = RenameStatus.LOCKED_PENDING
            item.status_message = "Aus voriger Sitzung vorgemerkt – warte auf Schließen..."
            item.metadata.source = "Warteschlange"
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
        restored_count = 0

        for new_path, old_path in reversed(batch):
            res = try_rename_pdf(new_path, old_path)
            if res.outcome == "renamed":
                restored_count += 1
                # Falls Datei noch in der Liste ist, zurücksetzen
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

        self._update_summary_and_buttons()
        if failed:
            QMessageBox.warning(
                self,
                "Rückgängig teilweise fehlgeschlagen",
                f"{restored_count} Datei(en) wiederhergestellt, aber folgende konnten nicht zurückbenannt werden:\n\n"
                + "\n".join(failed),
            )

    # --- Listenverwaltung & Einstellungen ---

    def _remove_selected_row(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self.items):
            self._remove_row(row)

    def _remove_row(self, row: int) -> None:
        if 0 <= row < len(self.items):
            self.items.pop(row)
            self.table.removeRow(row)
            self._save_pending_renames()
            self._update_summary_and_buttons()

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
                "Wartende Umbenennungen vorhanden",
                f"Es warten noch {locked} geöffnete PDF(s) auf Umbenennung. Liste trotzdem leeren?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        self.items.clear()
        self.table.setRowCount(0)
        self.lock_timer.stop()
        self._save_pending_renames()
        self._update_summary_and_buttons()

    def _on_online_toggled(self, checked: bool) -> None:
        self.settings.online_doi_lookup = checked
        self.config_store.save_settings(self.settings)

    def _on_always_on_top_toggled(self, checked: bool) -> None:
        self.settings.always_on_top = checked
        self.config_store.save_settings(self.settings)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        self.show()

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.settings, self.custom_journals, parent=self)
        if dlg.exec() == SettingsDialog.DialogCode.Accepted:
            self.settings, self.custom_journals = dlg.get_results()
            self.config_store.save_settings(self.settings)
            self.config_store.save_custom_journals(self.custom_journals)
            self.online_cb.blockSignals(True)
            self.online_cb.setChecked(self.settings.online_doi_lookup)
            self.online_cb.blockSignals(False)
            self._update_llm_badge()
            self._reformat_pending_items()

    def _update_llm_badge(self) -> None:
        if not self.settings.local_llm_enabled:
            self.llm_badge_btn.setText("KI: Aus")
            self.llm_badge_btn.setToolTip("Lokale KI-Titelzusammenfassung ist deaktiviert (Regel-Fallback aktiv).")
            self.llm_badge_btn.setStyleSheet(
                "QPushButton { background: #f1f5f9; color: #64748b; border: 1px solid #cbd5e1; "
                "border-radius: 6px; padding: 5px 10px; font-size: 12px; }"
            )
        elif is_llama_cpp_available() and is_model_ready(self.settings.local_llm_model_path):
            abs_hint = " + Abstract" if self.settings.local_llm_use_abstract else ""
            self.llm_badge_btn.setText(f"🧠 {MODEL_SHORT_NAME} bereit")
            self.llm_badge_btn.setToolTip(
                f"Lokales KI-Modell {MODEL_DISPLAY_NAME}{abs_hint} aktiv für Titel > {self.settings.max_title_length} Zeichen."
            )
            self.llm_badge_btn.setStyleSheet(
                "QPushButton { background: #ecfdf5; color: #047857; border: 1px solid #a7f3d0; "
                "border-radius: 6px; padding: 5px 10px; font-size: 12px; font-weight: 600; }"
                "QPushButton:hover { background: #d1fae5; }"
            )
        else:
            self.llm_badge_btn.setText("⬇ KI-Modell fehlt")
            self.llm_badge_btn.setToolTip(
                f"{MODEL_DISPLAY_NAME} ist noch nicht heruntergeladen (aktuell aktiver Regel-Fallback). "
                "Klicken zum Herunterladen in den Einstellungen."
            )
            self.llm_badge_btn.setStyleSheet(
                "QPushButton { background: #fffbeb; color: #b45309; border: 1px solid #fde68a; "
                "border-radius: 6px; padding: 5px 10px; font-size: 12px; font-weight: 600; }"
                "QPushButton:hover { background: #fef3c7; }"
            )

    def _reformat_pending_items(self) -> None:
        """Aktualisiert Vorschau-Dateinamen aller noch nicht umbenannten Einträge nach Einstellungsänderung."""
        for row, item in enumerate(self.items):
            if item.status in (RenameStatus.READY, RenameStatus.WARNING, RenameStatus.UNCHANGED):
                if item.metadata.journal_full and not item.metadata.custom_filename:
                    item.metadata.journal = abbreviate_journal(
                        item.metadata.journal_full,
                        short_hint=item.metadata.journal,
                        custom_overrides=self.custom_journals,
                    )
                if item.metadata.full_title and not item.metadata.custom_filename:
                    short, was_short, method = summarize_title_detailed(
                        item.metadata.full_title,
                        max_length=self.settings.max_title_length,
                        abstract=item.metadata.abstract,
                        keywords=item.metadata.keywords,
                        local_llm_enabled=self.settings.local_llm_enabled,
                        local_llm_use_abstract=self.settings.local_llm_use_abstract,
                        local_llm_model_path=self.settings.local_llm_model_path,
                    )
                    item.metadata.title = short
                    item.metadata.title_was_shortened = was_short
                    item.metadata.title_summarized_by = method
                item.target_filename = (
                    build_filename(item.metadata, self.settings, parent_dir=item.current_path.parent)
                    or item.current_path.name
                )
                self._recompute_item_status(item)
                self._populate_row(row, item)
        self._update_summary_and_buttons()

    def _update_summary_and_buttons(self) -> None:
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
            self.summary_lbl.setText("Keine Dateien geladen")
        else:
            parts = [f"{total} Datei(en)"]
            if analyzing:
                parts.append(f"{analyzing} analysiert...")
            if warnings:
                parts.append(f"{warnings} Warnung(en)")
            if locked:
                parts.append(f"{locked} gesperrt")
            if done:
                parts.append(f"{done} erledigt")
            self.summary_lbl.setText("  ·  ".join(parts))

        if locked > 0:
            self.lock_banner_lbl.setText(
                f"🔒 {locked} PDF-Datei(en) sind noch geöffnet. Bitte im PDF-Reader schließen – "
                "der neue Name wird danach automatisch übertragen."
            )
            self.lock_banner.show()
        else:
            self.lock_banner.hide()

        self.accept_all_btn.setEnabled(actionable > 0 and analyzing == 0)
        self.accept_all_btn.setText(
            f"Alle akzeptieren & umbenennen ({actionable})" if actionable > 0 else "Alle akzeptieren & umbenennen"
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
                "Geöffnete PDFs warten auf Umbenennung",
                f"Es warten noch {locked} geöffnete PDF-Datei(en) darauf, geschlossen zu werden.\n\n"
                "Die Warteschlange bleibt gespeichert und wird beim nächsten Start automatisch fortgesetzt.\n"
                "Möchtest du RenamePaper trotzdem jetzt schließen?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self.lock_timer.stop()
        LocalTitleLLM.unload()
        super().closeEvent(event)
