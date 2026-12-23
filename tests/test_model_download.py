"""Tests für Abbruch, Schließen und Neustart des Modell-Downloads in den Einstellungen."""

from __future__ import annotations

import os
from pathlib import Path
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from renamepaper.config import ConfigStore
from renamepaper.gui import settings_dialog as sd
from renamepaper.gui.main_window import MainWindow
from renamepaper.models import AppSettings


class _FakeDownload:
    """Ersetzt den Netzwerkteil: läuft bis zum Abbruch und hängt danach noch bis `release`."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.started = 0
        self.running = 0
        self.max_running = 0

    def __call__(self, *, target_path, progress_callback, cancel_check, model_key) -> Path:
        self.started += 1
        self.running += 1
        self.max_running = max(self.max_running, self.running)
        try:
            while not cancel_check():
                time.sleep(0.01)
            self.release.wait(10)
            raise InterruptedError
        finally:
            self.running -= 1


def _wait_until(cond, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            return False
        QApplication.processEvents()
        time.sleep(0.01)
    return True


@pytest.fixture
def fake(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    assert app is not None
    download = _FakeDownload()
    monkeypatch.setattr(sd, "download_model", download)
    monkeypatch.setattr(sd, "is_runtime_ready", lambda: True)
    monkeypatch.setattr(sd, "is_runtime_current", lambda: True)
    monkeypatch.setattr(sd, "is_model_ready", lambda *a, **k: False)
    monkeypatch.setattr(sd, "resolve_model_path", lambda *a, **k: tmp_path / "model.gguf")
    for name in ("information", "warning"):
        monkeypatch.setattr(QMessageBox, name, lambda *a, **k: pytest.fail("unerwarteter Dialog"))
    yield download
    download.release.set()
    sd.shutdown_downloads()


def _open_with_download(fake: _FakeDownload) -> sd.SettingsDialog:
    before = fake.started
    dlg = sd.SettingsDialog(AppSettings(language="de"), {})
    dlg.show()
    dlg._on_download_model()
    assert _wait_until(lambda: fake.started == before + 1)
    return dlg


@pytest.mark.parametrize("how", ["reject", "escape", "close"])
def test_leaving_the_dialog_cancels_download_without_blocking(fake, how):
    dlg = _open_with_download(fake)
    thread = dlg._download_thread
    start = time.monotonic()
    if how == "escape":
        QTest.keyClick(dlg, Qt.Key.Key_Escape)
    else:
        getattr(dlg, how)()
    assert time.monotonic() - start < 1.0
    assert not dlg.isVisible()
    assert thread._cancelled
    # Thread hängt noch: er muss referenziert bleiben, sonst bricht Qt den Prozess ab
    assert thread.isRunning() and thread in sd._active_downloads
    fake.release.set()
    assert _wait_until(lambda: not sd._is_download_active(), 2.0)


def test_new_download_waits_for_the_previous_one(fake):
    _open_with_download(fake).reject()
    second = sd.SettingsDialog(AppSettings(language="de"), {})
    second.show()
    second._on_download_model()
    assert second.download_status_lbl.text() == "Warte, bis der vorherige Download beendet ist…"
    assert not _wait_until(lambda: fake.started > 1, 0.5)
    fake.release.set()
    assert _wait_until(lambda: fake.started == 2)
    assert fake.max_running == 1
    second.reject()


def test_waiting_download_can_be_cancelled(fake):
    _open_with_download(fake).reject()
    second = sd.SettingsDialog(AppSettings(language="de"), {})
    second._on_download_model()
    second._on_cancel_download()
    assert second.download_btn.isEnabled() and second.save_btn.isEnabled()
    fake.release.set()
    assert _wait_until(lambda: not sd._is_download_active())
    assert not _wait_until(lambda: fake.started > 1, 0.4)


def test_cancel_button_makes_dialog_usable_again(fake):
    dlg = _open_with_download(fake)
    fake.release.set()
    dlg._on_cancel_download()
    assert _wait_until(dlg.save_btn.isEnabled)
    assert dlg.download_btn.isEnabled()
    assert dlg.model_preset_combo.isEnabled()
    dlg.reject()


def test_closing_the_app_waits_for_download_and_dialogs_are_released(fake, tmp_path):
    win = MainWindow(config_store=ConfigStore(config_dir=tmp_path / "cfg"))
    for _ in range(20):
        QTimer.singleShot(0, lambda: QApplication.activeModalWidget().reject())
        win._open_settings()
    assert win.findChildren(sd.SettingsDialog) == []

    dlg = _open_with_download(fake)
    thread = dlg._download_thread
    dlg.reject()
    threading.Timer(0.3, fake.release.set).start()
    win.close()
    assert thread.isFinished()
    assert sd._active_downloads == []
