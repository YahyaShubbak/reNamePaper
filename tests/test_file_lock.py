"""Tests für Windows File-Lock-Erkennung und sicheres Umbenennen."""

import ctypes
from pathlib import Path
import sys

import pytest

from renamepaper.file_lock import (
    format_lock_message,
    get_locking_processes,
    suggest_unique_target,
    try_rename_pdf,
    win_io_path,
)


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
    from ctypes import wintypes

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


def test_file_lock_english_messages_and_win_long_path_helper(tmp_path: Path, monkeypatch):
    res_missing = try_rename_pdf(tmp_path / "nope.pdf", tmp_path / "target.pdf", lang="en")
    assert res_missing.outcome == "missing"
    assert "not found" in res_missing.message.lower()

    src = tmp_path / "a.pdf"
    dst = tmp_path / "b.pdf"
    src.write_bytes(b"%PDF-1.4")
    dst.write_bytes(b"%PDF-1.4")
    res_col = try_rename_pdf(src, dst, lang="en")
    assert res_col.outcome == "collision"
    assert "already exists" in res_col.message.lower()

    msg_en = format_lock_message(["AcroRd32.exe"], lang="en")
    assert "still open" in msg_en.lower() and "AcroRd32.exe" in msg_en
    msg_de = format_lock_message(["AcroRd32.exe"], lang="de")
    assert "geöffnet" in msg_de.lower() and "AcroRd32.exe" in msg_de

    # Windows extended-path helper adds \\?\ prefix only for paths >= 255 chars on win32
    long_p = Path("C:/" + "/".join(["very_long_folder_name"] * 12) + "/paper.pdf")
    monkeypatch.setattr("renamepaper.file_lock.sys.platform", "win32")
    assert str(win_io_path(long_p)).startswith("\\\\?\\")
    short_p = tmp_path / "short.pdf"
    assert not str(win_io_path(short_p)).startswith("\\\\?\\")
