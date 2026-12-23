"""Tests für plattformübergreifende macOS-Unterstützung (Application Support, lsof-Locks, vm_stat, Metal, Finder, Bash 3.2)."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import re

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from renamepaper import config, file_lock, local_llm, resources
from renamepaper.gui.main_window import _may_contain_pdf, _scan_dropped_paths
from renamepaper.i18n import tr

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_macos_application_support_config_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    d = config.get_config_dir()
    assert d == tmp_path / "Library" / "Application Support" / "RenamePaper"
    assert d.is_dir()


def test_macos_lsof_parser_unescapes_and_filters_indexers():
    lsof_out = (
        "p9999\n"
        "cPython\n"
        "p1001\n"
        "cmdworker_shared\n"
        "p1002\n"
        "cQuickLookUIService\n"
        "p1003\n"
        "cFinder\n"
        "p2001\n"
        "cPreview\n"
        "p2002\n"
        "cAdobe\\x20Acrobat\n"
        "p2003\n"
        "cPreview\n"
    )
    procs = file_lock._parse_macos_lsof_output(lsof_out, own_pid=9999)
    assert procs == ["Preview", "Adobe Acrobat"]


def test_macos_try_rename_pdf_waits_while_open_and_supports_case_only_rename(tmp_path: Path, monkeypatch):
    src = tmp_path / "paper.pdf"
    dst = tmp_path / "2026-Herbig-Test.pdf"
    src.write_bytes(b"%PDF-1.4")

    monkeypatch.setattr(file_lock.sys, "platform", "darwin")
    monkeypatch.setattr(file_lock, "get_locking_processes", lambda _p: ["Preview"])

    res_locked = file_lock.try_rename_pdf(src, dst, lang="en")
    assert res_locked.outcome == "locked"
    assert res_locked.blocking_processes == ["Preview"]
    assert "Preview" in res_locked.message
    assert src.exists() and not dst.exists()

    # Sobald Preview geschlossen wurde -> Umbenennung klappt sofort
    monkeypatch.setattr(file_lock, "get_locking_processes", lambda _p: [])
    res_ok = file_lock.try_rename_pdf(src, dst, lang="en")
    assert res_ok.outcome == "renamed"
    assert dst.exists() and not src.exists()

    # Case-only-Umbenennung (macOS APFS ist standardmäßig case-insensitive; os.path.normcase ist dort eine No-Op!)
    monkeypatch.setattr(file_lock.os.path, "normcase", lambda p: p)
    case_dst = tmp_path / "2026-herbig-test.pdf"
    res_case = file_lock.try_rename_pdf(dst, case_dst, lang="en")
    assert res_case.outcome == "renamed"
    assert "2026-herbig-test.pdf" in [p.name for p in tmp_path.iterdir()]


def test_macos_vm_stat_parser_apple_silicon_and_intel():
    # Apple Silicon: 16384-Byte-Seiten, 16 GB RAM
    vm_arm64 = (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        "Pages free:                               100000.\n"
        "Pages active:                             300000.\n"
        "Pages inactive:                           250000.\n"
        "Pages speculative:                         20000.\n"
        "Pages wired down:                         200000.\n"
        "Pages purgeable:                           30000.\n"
    )
    avail_mb, total_mb = resources._parse_macos_vm_stat(vm_arm64, total_bytes=16 * 1024**3)
    assert round(total_mb) == 16384
    # (100k + 250k + 20k + 30k) * 16384 / 1024^2 = 6250 MB
    assert round(avail_mb) == 6250

    # Intel Mac: 4096-Byte-Seiten, 8 GB RAM
    vm_x64 = (
        "Mach Virtual Memory Statistics: (page size of 4096 bytes)\n"
        "Pages free:                               262144.\n"
        "Pages inactive:                           262144.\n"
        "Pages active:                             524288.\n"
    )
    avail2, total2 = resources._parse_macos_vm_stat(vm_x64, total_bytes=8 * 1024**3)
    assert round(total2) == 8192
    assert round(avail2) == 2048


def test_macos_llama_runtime_asset_patterns(monkeypatch):
    monkeypatch.setattr(local_llm.sys, "platform", "darwin")

    monkeypatch.setattr(local_llm.platform, "machine", lambda: "arm64")
    pats_arm, fb_arm = local_llm._platform_runtime_asset_patterns()
    assert "bin-macos-arm64.tar.gz" in pats_arm
    assert "macos-arm64" in fb_arm

    monkeypatch.setattr(local_llm.platform, "machine", lambda: "x86_64")
    pats_x64, fb_x64 = local_llm._platform_runtime_asset_patterns()
    assert "bin-macos-x64.tar.gz" in pats_x64
    assert "macos-x64" in fb_x64


def test_macos_folder_scan_skips_appledouble_and_macosx_and_finder_labels(tmp_path: Path):
    root = tmp_path / "papers"
    macosx = root / "__MACOSX"
    sub = root / "sub"
    macosx.mkdir(parents=True)
    sub.mkdir(parents=True)

    (root / "real.pdf").write_bytes(b"%PDF-1.4")
    (root / "._real.pdf").write_bytes(b"\x00\x05\x16\x07")  # macOS AppleDouble-Metadaten
    (macosx / "ghost.pdf").write_bytes(b"%PDF-1.4")
    (sub / "sub_real.pdf").write_bytes(b"%PDF-1.4")
    (sub / "._sub_real.pdf").write_bytes(b"\x00\x05\x16\x07")

    assert _may_contain_pdf([str(root / "._real.pdf")]) is False
    assert _may_contain_pdf([str(macosx)]) is False
    assert _may_contain_pdf([str(root)]) is True

    top, nested, sub_dirs = _scan_dropped_paths([str(root)])
    assert [p.name for p in top] == ["real.pdf"]
    assert [p.name for p in nested] == ["sub_real.pdf"]
    assert sub_dirs == 1

    assert tr("de", "ctx_reveal_mac") == "Im Finder anzeigen"
    assert tr("en", "ctx_reveal_mac") == "Show in Finder"


def test_macos_iconset_renderer_generates_all_retina_pngs(tmp_path: Path):
    helper_path = REPO_ROOT / "scripts" / "installer_helper.py"
    spec = importlib.util.spec_from_file_location("installer_helper", helper_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    iconset = tmp_path / "ReNamePaper.iconset"
    assert mod.cmd_render_macos_icon(str(iconset)) == 0
    pngs = sorted(p.name for p in iconset.glob("*.png"))
    assert len(pngs) == 10
    assert "icon_16x16.png" in pngs
    assert "icon_512x512@2x.png" in pngs
    assert all((iconset / name).stat().st_size > 100 for name in pngs)


def test_shell_scripts_are_bash_3_2_compatible_for_macos():
    for script_name in ("install.sh", "start.sh"):
        raw = (REPO_ROOT / script_name).read_bytes()
        assert b"\r\n" not in raw, f"{script_name} darf keine Windows-CRLF-Zeilenenden enthalten"
        text = raw.decode("utf-8")
        # macOS liefert /bin/bash 3.2 aus -> Bash 4+ Parameter-Expansion (${var,,} / ${var^^}) ist dort ein Syntaxfehler!
        assert not re.search(r"\$\{[A-Za-z_][A-Za-z0-9_]*,,\}", text), f"{script_name} enthält Bash-4+ ${{var,,}}"
        assert not re.search(r"\$\{[A-Za-z_][A-Za-z0-9_]*\^\^\}", text), f"{script_name} enthält Bash-4+ ${{var^^}}"
    install_txt = (REPO_ROOT / "install.sh").read_text(encoding="utf-8")
    assert "Darwin" in install_txt
    assert "ReNamePaper.app" in install_txt
    assert "Application Support/RenamePaper" in install_txt
