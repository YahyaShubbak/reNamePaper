"""Tests für die konfliktfreie Update-Planung in scripts/installer_helper.py."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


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
    assert set(re.findall(r'MODEL_CHOICE=([^"]+)"', bat)) - {"none"} == set(MODEL_CATALOG) | {"both"}
    assert set(re.findall(r'download-model ([^ "]+)', sh)) == set(MODEL_CATALOG) | {"both"}
    for text in (bat, sh):
        assert "Qwen3.5-2B" not in text
        for spec in MODEL_CATALOG.values():
            assert spec.repo_url in text


def _record_downloads(helper, monkeypatch, codes: dict[str, int]) -> list[tuple[str, bool]]:
    calls: list[tuple[str, bool]] = []

    def fake_download(key: str, *, activate: bool = True) -> int:
        calls.append((key, activate))
        return codes.get(key, 0)

    monkeypatch.setattr(helper, "cmd_download_model", fake_download)
    return calls


def test_download_both_activates_only_the_default_model(monkeypatch):
    helper = _load_helper()
    calls = _record_downloads(helper, monkeypatch, {})
    assert helper.main(["installer_helper.py", "download-model", "both"]) == 0
    assert calls == [("gemma-4-e2b", True), ("qwen3.5-4b", False)]


def test_download_both_falls_back_to_second_model_and_stops_on_cancel(monkeypatch):
    helper = _load_helper()
    calls = _record_downloads(helper, monkeypatch, {"gemma-4-e2b": 1})
    assert helper.cmd_download_all_models() == 1
    assert calls == [("gemma-4-e2b", True), ("qwen3.5-4b", True)]

    calls = _record_downloads(helper, monkeypatch, {"gemma-4-e2b": helper.EXIT_CANCELLED})
    assert helper.cmd_download_all_models() == helper.EXIT_CANCELLED
    assert calls == [("gemma-4-e2b", True)]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows kennt kein Ausführrecht")
def test_shell_scripts_are_executable():
    root = Path(__file__).resolve().parents[1]
    for name in ("install.sh", "start.sh"):
        assert os.access(root / name, os.X_OK), f"{name} braucht das Ausführrecht (git update-index --chmod=+x)"


def test_download_without_activation_keeps_active_model(tmp_path, monkeypatch):
    from renamepaper import config, local_llm

    helper = _load_helper()
    real_store = config.ConfigStore
    monkeypatch.setattr(config, "ConfigStore", lambda: real_store(config_dir=tmp_path))
    monkeypatch.setattr(local_llm, "is_runtime_current", lambda: True)
    monkeypatch.setattr(local_llm, "download_model", lambda **_kw: None)

    assert helper.cmd_download_all_models() == 0
    assert real_store(config_dir=tmp_path).load_settings().local_llm_model == "gemma-4-e2b"
    assert helper.cmd_download_model("qwen3.5-4b") == 0
    assert real_store(config_dir=tmp_path).load_settings().local_llm_model == "qwen3.5-4b"


def test_update_check_reports_and_uses_exit_codes(monkeypatch, capsys):
    helper = _load_helper()
    plan = ([("requests", "2.31.0", "2.34.2")], [("numpy", "2.5.0", "3.0.0")], "")
    monkeypatch.setattr(helper, "plan_safe_updates", lambda: plan)
    assert helper.cmd_check_updates() == 10
    out = capsys.readouterr().out
    assert "requests: 2.31.0  ->  2.34.2" in out and "numpy: staying at 2.5.0" in out
    monkeypatch.setattr(helper, "plan_safe_updates", lambda: ([], [], ""))
    assert helper.cmd_check_updates() == 0
    monkeypatch.setattr(helper, "plan_safe_updates", lambda: ([], [], "kein Netz"))
    assert helper.cmd_check_updates() == 2


@pytest.mark.parametrize(("install", "check", "expected"), [(0, 0, 0), (1, 0, 1), (0, 1, 1)])
def test_failed_update_is_not_reported_as_success(monkeypatch, capsys, install, check, expected):
    helper = _load_helper()
    monkeypatch.setattr(helper.subprocess, "run", lambda cmd, **_k: subprocess.CompletedProcess(cmd, install))
    monkeypatch.setattr(helper, "_run_pip", lambda args: subprocess.CompletedProcess(args, check, "", ""))
    assert helper.cmd_apply_updates() == expected
    assert ("[OK]" in capsys.readouterr().out) == (expected == 0)


def test_model_status_without_and_with_model(monkeypatch, capsys, tmp_path):
    from renamepaper import config, local_llm

    helper = _load_helper()
    monkeypatch.setattr(config, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(local_llm, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(local_llm, "is_model_ready", lambda *_a: False)
    monkeypatch.setattr(local_llm, "is_runtime_ready", lambda: True)
    assert helper.cmd_model_status() == 1
    assert "not downloaded yet" in capsys.readouterr().out
    monkeypatch.setattr(local_llm, "is_model_ready", lambda _path, key: key == "qwen3.5-4b")
    assert helper.cmd_model_status() == 0
    assert "Qwen3.5-4B" in capsys.readouterr().out
    monkeypatch.setattr(local_llm, "is_runtime_ready", lambda: False)
    assert helper.cmd_model_status() == 1
