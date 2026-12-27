"""Gemeinsame Vorbereitung aller Tests."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
import pytest
import shiboken6

from renamepaper import config, local_llm
from renamepaper.gui import edit_dialog, main_window
from renamepaper.gui.scheduler import AnalysisScheduler


@pytest.fixture(scope="session", autouse=True)
def _qt_application():
    """Eine QApplication für alle Tests.

    Legt ein Test zuerst nur eine QGuiApplication an (Icon-Erzeugung im Installer), bricht Qt beim ersten Fenster
    eines späteren Tests den ganzen Lauf ab.
    """
    yield QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _enough_ram(monkeypatch):
    """Ergebnisse sollen nicht davon abhängen, wie viel RAM der Testrechner gerade frei hat."""
    for module in (edit_dialog, main_window):
        monkeypatch.setattr(module, "ram_shortage", lambda *_a: None)


@pytest.fixture(autouse=True)
def _no_real_models(monkeypatch, tmp_path):
    """Die Modelle auf dem Testrechner sollen nicht mitspielen und schon gar nicht gelöscht werden."""
    for module in (config, local_llm):
        monkeypatch.setattr(module, "get_shared_models_dir", lambda: tmp_path / "shared-models")


@pytest.fixture(autouse=True)
def _stop_leftover_timers(monkeypatch):
    """Hält Zeitgeber an, die ein (z. B. gescheiterter) Test laufen lässt.

    Räumt Python ihren Besitzer später in einem Hintergrund-Thread ab, bleibt der Zeitgeber in Qt angemeldet und
    reißt irgendeinen folgenden Test mit einem Absturz mit.
    """
    schedulers: list[AnalysisScheduler] = []
    original = AnalysisScheduler.__init__

    def tracked(self, *args, **kwargs):
        original(self, *args, **kwargs)
        schedulers.append(self)

    monkeypatch.setattr(AnalysisScheduler, "__init__", tracked)
    yield
    for owner in [*schedulers, *QApplication.topLevelWidgets()]:
        if shiboken6.isValid(owner):
            for timer in owner.findChildren(QTimer):
                timer.stop()
