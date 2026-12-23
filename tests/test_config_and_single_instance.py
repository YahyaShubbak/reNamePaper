"""Eine Instanz, beschädigte Konfiguration und Schutz eigener Modelldateien."""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from renamepaper import local_llm
from renamepaper.config import ConfigStore
from renamepaper.gui import settings_dialog as sd
from renamepaper.gui.main_window import MainWindow
from renamepaper.models import AppSettings
from renamepaper.single_instance import SingleInstance


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def _wait_until(app, cond, timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            return False
        app.processEvents()
        time.sleep(0.01)
    return True


# --- Beschädigte Konfiguration ---


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("retry_interval_ms", "1500"),
        ("retry_interval_ms", 0),
        ("local_llm_model_path", None),
        ("local_llm_model", ["x"]),
        ("language", 5),
        ("theme", None),
        ("max_title_length", "abc"),
        ("max_title_length", -5),
        ("max_title_length", 70.5),
        ("crossref_timeout", float("nan")),
        ("online_doi_lookup", "false"),
        ("field_order", {}),
    ],
)
def test_invalid_setting_falls_back_alone(app, tmp_path, key, value):
    store = ConfigStore(config_dir=tmp_path)
    store.settings_path.write_text(json.dumps({"si_suffix": "_Anhang", key: value}), encoding="utf-8")
    win = MainWindow(config_store=store)
    assert getattr(win.settings, key) == getattr(AppSettings(), key)
    assert win.settings.si_suffix == "_Anhang"
    assert store.damaged_files == {}
    win.close()


@pytest.mark.parametrize("content", [b'{"language": "en", ', b"\xff\xfe\x00kaputt", b"[1, 2]", b""])
@pytest.mark.parametrize("name", ["settings.json", "custom_journals.json", "pending_renames.json"])
def test_unreadable_file_is_backed_up_and_reported(app, tmp_path, monkeypatch, name, content):
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _title, text, *a: shown.append(text))
    path = tmp_path / name
    path.write_bytes(content if name != "pending_renames.json" or content != b"[1, 2]" else b'{"a": 1}')
    original = path.read_bytes()

    win = MainWindow(config_store=ConfigStore(config_dir=tmp_path))
    win.config_store.add_journal_if_missing("New Journal", "New J.")
    win.config_store.save_settings(win.settings)
    assert _wait_until(app, lambda: shown, 2)
    assert f"{name}.bak" in shown[0]
    assert (tmp_path / f"{name}.bak").read_bytes() == original
    win.close()


def test_older_backups_are_kept(tmp_path):
    for content in ("alt", "neu"):
        (tmp_path / "settings.json").write_text(content, encoding="utf-8")
        ConfigStore(config_dir=tmp_path).load_settings()
    assert (tmp_path / "settings.json.bak").read_text(encoding="utf-8") == "alt"
    assert (tmp_path / "settings.json.bak2").read_text(encoding="utf-8") == "neu"


# --- Nur eine Instanz ---


def test_journal_learned_while_settings_are_open_is_kept(app, tmp_path, monkeypatch):
    store = ConfigStore(config_dir=tmp_path)
    store.save_custom_journals({"Old Journal": "Old J.", "Unwanted Journal": "Unw. J."})
    win = MainWindow(config_store=store)

    def exec_dialog(dlg):
        win.custom_journals, _ = store.add_journal_if_missing("New Journal", "New J.", existing=win.custom_journals)
        for row in range(dlg.journal_table.rowCount()):
            if dlg.journal_table.item(row, 0).text() == "Unwanted Journal":
                dlg.journal_table.removeRow(row)
                break
        dlg._on_save()
        return sd.SettingsDialog.DialogCode.Accepted

    monkeypatch.setattr(sd.SettingsDialog, "exec", exec_dialog)
    win._open_settings()
    assert store.load_custom_journals() == {"Old Journal": "Old J.", "New Journal": "New J."}
    win.close()


CHILD = """
import sys
from pathlib import Path
from PySide6.QtCore import QCoreApplication
from renamepaper.single_instance import SingleInstance
app = QCoreApplication([])
inst = SingleInstance(Path(sys.argv[1]))
if inst.acquire():
    print("primary", flush=True)
    if len(sys.argv) > 2 and sys.argv[2] == "hold":
        app.exec()
else:
    print("sent" if inst.send_files(sys.argv[2:]) else "failed", flush=True)
"""


def _child(config_dir: Path, *args: str) -> subprocess.Popen[str]:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    return subprocess.Popen(
        [sys.executable, "-c", CHILD, str(config_dir), *args], stdout=subprocess.PIPE, text=True, env=env
    )


needs_short_temp_path = pytest.mark.skipif(
    sys.platform != "win32" and len(tempfile.gettempdir()) > 70, reason="Unix-Sockets erlauben nur kurze Pfade"
)


