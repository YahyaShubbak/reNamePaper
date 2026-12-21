"""Klares, sachliches Stylesheet (Light & Dark Theme) mit Orange-Akzent (#ff7f0e) für ReNamePaper."""

from __future__ import annotations

import ctypes
from pathlib import Path
import sys
from typing import Any

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from ..models import RenameStatus

_GUI_DIR = Path(__file__).resolve().parent
_APP_ICON_SVG = _GUI_DIR / "app_icon.svg"
_APP_ICON_ICO = _GUI_DIR / "app_icon.ico"
_CHECK_SVG_URL = (_GUI_DIR / "check.svg").as_posix()
_CHEVRON_DOWN_LIGHT_URL = (_GUI_DIR / "chevron-down.svg").as_posix()
_CHEVRON_UP_LIGHT_URL = (_GUI_DIR / "chevron-up.svg").as_posix()
_CHEVRON_DOWN_DARK_URL = (_GUI_DIR / "chevron-down-dark.svg").as_posix()
_CHEVRON_UP_DARK_URL = (_GUI_DIR / "chevron-up-dark.svg").as_posix()

ACCENT_HEX = "#ff7f0e"
VALID_THEMES: tuple[str, ...] = ("light", "dark", "system")

_LIGHT_PALETTE: dict[str, Any] = {
    "name": "light",
    "bg_base": "#ffffff",
    "bg_surface": "#f8fafc",
    "bg_input": "#ffffff",
    "bg_readonly": "#f1f5f9",
    "bg_alt": "#f8fafc",
    "bg_hover": "#eef2f6",
    "bg_row_hover": "#f1f5f9",
    "bg_disabled": "#f8fafc",
    "bg_checkbox_disabled": "#f1f5f9",
    "border": "#d5dbe3",
    "border_input": "#cbd5e1",
    "border_subtle": "#e2e8f0",
    "border_grid": "#eef2f6",
    "border_strong": "#94a3b8",
    "border_selected_unchecked": "#64748b",
    "text_primary": "#0f172a",
    "text_body": "#1e293b",
    "text_secondary": "#334155",
    "text_muted": "#64748b",
    "text_sub": "#475569",
    "text_faint": "#94a3b8",
    "accent": ACCENT_HEX,
    "accent_hover": "#e66c00",
    "accent_border": "#d96500",
    "accent_text": "#d96500",
    "accent_disabled_bg": "#f6be8a",
    "accent_disabled_fg": "#ffffff",
    "selection_bg": "#fff1e3",
    "selection_hover_bg": "#ffe4c7",
    "selection_text": "#0f172a",
    "drop_bg": "#fafbfc",
    "drop_hover_bg": "#f1f5f9",
    "drop_active_bg": "#fff7ed",
    "scroll_handle": "#cbd5e1",
    "scroll_hover": "#94a3b8",
    "scroll_pressed": "#64748b",
    "warn_bg": "#fffbeb",
    "warn_fg": "#92400e",
    "warn_border": "#fcd34d",
    "missing_bg": "#fffbeb",
    "missing_border": "#d97706",
    "missing_fg": "#0f172a",
    "lock_bg": "#fff7ed",
    "lock_fg": "#9a3412",
    "lock_border": "#fdba74",
    "llm_off_fg": "#64748b",
    "llm_ready_fg": "#15803d",
    "llm_missing_fg": "#b45309",
    "status_colors": {
        RenameStatus.ANALYZING: ("#c85a00", "#fff4ea"),
        RenameStatus.READY: ("#15803d", "#f0fdf4"),
        RenameStatus.WARNING: ("#b45309", "#fffbeb"),
        RenameStatus.LOCKED_PENDING: ("#c2410c", "#fff7ed"),
        RenameStatus.RENAMED: ("#047857", "#ecfdf5"),
        RenameStatus.UNCHANGED: ("#475569", "#f8fafc"),
        RenameStatus.ERROR: ("#b91c1c", "#fef2f2"),
    },
    "info_colors": {
        RenameStatus.WARNING: "#b45309",
        RenameStatus.LOCKED_PENDING: "#c2410c",
        RenameStatus.ERROR: "#b91c1c",
        "default": "#64748b",
    },
    "chevron_down": _CHEVRON_DOWN_LIGHT_URL,
    "chevron_up": _CHEVRON_UP_LIGHT_URL,
}

