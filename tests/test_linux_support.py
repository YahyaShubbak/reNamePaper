"""Tests für plattformübergreifende Linux-Unterstützung (XDG, /proc-Locking, UTF-8-Limit, Shell-Skripte)."""

from pathlib import Path
import os
import re
import shutil
import subprocess
import sys

import pytest

from renamepaper import config, file_lock
from renamepaper.formatter import sanitize_filename


def test_linux_xdg_config_dir(tmp_path: Path, monkeypatch):
    xdg = tmp_path / "xdg_data"
    monkeypatch.setattr(config.sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg))

    d = config.get_config_dir()
    assert d == xdg / "renamepaper"
    assert d.is_dir()


def test_linux_default_local_share_config_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config.sys, "platform", "linux")
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    d = config.get_config_dir()
    assert d == tmp_path / ".local" / "share" / "renamepaper"
    assert d.is_dir()


def test_linux_proc_open_pdf_detection_and_indexer_filtering(tmp_path: Path, monkeypatch):
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4")

    # Simuliertes /proc mit zwei Prozessen: Evince (PDF-Reader) und tracker-miner-f (Indexer)
    fake_proc = tmp_path / "fake_proc"
    evince_fd = fake_proc / "4242" / "fd"
    evince_fd.mkdir(parents=True)
    (fake_proc / "4242" / "comm").write_text("evince\n", encoding="utf-8")
    (evince_fd / "7").write_text("stub", encoding="utf-8")

    indexer_fd = fake_proc / "5151" / "fd"
    indexer_fd.mkdir(parents=True)
    (fake_proc / "5151" / "comm").write_text("tracker-miner-f\n", encoding="utf-8")
    (indexer_fd / "3").write_text("stub", encoding="utf-8")

    def fake_readlink(p: str) -> str:
        return str(pdf.resolve())

    monkeypatch.setattr(os, "readlink", fake_readlink)

    procs = file_lock._get_linux_locking_processes(pdf, proc_root=fake_proc)
    assert procs == ["evince"]


def test_linux_try_rename_pdf_waits_while_open(tmp_path: Path, monkeypatch):
    src = tmp_path / "generic.pdf"
    dst = tmp_path / "2026-Herbig-Test.pdf"
    src.write_bytes(b"%PDF-1.4")

    if os.name == "nt":  # Die Systemfunktion gibt es dort nicht, geprüft wird der Ablauf
        monkeypatch.setattr(file_lock, "_rename_exclusive", lambda *_a: False)
    monkeypatch.setattr(file_lock.sys, "platform", "linux")
    monkeypatch.setattr(file_lock, "get_locking_processes", lambda _p: ["okular"])

    res_locked = file_lock.try_rename_pdf(src, dst)
    assert res_locked.outcome == "locked"
    assert res_locked.blocking_processes == ["okular"]
    assert "okular" in res_locked.message
    assert src.exists()
    assert not dst.exists()

    # Sobald Okular geschlossen wurde -> Umbenennung klappt sofort
    monkeypatch.setattr(file_lock, "get_locking_processes", lambda _p: [])
    res_ok = file_lock.try_rename_pdf(src, dst)
    assert res_ok.outcome == "renamed"
    assert dst.exists()
    assert not src.exists()


def test_utf8_byte_limit_for_linux_filesystems():
    # Viele Umlaute (je 2 UTF-8-Bytes) dürfen das Linux-255-Byte-Limit nicht sprengen
    heavy_umlaut_name = "2026-Müller-" + ("Übung über Öffentliche Ölförderung " * 6)
    safe = sanitize_filename(heavy_umlaut_name)
    assert safe.endswith(".pdf")
    assert len(safe.encode("utf-8")) <= 240


def test_linux_shell_scripts_have_lf_line_endings_and_shebang():
    repo_root = Path(__file__).resolve().parent.parent
    for script_name in ("install.sh", "start.sh"):
        raw = (repo_root / script_name).read_bytes()
        assert b"\r\n" not in raw, f"{script_name} darf keine Windows-CRLF-Zeilenenden enthalten"
        assert raw.startswith(b"#!/usr/bin/env bash\n")


def _run_desktop_functions(home: Path, answer: str, *, with_xdg_tool: bool) -> subprocess.CompletedProcess[str]:
    """Führt die Verknüpfungs-Funktionen aus install.sh in einem eigenen HOME aus."""
    script = (Path(__file__).resolve().parent.parent / "install.sh").read_text(encoding="utf-8")
    parts = [
        re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", script, re.M | re.S).group(0)
        for name in ("to_lower", "ask_yes_no", "find_desktop_dir", "offer_desktop_shortcut")
    ]
    code = "\n".join(
        [
            "set -euo pipefail",
            "CLI_MODE=''",
            *parts,
            "" if with_xdg_tool else "xdg-user-dir() { return 1; }; command() { return 1; }",
            'DESKTOP_APP_FILE="$HOME/app.desktop"',
            'DESKTOP_DIR="$(find_desktop_dir)"',
            'DESKTOP_SHORTCUT_FILE="$DESKTOP_DIR/renamepaper.desktop"',
            "offer_desktop_shortcut",
        ]
    )
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    return subprocess.run(["bash", "-c", code], input=answer, env=env, capture_output=True, text=True, timeout=20)


@pytest.mark.skipif(sys.platform == "win32", reason="Bash-Installer")
@pytest.mark.parametrize("with_xdg_tool", [True, False])
@pytest.mark.parametrize("folder", ["Schreibtisch", "Mein Büro", "Desktop"])
def test_installer_creates_shortcut_in_localized_desktop_folder(tmp_path: Path, folder: str, with_xdg_tool: bool):
    if with_xdg_tool and not shutil.which("xdg-user-dir"):
        pytest.skip("xdg-user-dir nicht installiert")
    (tmp_path / folder).mkdir()
    (tmp_path / "app.desktop").write_text("[Desktop Entry]\n", encoding="utf-8")
    (tmp_path / ".config").mkdir()
    (tmp_path / ".config" / "user-dirs.dirs").write_text(f'XDG_DESKTOP_DIR="$HOME/{folder}"\n', encoding="utf-8")

    res = _run_desktop_functions(tmp_path, "\n", with_xdg_tool=with_xdg_tool)
    assert res.returncode == 0, res.stderr
    shortcut = tmp_path / folder / "renamepaper.desktop"
    assert os.access(shortcut, os.X_OK)


@pytest.mark.skipif(sys.platform == "win32", reason="Bash-Installer")
def test_installer_reports_missing_desktop_folder(tmp_path: Path):
    res = _run_desktop_functions(tmp_path, "\n", with_xdg_tool=False)
    assert res.returncode == 0, res.stderr
    assert "No desktop folder found" in res.stdout
    assert not list(tmp_path.rglob("renamepaper.desktop"))
