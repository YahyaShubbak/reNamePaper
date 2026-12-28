"""Programmstart als eigener Prozess: Fenster mit Datei, zweiter Start übergibt an das offene Fenster."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pymupdf

import installer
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
# Bleibt der zweite Start hängen, zeigt faulthandler nach 30 s, wo
SECOND = """
import faulthandler, sys
faulthandler.dump_traceback_later(30)
from renamepaper.__main__ import main
raise SystemExit(main(["renamepaper", *sys.argv[1:]]))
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
    first = _pdf(tmp_path / "erste.pdf")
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
        names = ["erste.pdf"]
        # Mehrmals: Unter Windows blieb der zweite Start selten hängen
        for i in range(5):
            names.append(_pdf(tmp_path / f"zweite{i}.pdf").name)
            # Relativer Pfad: zählt ab dem Ordner, in dem der zweite Start erfolgt
            with open(tmp_path / "zweiter_start.txt", "w+", encoding="utf-8", errors="replace") as output:
                begin = time.monotonic()
                try:
                    code: int | str = subprocess.run(
                        [sys.executable, "-X", "faulthandler", "-c", SECOND, names[-1]],
                        cwd=tmp_path, env=_env(home), timeout=40, stdout=output, stderr=output,
                    ).returncode
                except subprocess.TimeoutExpired:
                    code = "hängt"
                output.seek(0)
                logs = [p.read_text(encoding="utf-8", errors="replace") for p in home.rglob("*.log")]
                assert code == 0, f"{i}: {code} nach {time.monotonic() - begin:.1f} s\n{output.read()}\n{logs}"
            entries = wait_for(names)
        assert all(status in ("READY", "WARNING") for _, status in entries)
        stop.touch()
        assert app.wait(20) == 0
        # Neue Dateien müssen in installer._own_data stehen, sonst blieben sie beim Deinstallieren liegen
        data = next(home.rglob("renamepaper.log")).parents[1]
        known = {path.relative_to(data).parts[0] for path in installer._own_data(data)}
        assert {path.name for path in data.iterdir() if path.is_file() or any(path.iterdir())} <= known
    finally:
        if app.poll() is None:
            app.kill()
