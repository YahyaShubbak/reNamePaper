"""Tests für Windows File-Lock-Erkennung und sicheres Umbenennen."""

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys

import pytest

from renamepaper.file_lock import get_locking_processes, suggest_unique_target, try_rename_pdf


def test_rename_success_and_unchanged(tmp_path: Path):
    src = tmp_path / "old.pdf"
    src.write_bytes(b"%PDF-1.4\n")
    dst = tmp_path / "2015-Ahrend-J. Magn. Magn. Mater.-381-292-296-Title.pdf"

    res = try_rename_pdf(src, dst)
    assert res.outcome == "renamed"
    assert not src.exists()
    assert dst.exists()

    # Erneut auf selben Namen -> unchanged
    res2 = try_rename_pdf(dst, dst)
    assert res2.outcome == "unchanged"


def test_rename_prevents_collision_overwrite(tmp_path: Path):
    src = tmp_path / "a.pdf"
    dst = tmp_path / "b.pdf"
    src.write_bytes(b"source")
    dst.write_bytes(b"existing")

    res = try_rename_pdf(src, dst)
    assert res.outcome == "collision"
    assert src.read_bytes() == b"source"
    assert dst.read_bytes() == b"existing"

    unique = suggest_unique_target(dst)
    assert unique.name == "b (2).pdf"


def test_rename_case_only_change(tmp_path: Path):
    src = tmp_path / "paper.pdf"
    src.write_bytes(b"abc")
    dst = tmp_path / "Paper.pdf"

    res = try_rename_pdf(src, dst)
    assert res.outcome == "renamed"
    actual_names = [p.name for p in tmp_path.iterdir()]
    assert "Paper.pdf" in actual_names


def test_rename_missing_file(tmp_path: Path):
    res = try_rename_pdf(tmp_path / "missing.pdf", tmp_path / "target.pdf")
    assert res.outcome == "missing"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows exclusive lock test")
def test_windows_exclusive_lock_detected_and_unlocked_rename_succeeds(tmp_path: Path):
    src = tmp_path / "open_in_reader.pdf"
    src.write_bytes(b"%PDF-1.4 dummy content")
    dst = tmp_path / "2015-Ahrend-Locked-Test.pdf"

    # Datei mit exklusivem Windows-Handle (dwShareMode=0) öffnen -> simuliert Adobe/Reader-Lock
    GENERIC_READ = 0x80000000
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x80
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    handle = kernel32.CreateFileW(
        str(src),
        GENERIC_READ,
        0,  # Kein Sharing -> verhindert Umbenennen mit WinError 32
        None,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL,
        None,
    )
    assert handle != INVALID_HANDLE_VALUE

    try:
        res_locked = try_rename_pdf(src, dst)
        assert res_locked.outcome == "locked"
        assert "geöffnet" in res_locked.message.lower()
        assert src.exists()
        assert not dst.exists()

        # Restart Manager sollte ohne Absturz laufen (liefert i.d.R. Python/Prozessnamen)
        procs = get_locking_processes(src)
        assert isinstance(procs, list)
    finally:
        kernel32.CloseHandle(handle)

    # Nach Schließen des Handles klappt das Umbenennen sofort!
    res_ok = try_rename_pdf(src, dst)
    assert res_ok.outcome == "renamed"
    assert dst.exists()
    assert not src.exists()
