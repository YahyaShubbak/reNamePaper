"""Start und Stopp des KI-Servers dürfen die Oberfläche nicht blockieren und sich nicht überholen."""

from __future__ import annotations

import http.server
import os
from pathlib import Path
import socketserver
import stat
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from renamepaper import local_llm
from renamepaper.config import ConfigStore
from renamepaper.gui.scheduler import AnalysisScheduler
from renamepaper.local_llm import LocalTitleLLM

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Testserver ist ein Skript mit Shebang")

START_SECONDS = 1.5
FAKE_SERVER = f"""#!{sys.executable}
import http.server, os, socketserver, sys, time
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "starts"), "a").write(f"{{os.getpid()}}\\n")
time.sleep({START_SECONDS})
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers()
    def log_message(self, *a): pass
# Nicht HTTPServer: Der fragt beim Start den Rechnernamen per DNS ab, was unter macOS über 30 s dauern kann
socketserver.TCPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), H).serve_forever()
"""


@pytest.fixture
def server(tmp_path, monkeypatch):
    exe = tmp_path / "llama-server"
    exe.write_text(FAKE_SERVER, encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(local_llm, "get_llama_server_path", lambda: exe)
    LocalTitleLLM.unload()
    yield tmp_path / "model.gguf", tmp_path / "starts"
    LocalTitleLLM.unload()
    LocalTitleLLM._in_flight = 0


def _start_in_thread(model: Path) -> tuple[threading.Thread, list]:
    result: list = []
    thread = threading.Thread(target=lambda: result.append(LocalTitleLLM._acquire_server(model)))
    thread.start()
    return thread, result


def _wait_for_start(starts: Path) -> int:
    end = time.monotonic() + 5
    while not (starts.exists() and starts.read_text().endswith("\n")):
        assert time.monotonic() < end
        time.sleep(0.01)
    return int(starts.read_text().split()[-1])


def test_gui_stays_responsive_while_server_starts(server, tmp_path):
    model, starts = server
    app = QApplication.instance() or QApplication([])
    sched = AnalysisScheduler(ConfigStore(config_dir=tmp_path / "cfg"))
    ticks: list[float] = []
    timer = QTimer()
    timer.setInterval(50)
    timer.timeout.connect(lambda: (sched._refresh_budget(force=True), ticks.append(time.monotonic())))

    thread, result = _start_in_thread(model)
    _wait_for_start(starts)
    timer.start()
    longest_call = 0.0
    while thread.is_alive():
        t = time.monotonic()
        LocalTitleLLM.is_loaded()
        longest_call = max(longest_call, time.monotonic() - t)
        app.processEvents()
        time.sleep(0.005)
    timer.stop()
    thread.join()
    assert result[0] is not None and LocalTitleLLM.is_loaded()
    assert longest_call < 0.25
    assert len(ticks) >= 8
    assert max(b - a for a, b in zip(ticks, ticks[1:])) < 0.5
    sched.shutdown()


def test_unload_aborts_a_running_start(server):
    model, starts = server
    thread, result = _start_in_thread(model)
    pid = _wait_for_start(starts)
    begin = time.monotonic()
    LocalTitleLLM.unload()
    assert time.monotonic() - begin < 0.5
    thread.join(5)
    assert result == [None]
    assert not LocalTitleLLM.is_loaded()
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_parallel_requests_start_only_one_server(server):
    model, starts = server
    jobs = [_start_in_thread(model) for _ in range(3)]
    for thread, _ in jobs:
        thread.join(15)
    assert len({r[0][0] for _, r in jobs}) == 1
    assert len(starts.read_text().split()) == 1


def test_running_job_does_not_restart_server_after_unload(server):
    model, starts = server
    with LocalTitleLLM.job():
        assert LocalTitleLLM._acquire_server(model) is not None
        LocalTitleLLM._release_server()
        LocalTitleLLM.unload()  # z. B. „Abbrechen“ oder „Modell löschen“
        assert LocalTitleLLM._acquire_server(model) is None
    assert len(starts.read_text().split()) == 1
    # Ein neuer Auftrag darf wieder starten
    with LocalTitleLLM.job():
        assert LocalTitleLLM._acquire_server(model) is not None
        LocalTitleLLM._release_server()


def test_port_taken_by_another_program_is_retried(server, monkeypatch):
    model, starts = server
    exe = local_llm.get_llama_server_path()
    # Der echte Server beendet sich bei belegtem Port sofort mit dieser Meldung
    exe.write_text(
        FAKE_SERVER.replace(
            f"time.sleep({START_SECONDS})",
            "import socket\n"
            "with socket.socket() as probe:\n"
            "    if probe.connect_ex(('127.0.0.1', int(sys.argv[sys.argv.index('--port') + 1]))) == 0:\n"
            "        sys.exit(\"couldn't bind HTTP server socket\")",
        ),
        encoding="utf-8",
    )
    keys: list[str | None] = []

    class Stranger(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            keys.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_a):
            pass

    stranger = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Stranger)
    threading.Thread(target=stranger.serve_forever, daemon=True).start()
    taken = stranger.server_address[1]
    real, calls = local_llm._find_free_port, []

    def ports() -> int:
        calls.append(taken if not calls else real())
        return calls[-1]

    monkeypatch.setattr(local_llm, "_find_free_port", ports)
    try:
        acquired = LocalTitleLLM._acquire_server(model)
        LocalTitleLLM._release_server()
    finally:
        stranger.shutdown()
        stranger.server_close()
    assert acquired is not None and acquired[0].endswith(f":{calls[1]}")
    assert set(keys) <= {None}
