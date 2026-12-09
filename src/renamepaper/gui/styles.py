"""Klares, sachliches Stylesheet für alle Fenster und Dialoge von RenamePaper."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap

_GUI_DIR = Path(__file__).resolve().parent
_APP_ICON_SVG = _GUI_DIR / "app_icon.svg"
_APP_ICON_ICO = _GUI_DIR / "app_icon.ico"
_CHECK_SVG_URL = (_GUI_DIR / "check.svg").as_posix()
_CHEVRON_DOWN_URL = (_GUI_DIR / "chevron-down.svg").as_posix()
_CHEVRON_UP_URL = (_GUI_DIR / "chevron-up.svg").as_posix()


def load_app_icon() -> QIcon:
    """Lädt das RenamePaper-App-Icon verlustfrei in mehreren Größen (16–256 px) für Fenster & Taskleiste."""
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


def get_app_stylesheet() -> str:
    return f"""
    QMainWindow, QDialog, QWidget {{
        background-color: #ffffff;
        color: #1e293b;
        font-family: "Segoe UI", "Inter", "Ubuntu", "Noto Sans", "DejaVu Sans", sans-serif;
        font-size: 13px;
    }}
    QLabel {{
        background-color: transparent;
    }}
    QGroupBox {{
        border: 1px solid #d5dbe3;
        border-radius: 4px;
        margin-top: 10px;
        padding-top: 10px;
        font-weight: 600;
        color: #334155;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        left: 8px;
        padding: 0 4px;
        background-color: #ffffff;
    }}
    QTabWidget::pane {{
        border: 1px solid #d5dbe3;
        border-radius: 4px;
        top: -1px;
        background-color: #ffffff;
    }}
    QTabBar::tab {{
        background-color: #f8fafc;
        color: #475569;
        border: 1px solid #d5dbe3;
        border-bottom: none;
        border-top-left-radius: 4px;
        border-top-right-radius: 4px;
        padding: 6px 14px;
        margin-right: 2px;
    }}
    QTabBar::tab:selected {{
        background-color: #ffffff;
        color: #0f172a;
        font-weight: 600;
    }}
    QCheckBox {{
        spacing: 7px;
        color: #1e293b;
    }}
    QCheckBox::indicator, QTableView::indicator, QTableWidget::indicator {{
        width: 15px;
        height: 15px;
        border-radius: 3px;
        border: 1.5px solid #94a3b8;
        background-color: #ffffff;
    }}
    QCheckBox::indicator:hover, QTableView::indicator:hover, QTableWidget::indicator:hover {{
        border-color: #2563eb;
    }}
    QCheckBox::indicator:checked, QTableView::indicator:checked, QTableWidget::indicator:checked,
    QTableView::indicator:checked:selected, QTableWidget::indicator:checked:selected {{
        background-color: #2563eb;
        border: 1.5px solid #2563eb;
        image: url("{_CHECK_SVG_URL}");
    }}
    QTableView::indicator:unchecked:selected, QTableWidget::indicator:unchecked:selected {{
        background-color: #ffffff;
        border: 1.5px solid #64748b;
    }}
    QCheckBox::indicator:disabled, QTableView::indicator:disabled, QTableWidget::indicator:disabled {{
        background-color: #f1f5f9;
        border-color: #cbd5e1;
    }}
    QCheckBox::indicator:checked:disabled, QTableView::indicator:checked:disabled, QTableWidget::indicator:checked:disabled {{
        background-color: #94a3b8;
        border-color: #94a3b8;
        image: url("{_CHECK_SVG_URL}");
    }}
    QMenu {{
        background-color: #ffffff;
        border: 1px solid #cbd5e1;
        border-radius: 4px;
        padding: 4px 0;
    }}
    QMenu::item {{
        padding: 5px 20px;
        color: #1e293b;
    }}
    QMenu::item:selected {{
        background-color: #e2ecf9;
        color: #0f172a;
    }}
    QMenu::item:disabled {{
        color: #94a3b8;
    }}
    QMenu::separator {{
        height: 1px;
        background: #e2e8f0;
        margin: 4px 8px;
    }}
    QProgressBar {{
        border: 1px solid #cbd5e1;
        border-radius: 4px;
        background-color: #f8fafc;
        height: 14px;
        text-align: center;
        font-size: 11px;
        color: #334155;
    }}
    QProgressBar::chunk {{
        background-color: #2563eb;
        border-radius: 3px;
    }}
    QLineEdit, QSpinBox, QComboBox {{
        border: 1px solid #cbd5e1;
        border-radius: 4px;
        padding: 4px 8px;
        background-color: #ffffff;
        color: #0f172a;
    }}
    QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{
        border: 1.5px solid #2563eb;
    }}
    QComboBox {{
        padding-right: 26px;
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 24px;
        border-left: 1px solid #e2e8f0;
        border-top-right-radius: 3px;
        border-bottom-right-radius: 3px;
        background-color: #f8fafc;
    }}
    QComboBox::drop-down:hover {{
        background-color: #eef2f6;
    }}
    QComboBox::down-arrow {{
        image: url("{_CHEVRON_DOWN_URL}");
        width: 10px;
        height: 10px;
    }}
    QComboBox QAbstractItemView {{
        background-color: #ffffff;
        border: 1px solid #cbd5e1;
        selection-background-color: #e2ecf9;
        selection-color: #0f172a;
        outline: none;
    }}
    QSpinBox {{
        padding-right: 24px;
    }}
    QSpinBox::up-button, QSpinBox::down-button {{
        subcontrol-origin: border;
        width: 20px;
        border-left: 1px solid #e2e8f0;
        background-color: #f8fafc;
    }}
    QSpinBox::up-button {{
        subcontrol-position: top right;
        border-top-right-radius: 3px;
        border-bottom: 1px solid #e2e8f0;
    }}
    QSpinBox::down-button {{
        subcontrol-position: bottom right;
        border-bottom-right-radius: 3px;
    }}
    QSpinBox::up-button:hover, QSpinBox::down-button:hover {{
        background-color: #eef2f6;
    }}
    QSpinBox::up-arrow {{
        image: url("{_CHEVRON_UP_URL}");
        width: 9px;
        height: 9px;
    }}
    QSpinBox::down-arrow {{
        image: url("{_CHEVRON_DOWN_URL}");
        width: 9px;
        height: 9px;
    }}
    QTableWidget {{
        background-color: #ffffff;
        alternate-background-color: #f8fafc;
        border: 1px solid #d5dbe3;
        border-radius: 4px;
        gridline-color: #eef2f6;
        selection-background-color: #e8f0fe;
        selection-color: #0f172a;
        outline: none;
    }}
    QTableWidget::item {{
        border: none;
        padding: 2px 6px;
        outline: none;
    }}
    QTableWidget::item:hover {{
        background-color: #f1f5f9;
    }}
    QTableWidget::item:selected {{
        background-color: #e8f0fe;
        color: #0f172a;
    }}
    QTableWidget::item:selected:hover {{
        background-color: #dce8fc;
        color: #0f172a;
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
        background: #cbd5e1;
        min-height: 28px;
        border-radius: 4px;
        margin: 0px 1px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: #94a3b8;
    }}
    QScrollBar::handle:vertical:pressed {{
        background: #64748b;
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
        background: #cbd5e1;
        min-width: 28px;
        border-radius: 4px;
        margin: 1px 0px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: #94a3b8;
    }}
    QScrollBar::handle:horizontal:pressed {{
        background: #64748b;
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
        background-color: #ffffff;
        color: #1e293b;
        border: 1px solid #cbd5e1;
        border-radius: 4px;
        padding: 5px 8px;
        font-size: 12px;
    }}
    QHeaderView::section {{
        background-color: #f8fafc;
        color: #334155;
        font-weight: 600;
        font-size: 12px;
        padding: 6px 8px;
        border: none;
        border-bottom: 1px solid #d5dbe3;
        border-right: 1px solid #eef2f6;
    }}
    QPushButton {{
        background-color: #f8fafc;
        color: #1e293b;
        border: 1px solid #cbd5e1;
        border-radius: 4px;
        padding: 5px 12px;
        font-weight: 500;
    }}
    QPushButton:hover {{
        background-color: #eef2f6;
        border-color: #94a3b8;
    }}
    QPushButton:disabled {{
        color: #94a3b8;
        background-color: #f8fafc;
        border-color: #e2e8f0;
    }}
    QPushButton#primaryBtn {{
        background-color: #2563eb;
        color: #ffffff;
        border: 1px solid #1d4ed8;
        padding: 6px 16px;
        font-weight: 600;
    }}
    QPushButton#primaryBtn:hover {{
        background-color: #1d4ed8;
    }}
    QPushButton#primaryBtn:disabled {{
        background-color: #93c5fd;
        border-color: #93c5fd;
        color: #ffffff;
    }}
    QPushButton#flagBtn {{
        background-color: transparent;
        border: none;
        padding: 1px 2px;
        margin: 0px;
    }}
    QPushButton#flagBtn:hover {{
        background-color: #eef2f6;
        border-radius: 3px;
    }}
    """