_DARK_PALETTE: dict[str, Any] = {
    "name": "dark",
    "bg_base": "#181a1f",
    "bg_surface": "#20232a",
    "bg_input": "#131519",
    "bg_readonly": "#1c1f26",
    "bg_alt": "#1c1f26",
    "bg_hover": "#2a2e38",
    "bg_row_hover": "#252933",
    "bg_disabled": "#1b1e24",
    "bg_checkbox_disabled": "#232730",
    "border": "#323744",
    "border_input": "#3a404f",
    "border_subtle": "#282c36",
    "border_grid": "#252933",
    "border_strong": "#555d6e",
    "border_selected_unchecked": "#9ca3af",
    "text_primary": "#f1f5f9",
    "text_body": "#e2e8f0",
    "text_secondary": "#cbd5e1",
    "text_muted": "#94a3b8",
    "text_sub": "#9ca3af",
    "text_faint": "#6b7280",
    "accent": ACCENT_HEX,
    "accent_hover": "#e66c00",
    "accent_border": "#e66c00",
    "accent_text": "#ff9a3d",
    "accent_disabled_bg": "#5e3615",
    "accent_disabled_fg": "#a89280",
    "selection_bg": "#3a2614",
    "selection_hover_bg": "#4a3019",
    "selection_text": "#f8fafc",
    "drop_bg": "#1c1f26",
    "drop_hover_bg": "#252933",
    "drop_active_bg": "#2e2014",
    "scroll_handle": "#3e4452",
    "scroll_hover": "#525a6b",
    "scroll_pressed": "#6b7488",
    "warn_bg": "#2e2411",
    "warn_fg": "#fde68a",
    "warn_border": "#854d0e",
    "missing_bg": "#2c2210",
    "missing_border": "#f59e0b",
    "missing_fg": "#fef3c7",
    "lock_bg": "#311e12",
    "lock_fg": "#fed7aa",
    "lock_border": "#9a3412",
    "llm_off_fg": "#9ca3af",
    "llm_ready_fg": "#4ade80",
    "llm_missing_fg": "#fbbf24",
    "status_colors": {
        RenameStatus.ANALYZING: ("#ffa24c", "#2e2014"),
        RenameStatus.READY: ("#4ade80", "#13291d"),
        RenameStatus.WARNING: ("#fbbf24", "#2e2411"),
        RenameStatus.LOCKED_PENDING: ("#fb923c", "#311e12"),
        RenameStatus.RENAMED: ("#34d399", "#122b23"),
        RenameStatus.UNCHANGED: ("#9ca3af", "#232730"),
        RenameStatus.ERROR: ("#f87171", "#311619"),
    },
    "info_colors": {
        RenameStatus.WARNING: "#fbbf24",
        RenameStatus.LOCKED_PENDING: "#fb923c",
        RenameStatus.ERROR: "#f87171",
        "default": "#9ca3af",
    },
    "chevron_down": _CHEVRON_DOWN_DARK_URL,
    "chevron_up": _CHEVRON_UP_DARK_URL,
}


def normalize_theme(theme: str | None) -> str:
    """Normalisiert den Theme-Namen auf 'light', 'dark' oder 'system'."""
    t = (theme or "light").strip().lower()
    return t if t in VALID_THEMES else "light"


def resolve_theme(theme: str | None) -> str:
    """Löst 'system' anhand des Betriebssystem-Farbschemas in 'light' oder 'dark' auf."""
    norm = normalize_theme(theme)
    if norm != "system":
        return norm
    try:
        hints = QGuiApplication.styleHints()
        if hints is not None and hasattr(hints, "colorScheme"):
            if hints.colorScheme() == Qt.ColorScheme.Dark:
                return "dark"
    except Exception:
        pass
    return "light"


def get_theme_palette(theme: str | None = "light") -> dict[str, Any]:
    """Gibt die semantische Farbpalette für das aufgelöste Theme ('light' oder 'dark') zurück."""
    return _DARK_PALETTE if resolve_theme(theme) == "dark" else _LIGHT_PALETTE


