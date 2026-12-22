"""Tests für die konfliktfreie Update-Planung in scripts/installer_helper.py."""

import importlib.util
import json
from pathlib import Path
import subprocess


def _load_helper():
    path = Path(__file__).resolve().parent.parent / "scripts" / "installer_helper.py"
    spec = importlib.util.spec_from_file_location("installer_helper", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_plan_safe_updates_identifies_safe_and_held_back(monkeypatch):
    helper = _load_helper()

    monkeypatch.setattr(
        helper,
        "get_installed_packages",
        lambda: {
            "requests": ("requests", "2.31.0"),
            "numpy": ("numpy", "2.5.0"),
            "pyside6-essentials": ("PySide6-Essentials", "6.12.1"),
        },
    )
    monkeypatch.setattr(
        helper,
        "get_outdated_packages",
        lambda: {
            "requests": ("requests", "2.31.0", "2.34.2"),
            "numpy": ("numpy", "2.5.0", "3.0.0"),  # z. B. durch Dependency blockiert
        },
    )

    fake_report = {
        "install": [
            {"metadata": {"name": "requests", "version": "2.34.2"}},
            {"metadata": {"name": "PySide6-Essentials", "version": "6.12.1"}},
        ]
    }

    def fake_run_pip(_args):
        return subprocess.CompletedProcess(
            args=["pip"],
            returncode=0,
            stdout=json.dumps(fake_report),
            stderr="",
        )

    monkeypatch.setattr(helper, "_run_pip", fake_run_pip)

    safe, held_back, err = helper.plan_safe_updates()
    assert err == ""
    assert safe == [("requests", "2.31.0", "2.34.2")]
    assert held_back == [("numpy", "2.5.0", "3.0.0")]


def test_installer_helper_resolves_cli_model_keys():
    helper = _load_helper()
    assert helper._resolve_cli_model_key(None) == "gemma-4-e2b"
    assert helper._resolve_cli_model_key("1") == "gemma-4-e2b"
    assert helper._resolve_cli_model_key("gemma-4-e2b") == "gemma-4-e2b"
    assert helper._resolve_cli_model_key("2") == "qwen3.5-4b"
    assert helper._resolve_cli_model_key("4b") == "qwen3.5-4b"
    assert helper._resolve_cli_model_key("qwen3.5-4b") == "qwen3.5-4b"


def test_both_installers_offer_exactly_the_catalog_models():
    import re

    from renamepaper.local_llm import MODEL_CATALOG

    root = Path(__file__).resolve().parents[1]
    bat = (root / "install.bat").read_text(encoding="utf-8")
    sh = (root / "install.sh").read_text(encoding="utf-8")
    assert set(re.findall(r'MODEL_CHOICE=([^"]+)"', bat)) - {"none"} == set(MODEL_CATALOG)
    assert set(re.findall(r'download-model ([^ "]+)', sh)) == set(MODEL_CATALOG)
    for text in (bat, sh):
        assert "Qwen3.5-2B" not in text
        for spec in MODEL_CATALOG.values():
            assert spec.repo_url in text
