"""Stirbt die App, muss auch der KI-Server enden: sonst bleiben mehrere GB RAM belegt."""

from __future__ import annotations

import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

import pytest

from renamepaper import child_guard

SRC = str(Path(child_guard.__file__).resolve().parents[1])
# Steht für llama-server: belegt einen Port und reagiert nicht auf SIGTERM
CHILD = """
import signal, socket, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN) if {stubborn} else None
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen()
open(sys.argv[1], "w").write(str(s.getsockname()[1]) + "\\n")
time.sleep(60)
"""
# Steht für die App. Der startende Thread endet sofort, der Server muss trotzdem weiterlaufen
APP = """
import subprocess, sys, threading, time
from renamepaper import child_guard
def start():
    global proc
    proc = subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2]])
    child_guard.tie_to_app(proc)
t = threading.Thread(target=start); t.start(); t.join()
time.sleep(60)
"""


def _is_listening(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _wait_for_port(path: Path) -> int:
    end = time.monotonic() + 20
    while time.monotonic() < end:
        if path.exists() and path.read_text().endswith("\n"):
            return int(path.read_text())
        time.sleep(0.05)
    raise AssertionError("Kindprozess nicht gestartet")


@pytest.mark.parametrize("stubborn", [False, True])
@pytest.mark.parametrize("sig", ["SIGTERM", "SIGKILL"])
def test_child_ends_with_the_app(tmp_path, sig, stubborn):
    port_file = tmp_path / "port"
    app = subprocess.Popen(
        [sys.executable, "-c", APP, CHILD.format(stubborn=stubborn), str(port_file)],
        env={**os.environ, "PYTHONPATH": SRC},
    )
    try:
        port = _wait_for_port(port_file)
        time.sleep(0.5)
        assert _is_listening(port)
        # Unter Windows beenden beide Wege den Prozess sofort (TerminateProcess)
        app.kill() if sys.platform == "win32" else app.send_signal(getattr(signal, sig))
        app.wait(5)
        end = time.monotonic() + 5
        while _is_listening(port):
            assert time.monotonic() < end, "Kindprozess läuft nach dem Ende der App weiter"
            time.sleep(0.05)
    finally:
        app.kill()


def test_release_leaves_nothing_behind():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    child_guard.tie_to_app(proc)
    guard = child_guard._guards[id(proc)]
    assert proc.poll() is None
    proc.kill()
    proc.wait()
    child_guard.release(proc)
    child_guard.release(proc)  # zweimal schadet nicht
    assert id(proc) not in child_guard._guards
    if guard._watchdog is not None:
        assert guard._watchdog.poll() is not None
