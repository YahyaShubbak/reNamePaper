"""Einstellungsdialog (Allgemein & KI, Formatierung/Personalisierung mit Live-Vorschau, Journal-Abkürzungen)."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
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

from ..formatter import build_filename, format_si_suffix
from ..i18n import norm_lang, tr
from ..local_llm import (
    DEFAULT_MODEL_KEY,
    LocalTitleLLM,
    download_llama_runtime,
    download_model,
    get_model_size_mb,
    get_model_spec,
    infer_model_short_name,
    is_model_ready,
    is_runtime_ready,
    normalize_model_key,
    resolve_model_path,
)
from ..models import AppSettings, DocumentType, PaperMetadata
from .styles import (
    apply_window_titlebar_theme,
    get_app_stylesheet,
    get_theme_palette,
    normalize_theme,
)

_SAMPLE_PAPER = PaperMetadata(
    doc_type=DocumentType.PAPER,
    year="2021",
    first_author="Ahrend",
    journal="J. Appl. Phys.",
    volume="129",
    pages="16525-16528",
    title="Stray fields above in-plane domains",
)
_SAMPLE_SI = PaperMetadata(
    doc_type=DocumentType.PAPER,
    year="2021",
    first_author="Ahrend",
    journal="J. Appl. Phys.",
    volume="129",
    pages="16525-16528",
    is_supplemental=True,
    title="Stray fields above in-plane domains",
)
_SAMPLE_BOOK = PaperMetadata(
    doc_type=DocumentType.BOOK,
    year="2003",
    first_author="Bergmann-Schaefer",
    title="Lehrbuch der Experimentalphysik 4",
    edition="Auf.2",
    language="de",
)
_SAMPLE_BOOK_EN = PaperMetadata(
    doc_type=DocumentType.BOOK,
    year="2018",
    first_author="Butt-Kappl",
    title="Surface and Interfacial Forces",
    edition="Auf.2",
    language="en",
)


class _ModelDownloadThread(QThread):
    percent = Signal(int, str)
    completed = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        target_path: Path,
        model_key: str = DEFAULT_MODEL_KEY,
        lang: str = "de",
    ) -> None:
        super().__init__()
        self.target_path = target_path
        self.model_key = normalize_model_key(model_key)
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
                model_key=self.model_key,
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
        self._initial_llm_cfg = (
            normalize_model_key(settings.local_llm_model),
            settings.local_llm_model_path.strip(),
        )

        self.setWindowTitle(self._t("settings_title"))
        self.setMinimumSize(660, 675)
        self.setModal(True)
        self._active_theme = normalize_theme(settings.theme)

        self._build_ui()
        self._load_values()
        self._apply_dialog_theme(self._active_theme)
        self._connect_format_preview_signals()
        self._update_format_preview()

    def _t(self, key: str, **kwargs) -> str:
        return tr(self.lang, key, **kwargs)

    def _apply_dialog_theme(self, theme: str) -> None:
        self._active_theme = normalize_theme(theme)
        self.setStyleSheet(get_app_stylesheet(self._active_theme))
        apply_window_titlebar_theme(self, self._active_theme)
        p = get_theme_palette(self._active_theme)
        if hasattr(self, "model_sources_lbl"):
            self.model_sources_lbl.setText(self._t("set_llm_sources", link_color=p["accent_text"]))
        if hasattr(self, "model_status_lbl"):
            self._refresh_model_status()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_window_titlebar_theme(self, self._active_theme)

    def _on_theme_preview_changed(self) -> None:
        selected = normalize_theme(self.theme_combo.currentData())
        self._apply_dialog_theme(selected)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        self.tabs = QTabWidget()

        # --- Tab 1: Allgemein & Lokales KI-Modell ---
        general_tab = QWidget()
        g_layout = QVBoxLayout(general_tab)
        g_layout.setSpacing(10)

        appearance_group = QGroupBox(self._t("grp_appearance"))
        app_form = QFormLayout(appearance_group)
        app_form.setSpacing(8)
        app_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.theme_combo = QComboBox()
        self.theme_combo.addItem(self._t("theme_light"), "light")
        self.theme_combo.addItem(self._t("theme_dark"), "dark")
        self.theme_combo.addItem(self._t("theme_system"), "system")
        self.theme_combo.setMaximumWidth(240)
        app_form.addRow(self._t("set_theme"), self.theme_combo)
        g_layout.addWidget(appearance_group)

        extraction_group = QGroupBox(self._t("grp_extraction"))
        ex_layout = QVBoxLayout(extraction_group)
        ex_layout.setSpacing(6)
        self.online_cb = QCheckBox(self._t("set_online_cb"))
        online_hint = QLabel(self._t("set_online_hint"))
        online_hint.setWordWrap(True)
        online_hint.setObjectName("mutedSmall")
        online_hint.setContentsMargins(22, 0, 0, 0)
        self.confirm_warn_cb = QCheckBox(self._t("set_confirm_warn"))
        ex_layout.addWidget(self.online_cb)
        ex_layout.addWidget(online_hint)
        ex_layout.addSpacing(4)
        ex_layout.addWidget(self.confirm_warn_cb)
        g_layout.addWidget(extraction_group)

        initial_spec = get_model_spec(self.settings.local_llm_model)
        self.llm_group = QGroupBox(self._t("grp_llm", model=initial_spec.display_name))
        llm_layout = QVBoxLayout(self.llm_group)
        llm_layout.setSpacing(7)

        self.llm_enabled_cb = QCheckBox(self._t("set_llm_enable", model=initial_spec.short_name))
        self.llm_abstract_cb = QCheckBox(self._t("set_llm_abstract"))
        self.llm_extract_cb = QCheckBox(self._t("set_llm_extract"))
        llm_layout.addWidget(self.llm_enabled_cb)

        model_row = QHBoxLayout()
        model_row.setSpacing(8)
        model_lbl = QLabel(self._t("set_llm_model"))
        self.model_preset_combo = QComboBox()
        self.model_preset_combo.addItem(self._t("llm_model_2b"), "qwen3.5-2b")
        self.model_preset_combo.addItem(self._t("llm_model_4b"), "qwen3.5-4b")
        model_row.addWidget(model_lbl)
        model_row.addWidget(self.model_preset_combo, 1)
        llm_layout.addLayout(model_row)

        self.model_ram_hint_lbl = QLabel(self._t("set_llm_4b_ram_notice"))
        self.model_ram_hint_lbl.setWordWrap(True)
        self.model_ram_hint_lbl.setObjectName("warningBanner")
        self.model_ram_hint_lbl.hide()
        llm_layout.addWidget(self.model_ram_hint_lbl)

        llm_layout.addWidget(self.llm_abstract_cb)
        llm_layout.addWidget(self.llm_extract_cb)

        self.model_status_lbl = QLabel()
        self.model_status_lbl.setWordWrap(True)
        self.model_status_lbl.setContentsMargins(0, 4, 0, 0)
        llm_layout.addWidget(self.model_status_lbl)

        link_color = get_theme_palette(self._active_theme)["accent_text"]
        self.model_sources_lbl = QLabel(self._t("set_llm_sources", link_color=link_color))
        self.model_sources_lbl.setWordWrap(True)
        self.model_sources_lbl.setOpenExternalLinks(True)
        self.model_sources_lbl.setObjectName("mutedSmall")
        self.model_sources_lbl.setContentsMargins(0, 0, 0, 4)
        llm_layout.addWidget(self.model_sources_lbl)

        self.download_progress = QProgressBar()
        self.download_progress.setRange(0, 100)
        self.download_progress.hide()
        llm_layout.addWidget(self.download_progress)

        self.download_status_lbl = QLabel()
        self.download_status_lbl.setObjectName("subSmall")
        self.download_status_lbl.hide()
        llm_layout.addWidget(self.download_status_lbl)

        llm_btns = QHBoxLayout()
        size_hint = initial_spec.size_hint_en if self.lang == "en" else initial_spec.size_hint_de
        self.download_btn = QPushButton(self._t("set_model_dl_btn", size=size_hint))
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

        g_layout.addWidget(self.llm_group)
        g_layout.addStretch(1)
        self.tabs.addTab(general_tab, self._t("tab_general"))

        # --- Tab 2: Formatierung / Personalisierung ---
        fmt_tab = QWidget()
        fmt_layout = QVBoxLayout(fmt_tab)
        fmt_layout.setSpacing(10)

        struct_group = QGroupBox(self._t("grp_structure"))
        s_form = QFormLayout(struct_group)
        s_form.setSpacing(8)
        s_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.field_order_combo = QComboBox()
        self.field_order_combo.addItem(self._t("ord_year_first"), "year_first")
        self.field_order_combo.addItem(self._t("ord_author_first"), "author_first")
        self.field_order_combo.addItem(self._t("ord_title_before_journal"), "title_before_journal")
        s_form.addRow(self._t("set_field_order"), self.field_order_combo)

        fields_row_widget = QWidget()
        fields_row = QHBoxLayout(fields_row_widget)
        fields_row.setContentsMargins(0, 2, 0, 2)
        fields_row.setSpacing(12)
        self.inc_year_cb = QCheckBox(self._t("fld_year"))
        self.inc_author_cb = QCheckBox(self._t("fld_author"))
        self.inc_journal_cb = QCheckBox(self._t("fld_journal"))
        self.inc_volume_cb = QCheckBox(self._t("fld_volume"))
        self.inc_pages_cb = QCheckBox(self._t("fld_pages"))
        self.inc_title_cb = QCheckBox(self._t("fld_title"))
        for cb in (
            self.inc_year_cb,
            self.inc_author_cb,
            self.inc_journal_cb,
            self.inc_volume_cb,
            self.inc_pages_cb,
            self.inc_title_cb,
        ):
            fields_row.addWidget(cb)
        fields_row.addStretch(1)
        s_form.addRow(self._t("set_paper_fields"), fields_row_widget)

        self.separator_combo = QComboBox()
        self.separator_combo.addItem(self._t("sep_dash"), "-")
        self.separator_combo.addItem(self._t("sep_underscore"), "_")
        self.separator_combo.addItem(self._t("sep_space"), " ")
        self.separator_combo.addItem(self._t("sep_spaced_dash"), " - ")
        self.separator_combo.setMaximumWidth(260)
        s_form.addRow(self._t("set_separator"), self.separator_combo)
        fmt_layout.addWidget(struct_group)

        details_group = QGroupBox(self._t("grp_details"))
        d_form = QFormLayout(details_group)
        d_form.setSpacing(8)
        d_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.pages_format_combo = QComboBox()
        self.pages_format_combo.addItem(self._t("pages_full"), "full")
        self.pages_format_combo.addItem(self._t("pages_first"), "first")
        self.pages_format_combo.setMaximumWidth(280)
        d_form.addRow(self._t("set_pages_format"), self.pages_format_combo)

        title_len_row_widget = QWidget()
        title_len_row = QHBoxLayout(title_len_row_widget)
        title_len_row.setContentsMargins(0, 0, 0, 0)
        title_len_row.setSpacing(12)

        self.max_title_spin = QSpinBox()
        self.max_title_spin.setRange(30, 160)
        self.max_title_spin.setMaximumWidth(140)
        self.max_title_spin.setSuffix(self._t("set_chars_suffix"))
        self.max_title_spin.setToolTip(self._t("set_max_title_tip"))

        self.always_abstract_cb = QCheckBox(self._t("set_always_abstract_title"))
        self.always_abstract_cb.setToolTip(self._t("set_always_abstract_title_tip"))

        title_len_row.addWidget(self.max_title_spin)
        title_len_row.addWidget(self.always_abstract_cb)
        title_len_row.addStretch(1)
        d_form.addRow(self._t("set_max_title"), title_len_row_widget)

        edition_row_widget = QWidget()
        edition_row = QHBoxLayout(edition_row_widget)
        edition_row.setContentsMargins(0, 0, 0, 0)
        edition_row.setSpacing(8)
        edition_tip = self._t("set_edition_auto_tip")

        ed_de_lbl = QLabel(self._t("set_edition_de"))
        ed_de_lbl.setObjectName("subBold")
        self.edition_format_combo = QComboBox()
        self.edition_format_combo.addItem(self._t("ed_auf"), "Auf.")
        self.edition_format_combo.addItem(self._t("ed_aufl"), "Aufl.")
        self.edition_format_combo.addItem(self._t("ed_ed"), "Ed.")
        self.edition_format_combo.addItem(self._t("ed_omit"), "omit")
        self.edition_format_combo.setMinimumWidth(105)
        self.edition_format_combo.setMaximumWidth(125)
        self.edition_format_combo.setToolTip(edition_tip)

        ed_en_lbl = QLabel(self._t("set_edition_en"))
        ed_en_lbl.setObjectName("subBold")
        self.edition_format_en_combo = QComboBox()
        self.edition_format_en_combo.addItem(self._t("ed_ed"), "Ed.")
        self.edition_format_en_combo.addItem(self._t("ed_auf"), "Auf.")
        self.edition_format_en_combo.addItem(self._t("ed_aufl"), "Aufl.")
        self.edition_format_en_combo.addItem(self._t("ed_omit"), "omit")
        self.edition_format_en_combo.setMinimumWidth(105)
        self.edition_format_en_combo.setMaximumWidth(125)
        self.edition_format_en_combo.setToolTip(edition_tip)

        ed_auto_lbl = QLabel(self._t("set_edition_auto_hint"))
        ed_auto_lbl.setObjectName("mutedSmall")
        ed_auto_lbl.setToolTip(edition_tip)

        edition_row.addWidget(ed_de_lbl)
        edition_row.addWidget(self.edition_format_combo)
        edition_row.addSpacing(8)
        edition_row.addWidget(ed_en_lbl)
        edition_row.addWidget(self.edition_format_en_combo)
        edition_row.addSpacing(4)
        edition_row.addWidget(ed_auto_lbl)
        edition_row.addStretch(1)
        d_form.addRow(self._t("set_edition_format"), edition_row_widget)

        self.si_suffix_combo = QComboBox()
        self.si_suffix_combo.setEditable(True)
        for preset in ("_SI", "-SI", "_Supp", "-Supp", "_ESI", "_supl"):
            self.si_suffix_combo.addItem(preset, preset)
        self.si_suffix_combo.setMaximumWidth(160)
        self.si_suffix_combo.setToolTip(self._t("set_si_suffix_tip"))
        d_form.addRow(self._t("set_si_suffix"), self.si_suffix_combo)

        self.underscores_cb = QCheckBox(self._t("set_underscores"))
        d_form.addRow("", self.underscores_cb)

        self.strip_dots_cb = QCheckBox(self._t("set_strip_dots"))
        d_form.addRow("", self.strip_dots_cb)
        fmt_layout.addWidget(details_group)

        preview_group = QGroupBox(self._t("grp_preview"))
        p_layout = QVBoxLayout(preview_group)
        p_layout.setSpacing(6)

        preview_box = QFrame()
        preview_box.setObjectName("previewBox")
        pb_form = QFormLayout(preview_box)
        pb_form.setContentsMargins(10, 8, 10, 8)
        pb_form.setSpacing(4)

        self.preview_paper_lbl = QLabel()
        self.preview_paper_lbl.setWordWrap(True)
        self.preview_paper_lbl.setObjectName("previewPaper")
        self.preview_paper_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.preview_si_lbl = QLabel()
        self.preview_si_lbl.setWordWrap(True)
        self.preview_si_lbl.setObjectName("previewBook")
        self.preview_si_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.preview_book_lbl = QLabel()
        self.preview_book_lbl.setWordWrap(True)
        self.preview_book_lbl.setObjectName("previewBook")
        self.preview_book_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.preview_book_en_lbl = QLabel()
        self.preview_book_en_lbl.setWordWrap(True)
        self.preview_book_en_lbl.setObjectName("previewBook")
        self.preview_book_en_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        p_lbl = QLabel(self._t("prev_paper"))
        p_lbl.setObjectName("mutedText")
        si_lbl = QLabel(self._t("prev_si"))
        si_lbl.setObjectName("mutedText")
        b_lbl = QLabel(self._t("prev_book"))
        b_lbl.setObjectName("mutedText")
        b_en_lbl = QLabel(self._t("prev_book_en"))
        b_en_lbl.setObjectName("mutedText")
        pb_form.addRow(p_lbl, self.preview_paper_lbl)
        pb_form.addRow(si_lbl, self.preview_si_lbl)
        pb_form.addRow(b_lbl, self.preview_book_lbl)
        pb_form.addRow(b_en_lbl, self.preview_book_en_lbl)
        p_layout.addWidget(preview_box)

        reset_row = QHBoxLayout()
        reset_row.addStretch(1)
        self.reset_format_btn = QPushButton(self._t("btn_reset_format"))
        self.reset_format_btn.clicked.connect(self._on_reset_formatting)
        reset_row.addWidget(self.reset_format_btn)
        p_layout.addLayout(reset_row)

        fmt_layout.addWidget(preview_group)
        fmt_layout.addStretch(1)
        self.tabs.addTab(fmt_tab, self._t("tab_formatting"))

        # --- Tab 3: Journal-Abkürzungen (wächst automatisch mit geladenen Papern) ---
        journals_tab = QWidget()
        j_layout = QVBoxLayout(journals_tab)
        j_layout.setSpacing(8)

        j_hint = QLabel(self._t("set_journals_hint"))
        j_hint.setWordWrap(True)
        j_hint.setObjectName("subText")
        j_layout.addWidget(j_hint)

        filter_row = QHBoxLayout()
        self.journal_filter_edit = QLineEdit()
        self.journal_filter_edit.setPlaceholderText(self._t("set_journals_filter_ph"))
        self.journal_filter_edit.setClearButtonEnabled(True)
        self.journal_count_lbl = QLabel()
        self.journal_count_lbl.setObjectName("mutedText")
        filter_row.addWidget(self.journal_filter_edit, 1)
        filter_row.addWidget(self.journal_count_lbl)
        j_layout.addLayout(filter_row)

        self.journal_table = QTableWidget(0, 2)
        self.journal_table.setHorizontalHeaderLabels(
            [self._t("set_journals_col1"), self._t("set_journals_col2")]
        )
        self.journal_table.setAlternatingRowColors(True)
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

        self.journal_filter_edit.textChanged.connect(self._on_filter_journals)
        add_j_btn.clicked.connect(self._on_add_journal_row)
        rem_j_btn.clicked.connect(self._on_remove_journal_rows)

        self.tabs.addTab(journals_tab, self._t("tab_journals"))
        root.addWidget(self.tabs, 1)

        # --- Dialog-Buttons unten ---
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton(self._t("btn_cancel"))
        self.save_btn = QPushButton(self._t("btn_save"))
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.setDefault(True)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(self.save_btn)
        root.addLayout(btn_row)

        self.theme_combo.currentIndexChanged.connect(self._on_theme_preview_changed)
        self.llm_enabled_cb.toggled.connect(self._sync_llm_controls)
        self.model_preset_combo.currentIndexChanged.connect(self._on_model_preset_changed)
        self.download_btn.clicked.connect(self._on_download_model)
        self.cancel_dl_btn.clicked.connect(self._on_cancel_download)
        self.pick_gguf_btn.clicked.connect(self._on_pick_gguf)
        self.delete_model_btn.clicked.connect(self._on_delete_model)
        cancel_btn.clicked.connect(self.reject)
        self.save_btn.clicked.connect(self._on_save)

    @staticmethod
    def _set_combo_by_data(combo: QComboBox, value: str) -> None:
        idx = combo.findData(value)
        combo.setCurrentIndex(idx if idx >= 0 else 0)

    def _load_values(self) -> None:
        s = self.settings
        self.theme_combo.blockSignals(True)
        self._set_combo_by_data(self.theme_combo, normalize_theme(s.theme))
        self.theme_combo.blockSignals(False)
        self.online_cb.setChecked(s.online_doi_lookup)
        self.confirm_warn_cb.setChecked(s.confirm_on_warnings)
        self.llm_enabled_cb.setChecked(s.local_llm_enabled)
        self.model_preset_combo.blockSignals(True)
        self._set_combo_by_data(self.model_preset_combo, normalize_model_key(s.local_llm_model))
        self.model_preset_combo.blockSignals(False)
        self.llm_abstract_cb.setChecked(s.local_llm_use_abstract)
        self.llm_extract_cb.setChecked(s.local_llm_extract_metadata)
        self._sync_llm_controls(s.local_llm_enabled)
        self._update_llm_labels()
        self._refresh_model_status()

        self._set_combo_by_data(self.field_order_combo, s.field_order)
        self._set_combo_by_data(self.separator_combo, s.field_separator)
        self._set_combo_by_data(self.pages_format_combo, s.pages_format)
        self._set_combo_by_data(self.edition_format_combo, s.edition_format)
        self._set_combo_by_data(self.edition_format_en_combo, s.edition_format_en)
        self.si_suffix_combo.setCurrentText(format_si_suffix(s.si_suffix))
        self.max_title_spin.setValue(s.max_title_length)
        self.always_abstract_cb.setChecked(s.always_summarize_from_abstract)
        self.underscores_cb.setChecked(s.use_underscores)
        self.strip_dots_cb.setChecked(s.journal_strip_dots)
        self.inc_year_cb.setChecked(s.include_year)
        self.inc_author_cb.setChecked(s.include_author)
        self.inc_journal_cb.setChecked(s.include_journal)
        self.inc_volume_cb.setChecked(s.include_volume)
        self.inc_pages_cb.setChecked(s.include_pages)
        self.inc_title_cb.setChecked(s.include_title)
        self._sync_format_controls()

        self.journal_table.setRowCount(0)
        for full_name, abbr in sorted(self.custom_journals.items(), key=lambda kv: kv[0].lower()):
            row = self.journal_table.rowCount()
            self.journal_table.insertRow(row)
            self.journal_table.setItem(row, 0, QTableWidgetItem(full_name))
            self.journal_table.setItem(row, 1, QTableWidgetItem(abbr))
        self._update_journal_count()

    def _connect_format_preview_signals(self) -> None:
        for combo in (
            self.field_order_combo,
            self.separator_combo,
            self.pages_format_combo,
            self.edition_format_combo,
            self.edition_format_en_combo,
        ):
            combo.currentIndexChanged.connect(self._update_format_preview)
        self.si_suffix_combo.currentTextChanged.connect(self._update_format_preview)
        self.max_title_spin.valueChanged.connect(self._update_format_preview)
        for cb in (
            self.inc_year_cb,
            self.inc_author_cb,
            self.inc_journal_cb,
            self.inc_volume_cb,
            self.inc_pages_cb,
            self.inc_title_cb,
            self.always_abstract_cb,
            self.underscores_cb,
            self.strip_dots_cb,
        ):
            cb.toggled.connect(self._on_format_checkbox_toggled)

    def _on_format_checkbox_toggled(self) -> None:
        self._sync_format_controls()
        self._update_format_preview()

    def _sync_format_controls(self) -> None:
        self.pages_format_combo.setEnabled(self.inc_pages_cb.isChecked())
        self.strip_dots_cb.setEnabled(self.inc_journal_cb.isChecked())
        title_on = self.inc_title_cb.isChecked()
        self.max_title_spin.setEnabled(title_on)
        self.always_abstract_cb.setEnabled(title_on and self.llm_enabled_cb.isChecked())

    def _selected_model_key(self) -> str:
        return normalize_model_key(self.model_preset_combo.currentData())

    def _on_model_preset_changed(self) -> None:
        # Beim Wechsel des Modell-Presets ggf. zuvor gewählten Custom-GGUF-Pfad zurücksetzen
        self.settings.local_llm_model = self._selected_model_key()
        self.settings.local_llm_model_path = ""
        self._update_llm_labels()
        self._refresh_model_status()

    def _update_llm_labels(self) -> None:
        model_key = self._selected_model_key()
        spec = get_model_spec(model_key)
        short_name = infer_model_short_name(self.settings.local_llm_model_path, model_key)
        display_name = short_name if self.settings.local_llm_model_path.strip() else spec.display_name
        self.llm_group.setTitle(self._t("grp_llm", model=display_name))
        self.llm_enabled_cb.setText(self._t("set_llm_enable", model=short_name))
        is_4b = (model_key == "qwen3.5-4b") or ("qwen3.5-4b" in self.settings.local_llm_model_path.lower())
        self.model_ram_hint_lbl.setVisible(is_4b)

    def _build_draft_settings(self) -> AppSettings:
        draft = deepcopy(self.settings)
        draft.theme = normalize_theme(self.theme_combo.currentData())
        draft.local_llm_model = self._selected_model_key()
        draft.field_order = self.field_order_combo.currentData() or "year_first"
        draft.field_separator = self.separator_combo.currentData() or "-"
        draft.pages_format = self.pages_format_combo.currentData() or "full"
        draft.edition_format = self.edition_format_combo.currentData() or "Auf."
        draft.edition_format_en = self.edition_format_en_combo.currentData() or "Ed."
        draft.si_suffix = format_si_suffix(self.si_suffix_combo.currentText())
        draft.max_title_length = int(self.max_title_spin.value())
        draft.always_summarize_from_abstract = self.always_abstract_cb.isChecked()
        draft.use_underscores = self.underscores_cb.isChecked()
        draft.journal_strip_dots = self.strip_dots_cb.isChecked()
        draft.include_year = self.inc_year_cb.isChecked()
        draft.include_author = self.inc_author_cb.isChecked()
        draft.include_journal = self.inc_journal_cb.isChecked()
        draft.include_volume = self.inc_volume_cb.isChecked()
        draft.include_pages = self.inc_pages_cb.isChecked()
        draft.include_title = self.inc_title_cb.isChecked()
        return draft

    def _update_format_preview(self) -> None:
        draft = self._build_draft_settings()
        paper_prev = build_filename(_SAMPLE_PAPER, draft) or "—"
        si_prev = build_filename(_SAMPLE_SI, draft) or "—"
        book_de_prev = build_filename(_SAMPLE_BOOK, draft) or "—"
        book_en_prev = build_filename(_SAMPLE_BOOK_EN, draft) or "—"
        self.preview_paper_lbl.setText(paper_prev)
        self.preview_si_lbl.setText(si_prev)
        self.preview_book_lbl.setText(book_de_prev)
        self.preview_book_en_lbl.setText(book_en_prev)

    def _on_reset_formatting(self) -> None:
        defaults = AppSettings()
        self._set_combo_by_data(self.field_order_combo, defaults.field_order)
        self._set_combo_by_data(self.separator_combo, defaults.field_separator)
        self._set_combo_by_data(self.pages_format_combo, defaults.pages_format)
        self._set_combo_by_data(self.edition_format_combo, defaults.edition_format)
        self._set_combo_by_data(self.edition_format_en_combo, defaults.edition_format_en)
        self.si_suffix_combo.setCurrentText(defaults.si_suffix)
        self.max_title_spin.setValue(defaults.max_title_length)
        self.always_abstract_cb.setChecked(defaults.always_summarize_from_abstract)
        self.underscores_cb.setChecked(defaults.use_underscores)
        self.strip_dots_cb.setChecked(defaults.journal_strip_dots)
        self.inc_year_cb.setChecked(defaults.include_year)
        self.inc_author_cb.setChecked(defaults.include_author)
        self.inc_journal_cb.setChecked(defaults.include_journal)
        self.inc_volume_cb.setChecked(defaults.include_volume)
        self.inc_pages_cb.setChecked(defaults.include_pages)
        self.inc_title_cb.setChecked(defaults.include_title)
        self._sync_format_controls()
        self._update_format_preview()

    def _sync_llm_controls(self, enabled: bool) -> None:
        dl_active = bool(self._download_thread and self._download_thread.isRunning())
        self.model_preset_combo.setEnabled(enabled and not dl_active)
        self.llm_abstract_cb.setEnabled(enabled)
        self.llm_extract_cb.setEnabled(enabled)
        if hasattr(self, "always_abstract_cb"):
            self._sync_format_controls()

    def _refresh_model_status(self) -> None:
        model_key = self._selected_model_key()
        spec = get_model_spec(model_key)
        model_path = resolve_model_path(self.settings.local_llm_model_path, model_key)
        has_runtime = is_runtime_ready()
        ready = is_model_ready(self.settings.local_llm_model_path, model_key)
        size_hint = spec.size_hint_en if self.lang == "en" else spec.size_hint_de
        p = get_theme_palette(self._active_theme)

        if has_runtime and ready:
            size_gb = get_model_size_mb(self.settings.local_llm_model_path, model_key) / 1024.0
            self.model_status_lbl.setText(self._t("set_model_ready", gb=size_gb, path=model_path))
            self.model_status_lbl.setStyleSheet(f"color: {p['llm_ready_fg']}; font-size: 12px;")
            self.download_btn.setEnabled(False)
            self.download_btn.setText(self._t("set_model_ready_btn"))
            self.delete_model_btn.setEnabled(True)
        elif ready and not has_runtime:
            self.model_status_lbl.setText(self._t("set_engine_missing"))
            self.model_status_lbl.setStyleSheet(f"color: {p['llm_missing_fg']}; font-size: 12px;")
            self.download_btn.setEnabled(True)
            self.download_btn.setText(self._t("set_engine_dl_btn"))
            self.delete_model_btn.setEnabled(True)
        else:
            self.model_status_lbl.setText(self._t("set_model_missing", path=model_path))
            self.model_status_lbl.setStyleSheet(f"color: {p['text_sub']}; font-size: 12px;")
            self.download_btn.setEnabled(True)
            self.download_btn.setText(self._t("set_model_dl_btn", size=size_hint))
            self.delete_model_btn.setEnabled(False)

    def _on_download_model(self) -> None:
        if self._download_thread and self._download_thread.isRunning():
            return
        model_key = self._selected_model_key()
        target = resolve_model_path(self.settings.local_llm_model_path, model_key)
        self.download_btn.setEnabled(False)
        self.model_preset_combo.setEnabled(False)
        self.pick_gguf_btn.setEnabled(False)
        self.delete_model_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        self.cancel_dl_btn.show()
        self.download_progress.setValue(0)
        self.download_progress.show()
        self.download_status_lbl.setText(self._t("set_connecting"))
        self.download_status_lbl.show()

        self._download_thread = _ModelDownloadThread(target, model_key=model_key, lang=self.lang)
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
        self._sync_llm_controls(self.llm_enabled_cb.isChecked())
        self._refresh_model_status()
        spec = get_model_spec(self._selected_model_key())
        QMessageBox.information(
            self,
            self._t("set_dl_done_title"),
            self._t("set_dl_done_body", model=spec.display_name, path=dest_path),
        )

    def _on_download_failed(self, msg: str) -> None:
        self.cancel_dl_btn.hide()
        self.download_progress.hide()
        self.download_status_lbl.hide()
        self.pick_gguf_btn.setEnabled(True)
        self.save_btn.setEnabled(True)
        self._sync_llm_controls(self.llm_enabled_cb.isChecked())
        self._refresh_model_status()
        if "abgebrochen" not in msg.lower() and "cancelled" not in msg.lower():
            QMessageBox.warning(self, self._t("set_dl_fail_title"), msg)

    def _on_pick_gguf(self) -> None:
        model_key = self._selected_model_key()
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            self._t("set_pick_gguf_title"),
            str(resolve_model_path(self.settings.local_llm_model_path, model_key).parent),
            "GGUF (*.gguf)",
        )
        if file_path:
            self.settings.local_llm_model_path = file_path
            self._update_llm_labels()
            self._refresh_model_status()

    def _on_delete_model(self) -> None:
        model_key = self._selected_model_key()
        path = resolve_model_path(self.settings.local_llm_model_path, model_key)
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
            self._update_llm_labels()
            self._refresh_model_status()

    def _on_filter_journals(self, text: str) -> None:
        needle = text.strip().lower()
        visible = 0
        for row in range(self.journal_table.rowCount()):
            k_item = self.journal_table.item(row, 0)
            v_item = self.journal_table.item(row, 1)
            k = (k_item.text() if k_item else "").lower()
            v = (v_item.text() if v_item else "").lower()
            hide = bool(needle) and (needle not in k and needle not in v)
            self.journal_table.setRowHidden(row, hide)
            if not hide:
                visible += 1
        self._update_journal_count(visible if needle else None)

    def _update_journal_count(self, visible: int | None = None) -> None:
        total = self.journal_table.rowCount()
        if visible is not None and visible != total:
            self.journal_count_lbl.setText(f"{visible} / {self._t('set_journals_count', n=total)}")
        else:
            self.journal_count_lbl.setText(self._t("set_journals_count", n=total))

    def _on_add_journal_row(self) -> None:
        if self.journal_filter_edit.text():
            self.journal_filter_edit.clear()
        row = self.journal_table.rowCount()
        self.journal_table.insertRow(row)
        self.journal_table.setItem(row, 0, QTableWidgetItem(""))
        self.journal_table.setItem(row, 1, QTableWidgetItem(""))
        self.journal_table.scrollToBottom()
        self.journal_table.editItem(self.journal_table.item(row, 0))
        self._update_journal_count()

    def _on_remove_journal_rows(self) -> None:
        rows = sorted({idx.row() for idx in self.journal_table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.journal_table.removeRow(r)
        self._update_journal_count()

    def _on_save(self) -> None:
        updated = self._build_draft_settings()
        updated.online_doi_lookup = self.online_cb.isChecked()
        updated.confirm_on_warnings = self.confirm_warn_cb.isChecked()
        updated.local_llm_enabled = self.llm_enabled_cb.isChecked()
        updated.local_llm_model = self._selected_model_key()
        updated.local_llm_use_abstract = self.llm_abstract_cb.isChecked()
        updated.local_llm_extract_metadata = self.llm_extract_cb.isChecked()
        self.settings = updated

        new_llm_cfg = (
            normalize_model_key(self.settings.local_llm_model),
            self.settings.local_llm_model_path.strip(),
        )
        if not self.settings.local_llm_enabled or new_llm_cfg != self._initial_llm_cfg:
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
