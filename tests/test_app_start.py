"""Programmstart als eigener Prozess: Fenster mit Datei, zweiter Start übergibt an das offene Fenster."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pymupdf

import renamepaper

SRC = str(Path(renamepaper.__file__).resolve().parents[1])
# Startet die App wie `python -m renamepaper` und schreibt laufend auf, welche Dateien im Fenster stehen
DRIVER = """
import json, sys, time
from pathlib import Path
from PySide6.QtCore import QTimer
from renamepaper import __main__ as entry
out, stop = Path(sys.argv[1]), Path(sys.argv[2])
real = entry.MainWindow
class Window(real):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.probe = QTimer(self); self.probe.timeout.connect(self.report); self.probe.start(50)
    def report(self):
        busy = self.scheduler.is_busy
        tmp = out.with_suffix(".neu")
        tmp.write_text(json.dumps({"busy": busy, "names": [[i.current_path.name, i.status.name] for i in self.items]}))
        tmp.replace(out)
        if stop.exists():
            self.close()
entry.MainWindow = Window
raise SystemExit(entry.main(["renamepaper", *sys.argv[3:]]))
"""


def _pdf(path: Path) -> Path:
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 50), "Hallo Welt")
        doc.save(path)
    return path


def _env(home: Path) -> dict[str, str]:
    env = {**os.environ, "PYTHONPATH": SRC, "QT_QPA_PLATFORM": "offscreen"}
    env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), XDG_DATA_HOME=str(home))
    return env


def test_start_with_file_and_second_start(tmp_path):
    home = tmp_path / "home"
    (home / "RenamePaper").mkdir(parents=True)
    (home / "renamepaper").mkdir(exist_ok=True)
    for name in ("RenamePaper", "renamepaper"):
        (home / name / "settings.json").write_text(
            json.dumps({"online_doi_lookup": False, "local_llm_enabled": False}), encoding="utf-8"
        )
    state, stop = tmp_path / "state.json", tmp_path / "stop"
    first, second = _pdf(tmp_path / "erste.pdf"), _pdf(tmp_path / "zweite.pdf")
    app = subprocess.Popen([sys.executable, "-c", DRIVER, str(state), str(stop), str(first)], env=_env(home))

    def wait_for(names: list[str]) -> list[list[str]]:
        end = time.monotonic() + 40
        while time.monotonic() < end:
            assert app.poll() is None, "App vorzeitig beendet"
            try:
                data = json.loads(state.read_text())
            except (OSError, ValueError):
                data = {"busy": True, "names": []}
            if not data["busy"] and [n for n, _ in data["names"]] == names:
                return data["names"]
            time.sleep(0.05)
        raise AssertionError(f"{names} nicht erschienen")

    try:
        wait_for(["erste.pdf"])
        # Relativer Pfad: zählt ab dem Ordner, in dem der zweite Start erfolgt
        done = subprocess.run(
            [sys.executable, "-m", "renamepaper", second.name], cwd=tmp_path, env=_env(home), timeout=40
        )
        assert done.returncode == 0
        entries = wait_for(["erste.pdf", "zweite.pdf"])
        assert all(status in ("READY", "WARNING") for _, status in entries)
        stop.touch()
        assert app.wait(20) == 0
    finally:
        if app.poll() is None:
            app.kill()