@needs_short_temp_path
def test_second_start_hands_files_to_running_window(app, tmp_path):
    instance = SingleInstance(tmp_path)
    assert instance.acquire()
    received: list[list[str]] = []
    instance.files_received.connect(received.append)

    names = [str(tmp_path / f"Übung {i}.pdf") for i in range(200)]
    children = [_child(tmp_path, *names), _child(tmp_path, "relativ.pdf"), _child(tmp_path)]
    assert _wait_until(app, lambda: all(c.poll() is not None for c in children), 20)
    assert [c.stdout.read().strip() for c in children] == ["sent"] * 3
    assert len(received) == 3
    assert names in received
    assert [os.path.abspath("relativ.pdf")] in received

    # Nach dem Schließen öffnet ein neuer Start wieder ein eigenes Fenster
    instance.release()
    child = _child(tmp_path)
    assert child.communicate(timeout=20)[0].strip() == "primary"


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL")
@needs_short_temp_path
def test_crashed_instance_does_not_block_new_start(app, tmp_path):
    child = _child(tmp_path, "hold")
    assert child.stdout.readline().strip() == "primary"
    child.send_signal(signal.SIGKILL)
    child.wait(10)
    instance = SingleInstance(tmp_path)
    assert instance.acquire()
    assert instance._server.isListening()
    instance.release()


RELEASE_WHILE_CONNECTED = """
import gc, sys, time
from pathlib import Path
from PySide6.QtCore import QCoreApplication
from PySide6.QtNetwork import QLocalSocket
from renamepaper.single_instance import SingleInstance
app = QCoreApplication([])
def run_events(until=lambda: False):
    end = time.monotonic() + 0.3
    while time.monotonic() < end and not until():
        app.processEvents()
inst = SingleInstance(Path(sys.argv[1]))
assert inst.acquire()
client = QLocalSocket()
client.connectToServer(inst._name)
assert client.waitForConnected(2000)
run_events()
assert len(inst._buffers) == 1
if sys.argv[2] != "connected":
    client.disconnectFromServer()
if sys.argv[2] == "queued_for_deletion":
    run_events(until=lambda: not inst._buffers)
    assert not inst._buffers
inst.release()
del inst
gc.collect()
run_events()
print("ok", flush=True)
"""


@needs_short_temp_path
@pytest.mark.parametrize("client", ["connected", "disconnecting", "queued_for_deletion"])
def test_release_with_open_connection_neither_crashes_nor_logs(tmp_path, client):
    # Eigener Prozess: Ein doppelt freigegebener Socket reißt sonst die ganze Testsuite mit
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    result = subprocess.run(
        [sys.executable, "-c", RELEASE_WHILE_CONNECTED, str(tmp_path), client],
        capture_output=True, text=True, env=env, timeout=30,
    )
    assert (result.returncode, result.stdout.strip(), result.stderr) == (0, "ok", "")


# --- Schutz eigener Modelldateien ---


@pytest.fixture
def own_model(app, tmp_path, monkeypatch):
    models = tmp_path / "app" / "models"
    models.mkdir(parents=True)
    monkeypatch.setattr(sd, "get_default_model_path", lambda key="gemma-4-e2b": models / f"{key}.gguf")
    monkeypatch.setattr(local_llm, "get_default_model_path", lambda key="gemma-4-e2b": models / f"{key}.gguf")
    monkeypatch.setattr(sd, "is_runtime_ready", lambda: True)
    monkeypatch.setattr(sd, "is_runtime_current", lambda: True)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: None)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    own = tmp_path / "mein-modell.gguf"
    own.write_bytes(b"GGUF mein eigenes, kleines Modell")
    return own, models


@pytest.mark.parametrize("ok", [True, False])
def test_catalog_download_never_touches_own_file(app, own_model, monkeypatch, ok):
    own, models = own_model
    before = own.read_bytes()

    def fake_stream(url, dest, **_kw):
        dest.write_bytes(b"GGUF" + b"x" * 100 if ok else b"<html>Fehler</html>")
        return dest

    monkeypatch.setattr(local_llm, "_stream_download", fake_stream)
    monkeypatch.setitem(local_llm.MODEL_CATALOG, "gemma-4-e2b", _small_spec())
    dlg = sd.SettingsDialog(AppSettings(local_llm_model_path=str(own)), {})
    dlg._on_download_model()
    assert _wait_until(app, lambda: not dlg._download_requested)
    assert own.read_bytes() == before
    assert (models / "gemma-4-e2b.gguf").exists() is ok
    # Nach Erfolg wird das geladene Katalogmodell verwendet, sonst bleibt die eigene Datei eingestellt
    assert dlg.settings.local_llm_model_path == ("" if ok else str(own))
    dlg.close()
    sd.shutdown_downloads()


def _small_spec():
    from dataclasses import replace

    return replace(local_llm.MODEL_CATALOG["gemma-4-e2b"], min_valid_bytes=50)


def test_delete_only_unlinks_own_file_but_removes_app_model(app, own_model):
    own, models = own_model
    dlg = sd.SettingsDialog(AppSettings(local_llm_model_path=str(own)), {})
    dlg._on_delete_model()
    assert own.exists()
    assert dlg.settings.local_llm_model_path == ""

    app_model = models / "gemma-4-e2b.gguf"
    app_model.write_bytes(b"GGUF")
    dlg.settings.local_llm_model_path = str(app_model)
    dlg._on_delete_model()
    assert not app_model.exists()
    dlg.close()
