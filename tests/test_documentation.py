"""Angaben in README und Oberfläche müssen zum Code passen."""

from __future__ import annotations

import math
from pathlib import Path
import re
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
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert "version" not in project and "version" in project["dynamic"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", renamepaper.__version__)
