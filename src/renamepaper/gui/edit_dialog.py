"""Dialog zum Bearbeiten einzelner Metadaten-Felder (Paper & Buch, DE/EN) und des Zieldateinamens."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..formatter import build_filename
from ..i18n import format_metadata_warnings, localize_source, norm_lang, tr
from ..local_llm import (
    LocalTitleLLM,
    is_model_ready,
    is_runtime_ready,
    ram_shortage,
    take_ai_failure,
    take_token_limit_state,
)
from ..models import AppSettings, DocumentType, PaperItem, PaperMetadata, normalize_edition
from ..title_shortener import summarize_title_detailed
from .background import run_in_background
from .styles import apply_window_titlebar_theme, get_app_stylesheet, get_theme_palette


def _missing_field_style(theme: str) -> str:
    p = get_theme_palette(theme)
    return (
        f"QLineEdit {{ border: 1.5px solid {p['missing_border']}; background-color: {p['missing_bg']}; "
        f"color: {p['missing_fg']}; border-radius: 4px; padding: 5px 8px; }}"
    )


def _normal_field_style(theme: str) -> str:
    p = get_theme_palette(theme)
    return (
        f"QLineEdit {{ border: 1px solid {p['border_input']}; background-color: {p['bg_input']}; "
        f"color: {p['text_primary']}; border-radius: 4px; padding: 5px 8px; }}"
        f"QLineEdit:focus {{ border: 1.5px solid {p['accent']}; }}"
    )


def _preview_readonly_style(theme: str) -> str:
    p = get_theme_palette(theme)
    return (
        f"QLineEdit {{ background: {p['bg_readonly']}; border: 1px solid {p['border_input']}; "
        f"border-radius: 4px; padding: 7px 10px; font-weight: 600; color: {p['text_primary']}; }}"
    )


def _preview_editable_style(theme: str) -> str:
    p = get_theme_palette(theme)
    return (
        f"QLineEdit {{ background: {p['bg_input']}; border: 1.5px solid {p['accent']}; "
        f"border-radius: 4px; padding: 7px 10px; font-weight: 600; color: {p['text_primary']}; }}"
    )


class EditPaperDialog(QDialog):
    """Ermöglicht das Nachpflegen fehlender Felder (Paper oder Buch) oder direktes Anpassen des Dateinamens."""

    def __init__(
        self,
        item: PaperItem,
        settings: AppSettings,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._finished = False
        self.item = item
        self.settings = settings
        self.lang = norm_lang(settings.language)
        self.edited_metadata: PaperMetadata = deepcopy(item.metadata)
        self._initial_journal: str = self.edited_metadata.journal.strip()
        self._journal_key: str = (self.edited_metadata.journal_full or self.edited_metadata.journal).strip()
        self._user_toggled_remember: bool = False
        self.remember_journal_mapping: tuple[str, str] | None = None

        self.setWindowTitle(self._t("edit_title"))
        self.setMinimumWidth(640)
        self.setModal(True)
        self.setStyleSheet(get_app_stylesheet(settings.theme))
        apply_window_titlebar_theme(self, settings.theme)

        self._build_ui()
        self._load_values()
        self._connect_signals()
        self._apply_doc_type_visibility()
        self._refresh_preview()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_window_titlebar_theme(self, self.settings.theme)

    def _t(self, key: str, **kwargs) -> str:
        return tr(self.lang, key, **kwargs)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(12)
        root.setContentsMargins(18, 16, 18, 16)

        header = QFrame()
        header.setObjectName("dialogHeader")
        h_layout = QVBoxLayout(header)
        h_layout.setContentsMargins(10, 8, 10, 8)
        h_layout.setSpacing(3)

        orig_lbl = QLabel(self._t("edit_orig_file", name=self.item.current_path.name))
        orig_lbl.setWordWrap(True)
        h_layout.addWidget(orig_lbl)

        unknown = "Unknown" if self.lang == "en" else "Unbekannt"
        source_parts = [self._t("edit_source", src=localize_source(self.lang, self.edited_metadata.source) or unknown)]
        if self.edited_metadata.page_count:
            source_parts.append(self._t("edit_pages_count", n=self.edited_metadata.page_count))
        if self.edited_metadata.doi:
            source_parts.append(f"DOI: {self.edited_metadata.doi}")
        if self.edited_metadata.isbn:
            source_parts.append(f"ISBN: {self.edited_metadata.isbn}")
        if self.edited_metadata.paired_main_path:
            source_parts.append(self._t("si_paired_with", name=Path(self.edited_metadata.paired_main_path).name))
        if self.edited_metadata.title_summarized_by:
            source_parts.append(self._t("edit_shortener", by=self.edited_metadata.title_summarized_by))
        if self.edited_metadata.abstract:
            source_parts.append(self._t("edit_abstract_found"))
        meta_lbl = QLabel("  ·  ".join(source_parts))
        meta_lbl.setObjectName("subText")
        meta_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        h_layout.addWidget(meta_lbl)
        root.addWidget(header)

        self.warning_banner = QLabel()
        self.warning_banner.setWordWrap(True)
        self.warning_banner.setObjectName("warningBanner")
        root.addWidget(self.warning_banner)

        form = QFormLayout()
        form.setSpacing(8)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        doc_type_row_w = QWidget()
        doc_type_row = QHBoxLayout(doc_type_row_w)
        doc_type_row.setContentsMargins(0, 0, 0, 0)
        doc_type_row.setSpacing(12)
        self.doc_type_combo = QComboBox()
        self.doc_type_combo.addItem(self._t("edit_type_paper"), DocumentType.PAPER)
        self.doc_type_combo.addItem(self._t("edit_type_book"), DocumentType.BOOK)
        self.doc_type_combo.addItem(self._t("edit_type_document"), DocumentType.DOCUMENT)
        self.is_si_cb = QCheckBox(self._t("edit_is_si"))
        doc_type_row.addWidget(self.doc_type_combo, 1)
        doc_type_row.addWidget(self.is_si_cb)
        form.addRow(self._t("edit_doc_type"), doc_type_row_w)

        self.year_lbl = QLabel(self._t("edit_year"))
        self.year_edit = QLineEdit()
        self.year_edit.setPlaceholderText(self._t("edit_year_ph"))
        self.year_edit.setMaximumWidth(140)
        form.addRow(self.year_lbl, self.year_edit)

        self.author_lbl = QLabel(self._t("edit_author_paper"))
        self.author_edit = QLineEdit()
        self.author_edit.setPlaceholderText(self._t("edit_author_ph"))
        form.addRow(self.author_lbl, self.author_edit)

        self.journal_lbl = QLabel(self._t("edit_journal"))
        self.journal_container = QWidget()
        journal_box = QVBoxLayout(self.journal_container)
        journal_box.setContentsMargins(0, 0, 0, 0)
        journal_box.setSpacing(4)
        self.journal_edit = QLineEdit()
        self.journal_edit.setPlaceholderText(self._t("edit_journal_ph"))
        journal_box.addWidget(self.journal_edit)

        self.journal_hint_row = QHBoxLayout()
        self.journal_full_lbl = QLabel()
        self.journal_full_lbl.setObjectName("mutedSmall")
        self.remember_journal_cb = QCheckBox(self._t("edit_remember_journal"))
        self.remember_journal_cb.setObjectName("smallCheck")
        self.journal_hint_row.addWidget(self.journal_full_lbl, 1)
        self.journal_hint_row.addWidget(self.remember_journal_cb)
        journal_box.addLayout(self.journal_hint_row)
        form.addRow(self.journal_lbl, self.journal_container)

        self.volume_lbl = QLabel(self._t("edit_volume"))
        self.vol_pages_container = QWidget()
        vol_pages_row = QHBoxLayout(self.vol_pages_container)
        vol_pages_row.setContentsMargins(0, 0, 0, 0)
        vol_pages_row.setSpacing(10)
        self.volume_edit = QLineEdit()
        self.volume_edit.setPlaceholderText(self._t("edit_volume_ph"))
        self.volume_edit.setMaximumWidth(140)
        self.pages_edit = QLineEdit()
        self.pages_edit.setPlaceholderText(self._t("edit_pages_ph"))
        vol_pages_row.addWidget(self.volume_edit)
        vol_pages_row.addWidget(QLabel(self._t("edit_pages")))
        vol_pages_row.addWidget(self.pages_edit, 1)
        form.addRow(self.volume_lbl, self.vol_pages_container)

        self.edition_lbl = QLabel(self._t("edit_edition"))
        self.edition_edit = QLineEdit()
        self.edition_edit.setPlaceholderText(self._t("edit_edition_ph"))
        self.edition_edit.setMaximumWidth(280)
        form.addRow(self.edition_lbl, self.edition_edit)

        title_box = QVBoxLayout()
        title_box.setSpacing(4)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText(self._t("edit_title_ph"))
        title_box.addWidget(self.title_edit)

        title_tools = QHBoxLayout()
        self.title_len_lbl = QLabel()
        self.title_len_lbl.setObjectName("mutedSmall")
        self.use_full_title_btn = QPushButton(self._t("edit_use_full"))
        self.use_full_title_btn.setFixedHeight(24)
        llm_ready = (
            self.settings.local_llm_enabled
            and is_runtime_ready()
            and is_model_ready(self.settings.local_llm_model_path, self.settings.local_llm_model)
        )
        short_label = (
            self._t("edit_ai_shorten", max=self.settings.max_title_length)
            if llm_ready
            else self._t("edit_rule_shorten", max=self.settings.max_title_length)
        )
        self.shorten_title_btn = QPushButton(short_label)
        self.shorten_title_btn.setFixedHeight(24)
        title_tools.addWidget(self.title_len_lbl, 1)
        title_tools.addWidget(self.use_full_title_btn)
        title_tools.addWidget(self.shorten_title_btn)
        title_box.addLayout(title_tools)

        self.full_title_lbl = QLabel()
        self.full_title_lbl.setWordWrap(True)
        self.full_title_lbl.setObjectName("fullTitleBox")
        self.full_title_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        title_box.addWidget(self.full_title_lbl)
        self.title_lbl = QLabel(self._t("edit_title_lbl"))
        form.addRow(self.title_lbl, title_box)

        root.addLayout(form)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setObjectName("hDivider")
        root.addWidget(sep)

        self.direct_override_cb = QCheckBox(self._t("edit_direct_override"))
        root.addWidget(self.direct_override_cb)

        self.preview_edit = QLineEdit()
        self.preview_edit.setReadOnly(True)
        self.preview_edit.setStyleSheet(_preview_readonly_style(self.settings.theme))
        root.addWidget(QLabel(self._t("edit_preview_lbl")))
        root.addWidget(self.preview_edit)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.ignore_warn_cb = QCheckBox(self._t("edit_ignore_warn"))
        btn_row.addWidget(self.ignore_warn_cb)
        btn_row.addStretch(1)

        self.cancel_btn = QPushButton(self._t("btn_cancel"))
        self.save_btn = QPushButton(self._t("btn_apply"))
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.setDefault(True)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.save_btn)
        root.addLayout(btn_row)

    def _connect_signals(self) -> None:
        self.doc_type_combo.currentIndexChanged.connect(self._on_doc_type_changed)
        self.is_si_cb.toggled.connect(self._on_field_changed)
        for edit in (
            self.year_edit,
            self.author_edit,
            self.journal_edit,
            self.volume_edit,
            self.pages_edit,
            self.edition_edit,
            self.title_edit,
        ):
            edit.textChanged.connect(self._on_field_changed)

        self.journal_edit.textChanged.connect(self._on_journal_text_changed)
        self.remember_journal_cb.clicked.connect(self._on_remember_clicked)
        self.direct_override_cb.toggled.connect(self._on_direct_override_toggled)
        self.preview_edit.textChanged.connect(self._on_preview_edited)
        self.use_full_title_btn.clicked.connect(self._on_use_full_title)
        self.shorten_title_btn.clicked.connect(self._on_shorten_title)
        self.cancel_btn.clicked.connect(self.reject)
        self.save_btn.clicked.connect(self._on_accept)

    def _load_values(self) -> None:
        m = self.edited_metadata
        idx = self.doc_type_combo.findData(m.doc_type)
        if idx >= 0:
            self.doc_type_combo.setCurrentIndex(idx)
        self.is_si_cb.setChecked(m.is_supplemental)

        self.year_edit.setText(m.year)
        self.author_edit.setText(m.first_author)
        self.journal_edit.setText(m.journal)
        self.volume_edit.setText(m.volume)
        self.pages_edit.setText(m.pages)
        self.edition_edit.setText(m.edition)
        self.title_edit.setText(m.title)
        self.ignore_warn_cb.setChecked(m.warnings_ignored)

        if m.journal_full:
            self.journal_full_lbl.setText(self._t("edit_journal_detected", name=m.journal_full))
            self.journal_full_lbl.show()
        else:
            self.journal_full_lbl.hide()

        if self._journal_key:
            self.remember_journal_cb.show()
        else:
            self.remember_journal_cb.hide()

        if m.full_title:
            self.full_title_lbl.setText(self._t("edit_full_title", title=m.full_title))
            self.full_title_lbl.show()
            self.use_full_title_btn.setEnabled(True)
            self.shorten_title_btn.setEnabled(True)
        else:
            self.full_title_lbl.hide()
            self.use_full_title_btn.setEnabled(False)
            self.shorten_title_btn.setEnabled(bool(m.abstract.strip()))

        if m.custom_filename:
            self.direct_override_cb.setChecked(True)
            self.preview_edit.setText(m.custom_filename)

    def _apply_doc_type_visibility(self) -> None:
        doc_type = self.doc_type_combo.currentData() or DocumentType.PAPER
        is_book = doc_type == DocumentType.BOOK
        is_doc = doc_type == DocumentType.DOCUMENT

        self.is_si_cb.setVisible(not is_doc)
        self.year_lbl.setText(self._t("edit_date_opt") if is_doc else self._t("edit_year"))
        self.year_edit.setPlaceholderText(self._t("edit_date_ph") if is_doc else self._t("edit_year_ph"))
        self.year_edit.setMaximumWidth(280 if is_doc else 140)

        self.author_lbl.setText(self._t("edit_author_book") if is_book else self._t("edit_author_paper"))
        self.author_lbl.setVisible(not is_doc)
        self.author_edit.setVisible(not is_doc)

        self.journal_lbl.setVisible(not is_book and not is_doc)
        self.journal_container.setVisible(not is_book and not is_doc)
        self.volume_lbl.setVisible(not is_book and not is_doc)
        self.vol_pages_container.setVisible(not is_book and not is_doc)
        self.edition_lbl.setVisible(is_book)
        self.edition_edit.setVisible(is_book)

        self.title_lbl.setText(self._t("edit_title_doc_lbl") if is_doc else self._t("edit_title_lbl"))
        self.title_edit.setPlaceholderText(self._t("edit_title_doc_ph") if is_doc else self._t("edit_title_ph"))

    def _on_doc_type_changed(self) -> None:
        self._apply_doc_type_visibility()
        self._refresh_preview()

    def _sync_fields_to_metadata(self) -> None:
        m = self.edited_metadata
        m.doc_type = self.doc_type_combo.currentData() or DocumentType.PAPER
        m.is_supplemental = False if m.doc_type == DocumentType.DOCUMENT else self.is_si_cb.isChecked()
        m.year = self.year_edit.text().strip()
        m.first_author = self.author_edit.text().strip()
        m.journal = self.journal_edit.text().strip()
        m.volume = self.volume_edit.text().strip()
        m.pages = self.pages_edit.text().strip()
        raw_ed = self.edition_edit.text().strip()
        m.edition = normalize_edition(raw_ed, include_first=True) or raw_ed if raw_ed else ""
        m.title = self.title_edit.text().strip()
        m.title_was_shortened = bool(m.full_title and m.title and len(m.title) < len(m.full_title))
        if self.direct_override_cb.isChecked():
            m.custom_filename = self.preview_edit.text().strip()
        else:
            m.custom_filename = ""
        m.rebuild_warnings(settings=self.settings)

    def _highlight_missing(self) -> None:
        field_widgets = {
            "year": self.year_edit,
            "first_author": self.author_edit,
            "journal": self.journal_edit,
            "volume": self.volume_edit,
            "pages": self.pages_edit,
            "title": self.title_edit,
        }
        missing = self.edited_metadata.missing_fields
        miss_css = _missing_field_style(self.settings.theme)
        norm_css = _normal_field_style(self.settings.theme)
        for key, widget in field_widgets.items():
            widget.setStyleSheet(miss_css if key in missing else norm_css)
        self.edition_edit.setStyleSheet(norm_css)

        if self.edited_metadata.warnings:
            banner_key = "edit_warn_banner" if missing else "edit_warn_banner_ai"
            self.warning_banner.setText(
                self._t(banner_key, warn=format_metadata_warnings(self.lang, self.edited_metadata))
            )
            self.warning_banner.show()
            self.ignore_warn_cb.setVisible(bool(missing))
        else:
            self.warning_banner.hide()
            self.ignore_warn_cb.hide()

    def _refresh_preview(self) -> None:
        self._sync_fields_to_metadata()
        self._highlight_missing()

        tlen = len(self.title_edit.text().strip())
        self.title_len_lbl.setText(self._t("edit_title_len", cur=tlen, max=self.settings.max_title_length))

        if not self.direct_override_cb.isChecked():
            preview = build_filename(
                self.edited_metadata,
                self.settings,
                parent_dir=self.item.current_path.parent,
            )
            self.preview_edit.blockSignals(True)
            self.preview_edit.setText(preview or self._t("edit_preview_empty"))
            self.preview_edit.blockSignals(False)

    def _on_field_changed(self) -> None:
        self._refresh_preview()

    def _on_remember_clicked(self) -> None:
        self._user_toggled_remember = True

    def _on_journal_text_changed(self, text: str) -> None:
        if not self._user_toggled_remember and self._journal_key:
            changed = bool(text.strip()) and text.strip() != self._initial_journal
            self.remember_journal_cb.setChecked(changed)

    def _on_direct_override_toggled(self, checked: bool) -> None:
        self.preview_edit.setReadOnly(not checked)
        if checked:
            self.preview_edit.setStyleSheet(_preview_editable_style(self.settings.theme))
            if not self.preview_edit.text().strip() or self.preview_edit.text().startswith("("):
                self.preview_edit.setText(self.item.target_filename or self.item.current_path.name)
        else:
            self.preview_edit.setStyleSheet(_preview_readonly_style(self.settings.theme))
            self.edited_metadata.custom_filename = ""
            self._refresh_preview()

    def _on_preview_edited(self) -> None:
        if self.direct_override_cb.isChecked():
            self.edited_metadata.custom_filename = self.preview_edit.text().strip()

    def _on_use_full_title(self) -> None:
        if self.edited_metadata.full_title:
            self.title_edit.setText(self.edited_metadata.full_title)

    def _on_shorten_title(self) -> None:
        source_title = self.edited_metadata.full_title or self.title_edit.text().strip()
        if not source_title and not self.edited_metadata.abstract.strip():
            return
        settings = deepcopy(self.settings)
        abstract = self.edited_metadata.abstract
        keywords = list(self.edited_metadata.keywords)
        title_before = self.title_edit.text()
        button_text = self.shorten_title_btn.text()
        self.shorten_title_btn.setEnabled(False)
        self.shorten_title_btn.setText(self._t("edit_shorten_running"))

        shortage: list[tuple[float, float]] = []

        def work() -> tuple[str, bool, str, str, bool]:
            if settings.local_llm_enabled:
                missing = ram_shortage(settings.local_llm_model_path, settings.local_llm_model)
                if missing is not None:
                    shortage.append(missing)
                    settings.local_llm_enabled = False
            take_token_limit_state()
            take_ai_failure()
            with LocalTitleLLM.job():
                result = summarize_title_detailed(
                    source_title,
                    max_length=settings.max_title_length,
                    abstract=abstract,
                    keywords=keywords,
                    local_llm_enabled=settings.local_llm_enabled,
                    local_llm_use_abstract=settings.local_llm_use_abstract,
                    local_llm_model=settings.local_llm_model,
                    local_llm_model_path=settings.local_llm_model_path,
                    always_use_abstract=settings.always_summarize_from_abstract,
                )
            return *result, take_token_limit_state(), take_ai_failure()

        def done(result: tuple[str, bool, str, str, bool] | None) -> None:
            # Nach dem Schließen darf ein spätes Ergebnis die übernommenen Angaben nicht mehr ändern
            if self._finished:
                return
            self.shorten_title_btn.setEnabled(True)
            self.shorten_title_btn.setText(button_text)
            # Hat der Nutzer den Titel inzwischen selbst geändert, gilt seine Eingabe
            if result is None or self.title_edit.text() != title_before:
                return
            short, was_short, method, limit_state, ai_failed = result
            self.edited_metadata.title_was_shortened = was_short
            self.edited_metadata.title_summarized_by = method
            if limit_state:
                self.edited_metadata.ai_token_limit = limit_state
            self.edited_metadata.ai_failed = ai_failed
            self.title_edit.setText(short)
            self._refresh_preview()
            if shortage:
                free, needed = shortage[0]
                QMessageBox.information(
                    self,
                    self.windowTitle(),
                    self._t("low_ram_rules_body", free=free / 1024, needed=needed / 1024),
                )

        run_in_background(self, work, done, lambda _exc: done(None))

    def done(self, result: int) -> None:
        self._finished = True
        super().done(result)

    def _on_accept(self) -> None:
        # Mit dem Übernehmen hat der Nutzer die Angaben geprüft -> Prüfhinweise sind erledigt
        self.edited_metadata.ai_token_limit = ""
        self.edited_metadata.ai_failed = False
        self.edited_metadata.online_match_unsure = False
        self.edited_metadata.online_failed = False
        self._sync_fields_to_metadata()
        self.edited_metadata.warnings_ignored = self.ignore_warn_cb.isChecked()
        edited_tag = "(edited)" if self.lang == "en" else "(bearbeitet)"
        manual_tag = "Manual" if self.lang == "en" else "Manuell"
        if self.edited_metadata.source not in ("Manuell", "Manual") and edited_tag not in self.edited_metadata.source:
            self.edited_metadata.source = (
                f"{self.edited_metadata.source} {edited_tag}"
                if self.edited_metadata.source
                else manual_tag
            )
        if (
            self.edited_metadata.doc_type == DocumentType.PAPER
            and self.remember_journal_cb.isChecked()
            and self._journal_key
            and self.edited_metadata.journal
        ):
            if not self.edited_metadata.journal_full:
                self.edited_metadata.journal_full = self._journal_key
            self.remember_journal_mapping = (
                self._journal_key,
                self.edited_metadata.journal,
            )
        self.accept()

    def get_result(self) -> tuple[PaperMetadata, str, tuple[str, str] | None]:
        filename = build_filename(
            self.edited_metadata,
            self.settings,
            parent_dir=self.item.current_path.parent,
        )
        return self.edited_metadata, filename, self.remember_journal_mapping