def apply_window_titlebar_theme(widget: QWidget, theme: str | None = "light") -> None:
    """Passt unter Windows 10/11 die native Titelleiste an das aktive Light/Dark-Theme an."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return
        use_dark = ctypes.c_int(1 if resolve_theme(theme) == "dark" else 0)
        dwmapi = ctypes.windll.dwmapi
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Win10 20H1+ / Win11), 19 = ältere Win10-Builds
        res = dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 20, ctypes.byref(use_dark), ctypes.sizeof(use_dark))
        if res != 0:
            dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 19, ctypes.byref(use_dark), ctypes.sizeof(use_dark))
    except Exception:
        pass


def load_app_icon() -> QIcon:
    """Lädt das ReNamePaper-App-Icon verlustfrei in mehreren Größen (16–256 px) für Fenster & Taskleiste."""
    icon = QIcon()
    if _APP_ICON_SVG.is_file():
        try:
            from PySide6.QtSvg import QSvgRenderer

            renderer = QSvgRenderer(str(_APP_ICON_SVG))
            if renderer.isValid():
                for size in (16, 24, 32, 48, 64, 128, 256):
                    pix = QPixmap(size, size)
                    pix.fill(Qt.GlobalColor.transparent)
                    painter = QPainter(pix)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                    renderer.render(painter, QRectF(0.0, 0.0, float(size), float(size)))
                    painter.end()
                    icon.addPixmap(pix)
                if not icon.isNull():
                    return icon
        except Exception:
            pass
    if _APP_ICON_ICO.is_file():
        return QIcon(str(_APP_ICON_ICO))
    if _APP_ICON_SVG.is_file():
        return QIcon(str(_APP_ICON_SVG))
    return icon


def get_app_stylesheet(theme: str | None = "light") -> str:
    p = get_theme_palette(theme)
    return f"""
    QMainWindow, QDialog, QWidget {{
        background-color: {p['bg_base']};
        color: {p['text_body']};
        font-family: "Segoe UI", ".AppleSystemUIFont", "SF Pro Text", "Helvetica Neue", "Inter", "Ubuntu", "Noto Sans", "DejaVu Sans", sans-serif;
        font-size: 13px;
    }}
    QLabel {{
        background-color: transparent;
    }}
    QLabel#appTitle {{
        font-size: 17px;
        font-weight: 700;
        color: {p['text_primary']};
    }}
    QLabel#sectionHeading {{
        font-weight: 600;
        color: {p['text_secondary']};
    }}
    QLabel#mutedSmall {{
        font-size: 11px;
        color: {p['text_muted']};
    }}
    QLabel#mutedText {{
        font-size: 12px;
        color: {p['text_muted']};
    }}
    QLabel#subText {{
        font-size: 12px;
        color: {p['text_sub']};
    }}
    QLabel#subSmall {{
        font-size: 11px;
        color: {p['text_sub']};
    }}
    QLabel#subBold {{
        color: {p['text_sub']};
        font-weight: 600;
    }}
    QLabel#versionLabel {{
        color: {p['text_faint']};
        font-size: 11px;
        font-weight: 600;
    }}
    QLabel#schedStatus {{
        color: {p['text_secondary']};
        font-size: 12px;
        font-weight: 500;
    }}
    QLabel#previewPaper {{
        font-weight: 600;
        color: {p['text_primary']};
        font-size: 12px;
    }}
    QLabel#previewBook {{
        font-weight: 600;
        color: {p['text_secondary']};
        font-size: 12px;
    }}
    QLabel#warningBanner {{
        background: {p['warn_bg']};
        color: {p['warn_fg']};
        border: 1px solid {p['warn_border']};
        border-radius: 4px;
        padding: 8px 10px;
        font-size: 12px;
    }}
    QLabel#fullTitleBox {{
        color: {p['text_sub']};
        font-size: 11px;
        background: {p['bg_surface']};
        border: 1px solid {p['border_subtle']};
        border-radius: 4px;
        padding: 5px 7px;
    }}
    QFrame#dialogHeader, QFrame#previewBox, QFrame#schedBar {{
        background-color: {p['bg_surface']};
        border: 1px solid {p['border']};
        border-radius: 4px;
    }}
    QFrame#dialogHeader {{
        padding: 8px;
    }}
    QFrame#lockBanner {{
        background-color: {p['lock_bg']};
        border: 1px solid {p['lock_border']};
        border-radius: 4px;
    }}
    QLabel#lockBannerLbl {{
        color: {p['lock_fg']};
        font-size: 12px;
        font-weight: 500;
        border: none;
        background: transparent;
    }}
    QFrame#hDivider {{
        color: {p['border_subtle']};
    }}
    QGroupBox {{
        border: 1px solid {p['border']};
        border-radius: 4px;
        margin-top: 10px;
        padding-top: 10px;
        font-weight: 600;
        color: {p['text_secondary']};
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        left: 8px;
        padding: 0 4px;
        background-color: {p['bg_base']};
    }}
    QTabWidget::pane {{
        border: 1px solid {p['border']};
        border-radius: 4px;
        top: -1px;
        background-color: {p['bg_base']};
    }}
    QTabBar::tab {{
        background-color: {p['bg_surface']};
        color: {p['text_sub']};
        border: 1px solid {p['border']};
        border-bottom: none;
        border-top-left-radius: 4px;
        border-top-right-radius: 4px;
        padding: 6px 14px;
        margin-right: 2px;
    }}
    QTabBar::tab:hover {{
        background-color: {p['bg_hover']};
    }}
    QTabBar::tab:selected {{
        background-color: {p['bg_base']};
        color: {p['text_primary']};
        font-weight: 600;
    }}
    QCheckBox {{
        spacing: 7px;
        color: {p['text_body']};
        background-color: transparent;
    }}
    QCheckBox#smallCheck {{
        font-size: 11px;
        color: {p['text_secondary']};
    }}
    QCheckBox:disabled {{
        color: {p['text_faint']};
    }}
    QCheckBox::indicator, QTableView::indicator, QTableWidget::indicator {{
        width: 15px;
        height: 15px;
        border-radius: 3px;
        border: 1.5px solid {p['border_strong']};
        background-color: {p['bg_input']};
    }}
    QCheckBox::indicator:hover, QTableView::indicator:hover, QTableWidget::indicator:hover {{
        border-color: {p['accent']};
    }}
    QCheckBox::indicator:checked, QTableView::indicator:checked, QTableWidget::indicator:checked,
    QTableView::indicator:checked:selected, QTableWidget::indicator:checked:selected {{
        background-color: {p['accent']};
        border: 1.5px solid {p['accent']};
        image: url("{_CHECK_SVG_URL}");
    }}
    QTableView::indicator:unchecked:selected, QTableWidget::indicator:unchecked:selected {{
        background-color: {p['bg_input']};
        border: 1.5px solid {p['border_selected_unchecked']};
    }}
    QCheckBox::indicator:disabled, QTableView::indicator:disabled, QTableWidget::indicator:disabled {{
        background-color: {p['bg_checkbox_disabled']};
        border-color: {p['border']};
    }}
    QCheckBox::indicator:checked:disabled, QTableView::indicator:checked:disabled, QTableWidget::indicator:checked:disabled {{
        background-color: {p['border_strong']};
        border-color: {p['border_strong']};
        image: url("{_CHECK_SVG_URL}");
    }}
    QMenu {{
        background-color: {p['bg_surface']};
        border: 1px solid {p['border_input']};
        border-radius: 4px;
        padding: 4px 0;
    }}
    QMenu::item {{
        padding: 5px 20px;
        color: {p['text_body']};
    }}
    QMenu::item:selected {{
        background-color: {p['selection_bg']};
        color: {p['selection_text']};
    }}
    QMenu::item:disabled {{
        color: {p['text_faint']};
    }}
    QMenu::separator {{
        height: 1px;
        background: {p['border_subtle']};
        margin: 4px 8px;
    }}
    QProgressBar {{
        border: 1px solid {p['border_input']};
        border-radius: 4px;
        background-color: {p['bg_surface']};
        height: 14px;
        text-align: center;
        font-size: 11px;
        color: {p['text_secondary']};
    }}
    QProgressBar::chunk {{
        background-color: {p['accent']};
        border-radius: 3px;
    }}
    QLineEdit, QSpinBox, QComboBox {{
        border: 1px solid {p['border_input']};
        border-radius: 4px;
        padding: 4px 8px;
        background-color: {p['bg_input']};
        color: {p['text_primary']};
    }}
    QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{
        border: 1.5px solid {p['accent']};
    }}
    QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{
        background-color: {p['bg_disabled']};
        color: {p['text_faint']};
        border-color: {p['border_subtle']};
    }}
    QComboBox {{
        padding-right: 26px;
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 24px;
        border-left: 1px solid {p['border_subtle']};
        border-top-right-radius: 3px;
        border-bottom-right-radius: 3px;
        background-color: {p['bg_surface']};
    }}
    QComboBox::drop-down:hover {{
        background-color: {p['bg_hover']};
    }}
    QComboBox::down-arrow {{
        image: url("{p['chevron_down']}");
        width: 10px;
        height: 10px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {p['bg_surface']};
        color: {p['text_body']};
        border: 1px solid {p['border_input']};
        selection-background-color: {p['selection_bg']};
        selection-color: {p['selection_text']};
        outline: none;
    }}
    QSpinBox {{
        padding-right: 24px;
    }}
    QSpinBox::up-button, QSpinBox::down-button {{
        subcontrol-origin: border;
        width: 20px;
        border-left: 1px solid {p['border_subtle']};
        background-color: {p['bg_surface']};
    }}
    QSpinBox::up-button {{
        subcontrol-position: top right;
        border-top-right-radius: 3px;
        border-bottom: 1px solid {p['border_subtle']};
    }}
    QSpinBox::down-button {{
        subcontrol-position: bottom right;
        border-bottom-right-radius: 3px;
    }}
    QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
        background-color: {p['bg_hover']};
    }}
    QSpinBox::up-arrow {{
        image: url("{p['chevron_up']}");
        width: 9px;
        height: 9px;
    }}
    QSpinBox::down-arrow {{
        image: url("{p['chevron_down']}");
        width: 9px;
        height: 9px;
    }}
    QTableWidget {{
        background-color: {p['bg_input']};
        alternate-background-color: {p['bg_alt']};
        color: {p['text_body']};
        border: 1px solid {p['border']};
        border-radius: 4px;
        gridline-color: {p['border_grid']};
        selection-background-color: {p['selection_bg']};
        selection-color: {p['selection_text']};
        outline: none;
    }}
    QTableWidget::item {{
        border: none;
        padding: 2px 6px;
        outline: none;
    }}
    QTableWidget::item:hover {{
        background-color: {p['bg_row_hover']};
    }}
    QTableWidget::item:selected {{
        background-color: {p['selection_bg']};
        color: {p['selection_text']};
    }}
    QTableWidget::item:selected:hover {{
        background-color: {p['selection_hover_bg']};
        color: {p['selection_text']};
    }}
    QTableWidget::item:focus {{
        outline: none;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 2px 1px 2px 1px;
        border: none;
    }}
    QScrollBar::handle:vertical {{
        background: {p['scroll_handle']};
        min-height: 28px;
        border-radius: 4px;
        margin: 0px 1px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {p['scroll_hover']};
    }}
    QScrollBar::handle:vertical:pressed {{
        background: {p['scroll_pressed']};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
        border: none;
        background: none;
    }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: transparent;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 10px;
        margin: 1px 2px 1px 2px;
        border: none;
    }}
    QScrollBar::handle:horizontal {{
        background: {p['scroll_handle']};
        min-width: 28px;
        border-radius: 4px;
        margin: 1px 0px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: {p['scroll_hover']};
    }}
    QScrollBar::handle:horizontal:pressed {{
        background: {p['scroll_pressed']};
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0px;
        border: none;
        background: none;
    }}
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: transparent;
    }}
    QAbstractScrollArea::corner {{
        background: transparent;
        border: none;
    }}
    QToolTip {{
        background-color: {p['bg_surface']};
        color: {p['text_body']};
        border: 1px solid {p['border_input']};
        border-radius: 4px;
        padding: 5px 8px;
        font-size: 12px;
    }}
    QHeaderView::section {{
        background-color: {p['bg_surface']};
        color: {p['text_secondary']};
        font-weight: 600;
        font-size: 12px;
        padding: 6px 8px;
        border: none;
        border-bottom: 1px solid {p['border']};
        border-right: 1px solid {p['border_grid']};
    }}
    QPushButton {{
        background-color: {p['bg_surface']};
        color: {p['text_body']};
        border: 1px solid {p['border_input']};
        border-radius: 4px;
        padding: 5px 12px;
        font-weight: 500;
    }}
    QPushButton:hover {{
        background-color: {p['bg_hover']};
        border-color: {p['border_strong']};
    }}
    QPushButton:disabled {{
        color: {p['text_faint']};
        background-color: {p['bg_disabled']};
        border-color: {p['border_subtle']};
    }}
    QPushButton#primaryBtn {{
        background-color: {p['accent']};
        color: #ffffff;
        border: 1px solid {p['accent_border']};
        padding: 6px 16px;
        font-weight: 600;
    }}
    QPushButton#primaryBtn:hover {{
        background-color: {p['accent_hover']};
    }}
    QPushButton#primaryBtn:disabled {{
        background-color: {p['accent_disabled_bg']};
        border-color: {p['accent_disabled_bg']};
        color: {p['accent_disabled_fg']};
    }}
    QPushButton#flagBtn {{
        background-color: transparent;
        border: none;
        padding: 1px 2px;
        margin: 0px;
    }}
    QPushButton#flagBtn:hover {{
        background-color: {p['bg_hover']};
        border-radius: 3px;
    }}
    """
