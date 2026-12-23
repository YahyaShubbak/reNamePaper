"""Gemeinsame Vorbereitung aller Tests."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pytest


@pytest.fixture(scope="session", autouse=True)
def _qt_application():
    """Eine QApplication für alle Tests.

    Legt ein Test zuerst nur eine QGuiApplication an (Icon-Erzeugung im Installer), bricht Qt beim ersten Fenster
    eines späteren Tests den ganzen Lauf ab.
    """
    yield QApplication.instance() or QApplication([])
