"""Sicherheits- und Datenintegritätstests für RenamePaper (Release-Hardening)."""

from __future__ import annotations

import concurrent.futures
import io
import os
from pathlib import Path
import tarfile
import zipfile

import pytest

from renamepaper.config import ConfigStore
from renamepaper.extractor import _parse_xmp_xml, fetch_crossref_metadata
from renamepaper.file_lock import try_rename_pdf
from renamepaper.formatter import sanitize_filename, sanitize_segment
from renamepaper.local_llm import (
    _LOCAL_SESSION,
    _has_gguf_magic,
    _safe_extract_tar,
    _safe_extract_zip,
    _validate_download_url,
    _verify_file_sha256,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_try_rename_pdf_blocks_directory_escape_and_non_pdf_target(tmp_path: Path):
    sub = tmp_path / "papers"
    sub.mkdir()
    src = sub / "sample.pdf"
    src.write_bytes(b"%PDF-1.4")

    # Versuch, Datei aus dem Ordner heraus zu verschieben -> blockiert
    res_escape = try_rename_pdf(src, tmp_path / "escaped.pdf")
    assert res_escape.outcome == "error"
    assert src.exists()
    assert not (tmp_path / "escaped.pdf").exists()

    # Versuch, PDF in ausfuehrbare Datei umzubenennen -> blockiert
    res_ext = try_rename_pdf(src, sub / "malware.exe")
    assert res_ext.outcome == "error"
    assert src.exists()
    assert not (sub / "malware.exe").exists()

    # Ordner als Quelle -> blockiert
    res_dir = try_rename_pdf(sub, tmp_path / "folder.pdf")
    assert res_dir.outcome == "error"


def test_formatter_blocks_bidi_spoofing_and_reserved_names_with_dots():
    # Unicode RLO U+202E Spoofing
    spoofed = "2020-Author-\u202efdp.exe"
    clean = sanitize_filename(spoofed)
    assert "\u202e" not in clean
    assert clean.endswith(".pdf")

    assert "\u202e" not in sanitize_segment("Title\u202eTest")

    # Windows-Geraetenamen auch vor erstem Punkt absichern
    assert sanitize_filename("CON.2020.pdf") == "CON.2020_paper.pdf"
    assert sanitize_filename("nul.test") == "nul.test_paper.pdf"
    traversed = sanitize_filename("../../etc/passwd")
    assert "/" not in traversed and "\\" not in traversed
    assert not traversed.startswith(".")
    assert traversed.endswith(".pdf")
    assert sanitize_filename("...") == ""


def test_safe_extract_zip_blocks_zip_slip(tmp_path: Path):
    zip_path = tmp_path / "evil.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("../../outside.dll", b"evil")

    dest = tmp_path / "runtime"
    dest.mkdir()
    with zipfile.ZipFile(zip_path, "r") as zf:
        with pytest.raises(RuntimeError, match="Zip Slip|Unsicherer Archivpfad"):
            _safe_extract_zip(zf, dest)
    assert not (tmp_path.parent / "outside.dll").exists()


def test_safe_extract_tar_blocks_traversal_and_escaping_symlinks(tmp_path: Path):
    tar_path = tmp_path / "evil.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        info = tarfile.TarInfo(name="../escaped.so")
        payload = b"evil"
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))

    dest = tmp_path / "runtime"
    dest.mkdir()
    with tarfile.open(tar_path, "r:gz") as tf:
        with pytest.raises(RuntimeError):
            _safe_extract_tar(tf, dest)

    tar_sym = tmp_path / "evil_sym.tar.gz"
    with tarfile.open(tar_sym, "w:gz") as tf:
        sym = tarfile.TarInfo(name="sub/link")
        sym.type = tarfile.SYMTYPE
        sym.linkname = "../../../etc/passwd"
        tf.addfile(sym)

    with tarfile.open(tar_sym, "r:gz") as tf:
        with pytest.raises(RuntimeError):
            _safe_extract_tar(tf, dest)


def test_download_url_allowlist_and_gguf_and_sha256_checks(tmp_path: Path):
    from renamepaper.local_llm import MODEL_CATALOG

    _validate_download_url("https://github.com/ggml-org/llama.cpp/releases/download/b13099/test.zip")
    for spec in MODEL_CATALOG.values():
        _validate_download_url(spec.download_url)
        _validate_download_url(spec.repo_url)

    with pytest.raises(ValueError):
        _validate_download_url("http://github.com/ggml-org/llama.cpp/file.zip")
    with pytest.raises(ValueError):
        _validate_download_url("https://evil.example.com/model.gguf")

    # GGUF Magic Check
    good_gguf = tmp_path / "good.gguf"
    good_gguf.write_bytes(b"GGUF\x03\x00\x00\x00payload")
    bad_html = tmp_path / "bad.gguf"
    bad_html.write_bytes(b"<html>404 Not Found</html>")
    assert _has_gguf_magic(good_gguf) is True
    assert _has_gguf_magic(bad_html) is False

    # SHA-256 Check
    import hashlib

    expected = hashlib.sha256(good_gguf.read_bytes()).hexdigest()
    _verify_file_sha256(good_gguf, expected)
    with pytest.raises(RuntimeError):
        _verify_file_sha256(good_gguf, "0" * 64)

    # Lokale LLM-Session ignoriert System-Proxies
    assert _LOCAL_SESSION.trust_env is False


def test_xmp_parser_guards_doctype_and_huge_payloads_and_doi_validation():
    xxe_payload = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "boom">]><x>&xxe;</x>'
    assert _parse_xmp_xml(xxe_payload) == {}
    assert _parse_xmp_xml("<x>" + ("a" * 600_000) + "</x>") == {}
    assert fetch_crossref_metadata("not-a-doi") is None
    assert fetch_crossref_metadata("10.1000/bad doi") is None


def test_config_store_concurrent_doi_cache_writes_are_thread_safe(tmp_path: Path):
    store = ConfigStore(config_dir=tmp_path / "cfg")

    def _write(i: int) -> None:
        store.save_doi_cache_entry(f"10.1000/test.{i}", {"year": "2024", "i": i})

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(_write, i) for i in range(40)]
        for f in futs:
            f.result()

    cache = store.load_doi_cache()
    assert len(cache) == 40
    # Keine uebrig gebliebenen .tmp-Dateien
    leftovers = list((tmp_path / "cfg").glob("*.tmp"))
    assert leftovers == []


def test_pending_renames_ignores_tampered_non_pdf_or_cross_dir_entries(tmp_path: Path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from renamepaper.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    store = ConfigStore(config_dir=tmp_path / "cfg")
    txt = tmp_path / "important.txt"
    txt.write_text("do not touch", encoding="utf-8")
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    other_dir = tmp_path / "other"
    other_dir.mkdir()

    store.save_pending_renames(
        [
            {"source": str(txt), "target": str(tmp_path / "hacked.pdf")},
            {"source": str(pdf), "target": str(other_dir / "moved.pdf")},
        ]
    )

    win = MainWindow(config_store=store)
    assert txt.exists()
    assert pdf.exists()
    assert not (other_dir / "moved.pdf").exists()
    assert len(win.items) == 0
    win.close()


def test_windows_batch_scripts_have_strict_crlf_line_endings():
    for name in ("install.bat", "start.bat"):
        raw = (REPO_ROOT / name).read_bytes()
        assert b"\r\n" in raw, f"{name} muss CRLF verwenden"
        assert b"\n" not in raw.replace(b"\r\n", b""), f"{name} enthaelt einzelne LF-Zeilenenden"
