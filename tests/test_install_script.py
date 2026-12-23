"""F-19 und F-20: install.sh mit nachgebautem Python, ohne Netz und außerhalb des Repos."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from test_installer import _load_helper

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Bash-Skript")

# Ersatz für das System-Python und das Python in .venv; $FAIL legt fest, welcher Schritt scheitert
FAKE_PYTHON = r"""#!/bin/bash
echo "$0 $*" >> "$CALLS"
case "$*" in
    --version) echo "Python $(cat "$(dirname "$0")/version")";;
    *probe-python) [[ "$0" == *system* ]] && echo "99999;3.14.9;$0" || exit 1;;
    *"import venv, ensurepip"*) [[ "$FAIL" == ensurepip ]] && exit 1;;
    "-m venv "*)
        [[ "$FAIL" == venv ]] && exit 1
        mkdir -p "$3/bin"; cp "$0" "$3/bin/python"; echo neu > "$3/bin/version";;
    *"install -r"*) [[ "$FAIL" == pip ]] && exit 1; [[ "$FAIL" == kill ]] && kill -9 $PPID; exit 0;;
    *"import PySide6"*) [[ "$FAIL" == selftest && "$(cat "$(dirname "$0")/version")" == neu ]] && exit 1; exit 0;;
esac
exit 0
"""


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "app"
    (folder / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "install.sh", folder)
    shutil.copy(ROOT / "scripts" / "installer_helper.py", folder / "scripts")
    for where, version in ((tmp_path / "system", "3.14.9"), (folder / ".venv" / "bin", "alt")):
        where.mkdir(parents=True)
        for name in ("python", "python3.14"):
            (where / name).write_text(FAKE_PYTHON)
            (where / name).chmod(0o755)
        (where / "version").write_text(version)
    return folder


def _run(repo: Path, answers: str, fail: str = "") -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": f"{repo.parent / 'system'}:/usr/bin:/bin",
        "HOME": str(repo.parent),
        "FAIL": fail,
        "CALLS": str(repo.parent / "calls"),
    }
    return subprocess.run(
        ["bash", str(repo / "install.sh")], input=answers, env=env, capture_output=True, text=True, timeout=30
    )


def _version(repo: Path) -> str:
    return (repo / ".venv" / "bin" / "version").read_text().strip()


def test_recreation_replaces_environment_and_asks_only_once(repo):
    res = _run(repo, "u\ny\nn\nn\n")
    assert res.returncode == 0, res.stdout + res.stderr
    assert _version(repo) == "neu"
    assert not (repo / ".venv.old").exists()
    assert "Start installation now?" not in res.stdout + res.stderr


@pytest.mark.parametrize("fail", ["venv", "pip", "selftest"])
def test_failed_recreation_restores_working_environment(repo, fail):
    res = _run(repo, "u\ny\n", fail)
    assert res.returncode != 0
    assert "previous installation was restored" in res.stdout
    assert _version(repo) == "alt" and not (repo / ".venv.old").exists()


def test_missing_ensurepip_keeps_environment_and_continues(repo):
    res = _run(repo, "u\ny\nn\nn\n", "ensurepip")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "Keeping the current .venv" in res.stdout and _version(repo) == "alt"


def test_killed_recreation_is_repaired_on_next_start(repo):
    _run(repo, "u\ny\n", "kill")
    assert (repo / ".venv.old").is_dir()
    res = _run(repo, "n\n")
    assert "Restored the previous installation" in res.stdout
    assert _version(repo) == "alt" and not (repo / ".venv.old").exists()


def test_is_newer_ignores_patch_versions():
    helper = _load_helper()
    major, minor, micro = sys.version_info[:3]
    assert helper.cmd_is_newer(f"{major}.{minor}.{micro + 1}") == 1
    assert helper.cmd_is_newer(f"{major}.{minor + 1}.0") == 0


def _git(cwd: Path, *args: str) -> None:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd, env=env, check=True, capture_output=True,
    )


def test_new_app_version_is_reported(tmp_path, monkeypatch, capsys):
    helper = _load_helper()
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "1")
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    monkeypatch.setattr(helper, "REPO_ROOT", clone.resolve())
    assert helper.cmd_check_app_version() == 0
    assert "up to date" in capsys.readouterr().out
    _git(origin, "commit", "-q", "--allow-empty", "-m", "2")
    assert helper.cmd_check_app_version() == 10
    assert "git pull" in capsys.readouterr().out
    shutil.rmtree(origin)
    assert helper.cmd_check_app_version() == 2
    monkeypatch.setattr(helper, "REPO_ROOT", tmp_path.resolve())
    assert helper.cmd_check_app_version() == 0
    assert "not a git checkout" in capsys.readouterr().out
