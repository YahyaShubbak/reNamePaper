"""Einstellungsdialog (Hybrid-Modus, Titellänge, lokales Qwen3.5-2B-Modell, Journal-Abkürzungen, DE/EN)."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..i18n import norm_lang, tr
from ..local_llm import (
    MODEL_DISPLAY_NAME,
    MODEL_SHORT_NAME,
    MODEL_SIZE_HINT,
    LocalTitleLLM,
    download_llama_runtime,
    download_model,
    get_model_size_mb,
    is_model_ready,
    is_runtime_ready,
    resolve_model_path,
)
from ..models import AppSettings


class _ModelDownloadThread(QThread):
    percent = Signal(int, str)
    completed = Signal(str)
    failed = Signal(str)

    def __init__(self, target_path: Path, lang: str = "de") -> None:
        super().__init__()
        self.target_path = target_path
        self.lang = norm_lang(lang)
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        def _on_progress(downloaded: int, total: int) -> None:
            dl_mb = downloaded / (1024 * 1024)
            if total > 0:
                tot_mb = total / (1024 * 1024)
                pct = min(100, int((downloaded * 100) / total))
                self.percent.emit(pct, tr(self.lang, "set_dl_model_pct", dl=dl_mb, tot=tot_mb, pct=pct))
            else:
                self.percent.emit(0, tr(self.lang, "set_dl_model_mb", dl=dl_mb))

        try:
            if not is_runtime_ready():
                def _on_rt_progress(downloaded: int, total: int) -> None:
                    dl_mb = downloaded / (1024 * 1024)
                    if total > 0:
                        tot_mb = total / (1024 * 1024)
                        pct = min(100, int((downloaded * 100) / total))
                        self.percent.emit(pct, tr(self.lang, "set_dl_engine_pct", dl=dl_mb, tot=tot_mb, pct=pct))
                    else:
                        self.percent.emit(0, tr(self.lang, "set_dl_engine_mb", dl=dl_mb))

                download_llama_runtime(
                    progress_callback=_on_rt_progress,
                    cancel_check=lambda: self._cancelled,
                )

            dest = download_model(
                target_path=self.target_path,
                progress_callback=_on_progress,
                cancel_check=lambda: self._cancelled,
            )
            self.completed.emit(str(dest))
        except InterruptedError:
            self.failed.emit("Download cancelled." if self.lang == "en" else "Download abgebrochen.")
        except Exception as exc:
            prefix = "Download failed" if self.lang == "en" else "Download fehlgeschlagen"
            self.failed.emit(f"{prefix}: {exc}")


class SettingsDialog(QDialog):
    """Konfigurationsdialog für RenamePaper."""

    def __init__(
        self,
        settings: AppSettings,
        custom_journals: dict[str, str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = deepcopy(settings)
        self.lang = norm_lang(settings.language)
        self.custom_journals = dict(custom_journals)
        self._download_thread: _ModelDownloadThread | None = None

        self.setWindowTitle(self._t("settings_title"))
        self.setMinimumSize(620, 520)
        self.setModal(True)

        self._build_ui()
        self._load_values()

    def _t(self, key: str, **kwargs) -> str:
        return tr(self.lang, key, **kwargs)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        tabs = QTabWidget()

        # --- Tab 1: Allgemein & Lokales KI-Modell ---
        general_tab = QWidget()
        g_layout = QVBoxLayout(general_tab)
        g_layout.setSpacing(12)

        extraction_group = QGroupBox(self._t("grp_extraction"))
        ex_layout = QVBoxLayout(extraction_group)
        self.online_cb = QCheckBox(self._t("set_online_cb"))
        online_hint = QLabel(self._t("set_online_hint"))
        online_hint.setWordWrap(True)
        online_hint.setStyleSheet("color: #64748b; font-size: 11px; margin-left: 20px;")
        ex_layout.addWidget(self.online_cb)
        ex_layout.addWidget(online_hint)
        g_layout.addWidget(extraction_group)

        format_group = QGroupBox(self._t("grp_formatting"))
        f_form = QFormLayout(format_group)
        f_form.setSpacing(8)

        self.max_title_spin = QSpinBox()
        self.max_title_spin.setRange(30, 160)
        self.max_title_spin.setSuffix(self._t("set_chars_suffix"))
        f_form.addRow(self._t("set_max_title"), self.max_title_spin)

        self.underscores_cb = QCheckBox(self._t("set_underscores"))
        f_form.addRow("", self.underscores_cb)

        self.confirm_warn_cb = QCheckBox(self._t("set_confirm_warn"))
        f_form.addRow("", self.confirm_warn_cb)
        g_layout.addWidget(format_group)

        llm_group = QGroupBox(self._t("grp_llm", model=MODEL_DISPLAY_NAME))
        llm_layout = QVBoxLayout(llm_group)
        llm_layout.setSpacing(6)

        self.llm_enabled_cb = QCheckBox(self._t("set_llm_enable", model=MODEL_SHORT_NAME))
        self.llm_abstract_cb = QCheckBox(self._t("set_llm_abstract"))
        self.llm_extract_cb = QCheckBox(self._t("set_llm_extract"))
        llm_layout.addWidget(self.llm_enabled_cb)
        llm_layout.addWidget(self.llm_abstract_cb)
        llm_layout.addWidget(self.llm_extract_cb)

        self.model_status_lbl = QLabel()
        self.model_status_lbl.setWordWrap(True)
        self.model_status_lbl.setStyleSheet("font-size: 12px; padding: 4px 0;")
        llm_layout.addWidget(self.model_status_lbl)

        self.download_progress = QProgressBar()
        self.download_progress.setRange(0, 100)
        self.download_progress.hide()
        llm_layout.addWidget(self.download_progress)

        self.download_status_lbl = QLabel()
        self.download_status_lbl.setStyleSheet("color: #475569; font-size: 11px;")
        self.download_status_lbl.hide()
        llm_layout.addWidget(self.download_status_lbl)

        llm_btns = QHBoxLayout()
        self.download_btn = QPushButton(self._t("set_model_dl_btn", size=MODEL_SIZE_HINT))
        self.cancel_dl_btn = QPushButton(self._t("btn_cancel"))
        self.cancel_dl_btn.hide()
        self.pick_gguf_btn = QPushButton(self._t("set_pick_gguf"))
        self.delete_model_btn = QPushButton(self._t("set_delete_model"))
        llm_btns.addWidget(self.download_btn)
        llm_btns.addWidget(self.cancel_dl_btn)
        llm_btns.addWidget(self.pick_gguf_btn)
        llm_btns.addWidget(self.delete_model_btn)
        llm_btns.addStretch(1)
        llm_layout.addLayout(llm_btns)

        g_layout.addWidget(llm_group)
        g_layout.addStretch(1)
        tabs.addTab(general_tab, self._t("tab_general"))

        # --- Tab 2: Eigene Journal-Abkürzungen ---
        journals_tab = QWidget()
        j_layout = QVBoxLayout(journals_tab)
        j_layout.setSpacing(8)

        j_hint = QLabel(self._t("set_journals_hint"))
        j_hint.setWordWrap(True)
        j_hint.setStyleSheet("color: #475569; font-size: 12px;")
        j_layout.addWidget(j_hint)

        self.journal_table = QTableWidget(0, 2)
        self.journal_table.setHorizontalHeaderLabels(
            [self._t("set_journals_col1"), self._t("set_journals_col2")]
        )
        self.journal_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.journal_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.journal_table.verticalHeader().setVisible(False)
        j_layout.addWidget(self.journal_table, 1)

        j_btns = QHBoxLayout()
        add_j_btn = QPushButton(self._t("set_journals_add"))
        rem_j_btn = QPushButton(self._t("set_journals_rem"))
        j_btns.addWidget(add_j_btn)
        j_btns.addWidget(rem_j_btn)
        j_btns.addStretch(1)
        j_layout.addLayout(j_btns)

        add_j_btn.clicked.connect(self._on_add_journal_row)
        rem_j_btn.clicked.connect(self._on_remove_journal_rows)

        tabs.addTab(journals_tab, self._t("tab_journals"))
        root.addWidget(tabs, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton(self._t("btn_cancel"))
        self.save_btn = QPushButton(self._t("btn_save"))
        self.save_btn.setDefault(True)
        self.save_btn.setStyleSheet(
            "QPushButton { background: #2563eb; color: white; border: none; border-radius: 5px; "
            "padding: 7px 18px; font-weight: 600; }"
            "QPushButton:hover { background: #1d4ed8; }"
        )
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(self.save_btn)
        root.addLayout(btn_row)

        self.llm_enabled_cb.toggled.connect(self._sync_llm_controls)
        self.download_btn.clicked.connect(self._on_download_model)
        self.cancel_dl_btn.clicked.connect(self._on_cancel_download)
        self.pick_gguf_btn.clicked.connect(self._on_pick_gguf)
        self.delete_model_btn.clicked.connect(self._on_delete_model)
        cancel_btn.clicked.connect(self.reject)
        self.save_btn.clicked.connect(self._on_save)

    def _load_values(self) -> None:
        self.online_cb.setChecked(self.settings.online_doi_lookup)
        self.max_title_spin.setValue(self.settings.max_title_length)
        self.underscores_cb.setChecked(self.settings.use_underscores)
        self.confirm_warn_cb.setChecked(self.settings.confirm_on_warnings)
        self.llm_enabled_cb.setChecked(self.settings.local_llm_enabled)
        self.llm_abstract_cb.setChecked(self.settings.local_llm_use_abstract)
        self.llm_extract_cb.setChecked(self.settings.local_llm_extract_metadata)
        self._sync_llm_controls(self.settings.local_llm_enabled)
        self._refresh_model_status()

        self.journal_table.setRowCount(0)
        for full_name, abbr in sorted(self.custom_journals.items(), key=lambda kv: kv[0].lower()):
            row = self.journal_table.rowCount()
            self.journal_table.insertRow(row)
            self.journal_table.setItem(row, 0, QTableWidgetItem(full_name))
            self.journal_table.setItem(row, 1, QTableWidgetItem(abbr))

    def _sync_llm_controls(self, enabled: bool) -> None:
        self.llm_abstract_cb.setEnabled(enabled)
        self.llm_extract_cb.setEnabled(enabled)

    def _refresh_model_status(self) -> None:
        model_path = resolve_model_path(self.settings.local_llm_model_path)
        has_runtime = is_runtime_ready()
        ready = is_model_ready(self.settings.local_llm_model_path)

        if has_runtime and ready:
            size_gb = get_model_size_mb(self.settings.local_llm_model_path) / 1024.0
            self.model_status_lbl.setText(self._t("set_model_ready", gb=size_gb, path=model_path))
            self.model_status_lbl.setStyleSheet("color: #15803d; font-size: 12px;")
            self.download_btn.setEnabled(False)
            self.download_btn.setText(self._t("set_model_ready_btn"))
            self.delete_model_btn.setEnabled(True)
        elif ready and not has_runtime:
            self.model_status_lbl.setText(self._t("set_engine_missing"))
            self.model_status_lbl.setStyleSheet("color: #b45309; font-size: 12px;")
            self.download_btn.setEnabled(True)
            self.download_btn.setText(self._t("set_engine_dl_btn"))
            self.delete_model_btn.setEnabled(True)
        else:
            self.model_status_lbl.setText(self._t("set_model_missing", path=model_path))
            self.model_status_lbl.setStyleSheet("color: #475569; font-size: 12px;")
            self.download_btn.setEnabled(True)
            self.download_btn.setText(self._t("set_model_dl_btn", size=MODEL_SIZE_HINT))
            self.delete_model_btn.setEnabled(False)

    def _on_download_model(self) -> None:
        if self._download_thread and self._download_thread.isRunning():
            return
        target = resolve_model_path(self.settings.local_llm_model_path)
        self.download_btn.setEnabled(False)
        self.pick_gguf_btn.setEnabled(False)
        self.delete_model_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        self.cancel_dl_btn.show()
        self.download_progress.setValue(0)
        self.download_progress.show()
        self.download_status_lbl.setText(self._t("set_connecting"))
        self.download_status_lbl.show()

        self._download_thread = _ModelDownloadThread(target, lang=self.lang)
        self._download_thread.percent.connect(self._on_download_progress)
        self._download_thread.completed.connect(self._on_download_completed)
        self._download_thread.failed.connect(self._on_download_failed)
        self._download_thread.start()

    def _on_cancel_download(self) -> None:
        if self._download_thread and self._download_thread.isRunning():
            self._download_thread.cancel()
            self.download_status_lbl.setText(self._t("set_cancelling"))

    def _on_download_progress(self, pct: int, text: str) -> None:
        self.download_progress.setValue(pct)
        self.download_status_lbl.setText(text)

    def _on_download_completed(self, dest_path: str) -> None:
        self.cancel_dl_btn.hide()
        self.download_progress.hide()
        self.download_status_lbl.hide()
        self.pick_gguf_btn.setEnabled(True)
        self.save_btn.setEnabled(True)
        self._refresh_model_status()
        QMessageBox.information(
            self,
            self._t("set_dl_done_title"),
            self._t("set_dl_done_body", model=MODEL_DISPLAY_NAME, path=dest_path),
        )

    def _on_download_failed(self, msg: str) -> None:
        self.cancel_dl_btn.hide()
        self.download_progress.hide()
        self.download_status_lbl.hide()
        self.pick_gguf_btn.setEnabled(True)
        self.save_btn.setEnabled(True)
        self._refresh_model_status()
        if "abgebrochen" not in msg.lower() and "cancelled" not in msg.lower():
            QMessageBox.warning(self, self._t("set_dl_fail_title"), msg)

    def _on_pick_gguf(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            self._t("set_pick_gguf_title"),
            str(resolve_model_path(self.settings.local_llm_model_path).parent),
            "GGUF (*.gguf)",
        )
        if file_path:
            self.settings.local_llm_model_path = file_path
            self._refresh_model_status()

    def _on_delete_model(self) -> None:
        path = resolve_model_path(self.settings.local_llm_model_path)
        if not path.is_file():
            self._refresh_model_status()
            return
        ans = QMessageBox.question(
            self,
            self._t("set_del_model_title"),
            self._t("set_del_model_body", path=path),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            LocalTitleLLM.unload()
            try:
                path.unlink(missing_ok=True)
                self.settings.local_llm_model_path = ""
            except OSError as exc:
                QMessageBox.warning(self, self._t("set_del_err_title"), str(exc))
            self._refresh_model_status()

    def _on_add_journal_row(self) -> None:
        row = self.journal_table.rowCount()
        self.journal_table.insertRow(row)
        self.journal_table.setItem(row, 0, QTableWidgetItem(""))
        self.journal_table.setItem(row, 1, QTableWidgetItem(""))
        self.journal_table.editItem(self.journal_table.item(row, 0))

    def _on_remove_journal_rows(self) -> None:
        rows = sorted({idx.row() for idx in self.journal_table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.journal_table.removeRow(r)

    def _on_save(self) -> None:
        self.settings.online_doi_lookup = self.online_cb.isChecked()
        self.settings.max_title_length = int(self.max_title_spin.value())
        self.settings.use_underscores = self.underscores_cb.isChecked()
        self.settings.confirm_on_warnings = self.confirm_warn_cb.isChecked()
        self.settings.local_llm_enabled = self.llm_enabled_cb.isChecked()
        self.settings.local_llm_use_abstract = self.llm_abstract_cb.isChecked()
        self.settings.local_llm_extract_metadata = self.llm_extract_cb.isChecked()

        if not self.settings.local_llm_enabled:
            LocalTitleLLM.unload()

        mapping: dict[str, str] = {}
        for row in range(self.journal_table.rowCount()):
            k_item = self.journal_table.item(row, 0)
            v_item = self.journal_table.item(row, 1)
            k = k_item.text().strip() if k_item else ""
            v = v_item.text().strip() if v_item else ""
            if k and v:
                mapping[k] = v
        self.custom_journals = mapping
        self.accept()

    def closeEvent(self, event) -> None:
        if self._download_thread and self._download_thread.isRunning():
            self._download_thread.cancel()
            self._download_thread.wait(2000)
        super().closeEvent(event)

    def get_results(self) -> tuple[AppSettings, dict[str, str]]:
        return self.settings, self.custom_journals
