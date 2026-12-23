"""Angaben in README, Installern und Oberfläche müssen zum Code passen."""

from __future__ import annotations

import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib

import pytest

import renamepaper
from renamepaper.i18n import tr
from renamepaper.local_llm import MODEL_CATALOG

ROOT = Path(__file__).resolve().parents[1]
SIZE = {key: round(spec.download_size / 1e9, 1) for key, spec in MODEL_CATALOG.items()}
RAM = {key: float(math.ceil(spec.min_free_ram_mb / 1024)) for key, spec in MODEL_CATALOG.items()}


def _gigabytes(text: str) -> set[float]:
    numbers = re.findall(r"(\d+(?:[.,]\d+)?)(?=(?:\s*-\s*\d+(?:[.,]\d+)?)?\s*GB)", text)
    return {float(n.replace(",", ".")) for n in numbers}


def _allowed(line: str) -> set[float]:
    allowed = {round(sum(SIZE.values()), 1)}
    for key, spec in MODEL_CATALOG.items():
        if spec.short_name in line:
            allowed |= {SIZE[key], RAM[key]}
    return allowed


@pytest.mark.parametrize("name", ["install.sh", "install.bat"])
def test_installers_state_real_model_sizes(name):
    lines = [
        line for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
        if "GB" in line and any(spec.short_name in line for spec in MODEL_CATALOG.values())
    ]
    assert len(lines) >= 4
    for line in lines:
        assert _gigabytes(line) <= _allowed(line), line
    remove_hint = re.search(r"downloaded AI models \^?\(~(.*?)\^?\)", (ROOT / name).read_text(encoding="utf-8"))
    assert _gigabytes(remove_hint.group(1)) == {min(SIZE.values()), round(sum(SIZE.values()), 1)}


@pytest.mark.parametrize("lang", ["de", "en"])
def test_settings_state_real_model_sizes(lang):
    for key, text_key in (("gemma-4-e2b", "llm_model_gemma"), ("qwen3.5-4b", "llm_model_4b")):
        assert _gigabytes(tr(lang, text_key)) == {SIZE[key], RAM[key]}
        spec = MODEL_CATALOG[key]
        assert _gigabytes(spec.size_hint_de) == _gigabytes(spec.size_hint_en) == {SIZE[key]}
    assert _gigabytes(tr(lang, "set_llm_4b_ram_notice")) == set(RAM.values())


def test_readme_states_real_model_sizes():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for key, spec in MODEL_CATALOG.items():
        row = next(line for line in readme.splitlines() if line.startswith("|") and spec.repo_url in line)
        assert _gigabytes(row.split("|")[2]) == {SIZE[key]}
    ram_note = next(line for line in readme.splitlines() if line.startswith("**RAM today:**"))
    assert _gigabytes(ram_note) == set(RAM.values())


def test_version_has_a_single_source():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "version" not in project["project"] and "version" in project["project"]["dynamic"]
    assert project["tool"]["setuptools"]["dynamic"]["version"] == {"attr": "renamepaper.__version__"}
    assert re.fullmatch(r"\d+\.\d+\.\d+", renamepaper.__version__)


@pytest.mark.skipif(sys.platform != "win32", reason="Batchdatei")
def test_start_bat_keeps_relative_paths(tmp_path):
    """start.bat aus einem anderen Ordner: Das Programm muss relative Pfade dort finden."""
    app = tmp_path / "app"
    scripts = app / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    shutil.copy(ROOT / "start.bat", app)
    # Stellvertreter für pythonw.exe: cmd.exe scheitert an "-P", übernimmt aber den Arbeitsordner
    text = (app / "start.bat").read_text(encoding="utf-8")
    assert "%~dp0.venv\\Scripts\\pythonw.exe" in text
    text = re.sub(r'start "" "[^"]*" -P -m renamepaper %\*', "echo %CD%> \"%~dp0cwd.txt\" & echo %*> \"%~dp0args.txt\"", text)
    (app / "start.bat").write_text(text, encoding="utf-8")
    (scripts / "pythonw.exe").touch()
    elsewhere = tmp_path / "Meine Paper"
    elsewhere.mkdir()
    subprocess.run(["cmd", "/c", str(app / "start.bat"), "datei.pdf"], cwd=elsewhere, check=True, timeout=30)
    assert (app / "cwd.txt").read_text().strip().endswith("Meine Paper")
    assert (app / "args.txt").read_text().strip() == "datei.pdf"
