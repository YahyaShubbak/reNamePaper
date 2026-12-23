"""Umfassende Tests für Ressourcen-Monitor, zweistufigen adaptiven Scheduler, Unterordner-Scan & Idle-Unload."""

from __future__ import annotations

import os
from pathlib import Path
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from renamepaper.config import ConfigStore
from renamepaper.gui.main_window import MainWindow, _may_contain_pdf, _scan_dropped_paths
from renamepaper.gui.scheduler import AnalysisScheduler
from renamepaper.local_llm import MODEL_CATALOG, LocalTitleLLM, required_free_ram_mb
from renamepaper.models import AppSettings, PaperMetadata, RenameStatus
from renamepaper.resources import (
    ResourceMonitor,
    SystemResources,
    _parse_linux_meminfo,
    _parse_linux_stat_cpu,
    compute_scheduling_budget,
)


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _spin_until(predicate, timeout_sec: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def _make_sample_pdf(path: Path, title: str, year: str = "2022", author: str = "Ahrend") -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 60), f"Journal of Applied Physics 131, 153504 ({year})", fontsize=9)
    page.insert_text((50, 110), title, fontsize=15)
    page.insert_text((50, 145), f"F. {author}, M. Tester", fontsize=11)
    doc.set_metadata({"title": title, "author": f"F. {author}"})
    doc.save(str(path))
    doc.close()
    return path


class _FakeMonitor(ResourceMonitor):
    def __init__(self, res: SystemResources) -> None:
        super().__init__()
        self.res = res

    def sample(self) -> SystemResources:
        return self.res


def test_compute_scheduling_budget_all_modes():
    # 1. Entspanntes, starkes System -> volle Fahrt
    fast_res = SystemResources(cpu_percent=18.0, ram_available_mb=8200.0, ram_total_mb=32000.0, cpu_count=12)
    b_fast = compute_scheduling_budget(fast_res, llm_loaded=False)
    assert b_fast.mode == "fast"
    assert b_fast.fast_workers == 4
    assert b_fast.ai_cooldown_ms == 0
    assert b_fast.allow_ai is True

    # 2. Mittlere Last -> ausgewogen
    med_res = SystemResources(cpu_percent=52.0, ram_available_mb=3000.0, ram_total_mb=16000.0, cpu_count=8)
    b_med = compute_scheduling_budget(med_res, llm_loaded=False)
    assert b_med.mode == "balanced"
    assert b_med.fast_workers == 2
    assert b_med.ai_cooldown_ms > 0
    assert b_med.allow_ai is True

    # 3. Hohe CPU-Last (>= 70%) -> gedrosselt mit Atempause
    busy_res = SystemResources(cpu_percent=78.0, ram_available_mb=6000.0, ram_total_mb=16000.0, cpu_count=8)
    b_busy = compute_scheduling_budget(busy_res, llm_loaded=True)
    assert b_busy.mode == "throttled"
    assert b_busy.fast_workers == 1
    assert b_busy.ai_cooldown_ms >= 400
    assert b_busy.allow_ai is True

    # 4. Knapp 2 GB RAM vor LLM-Start -> KI wird blockiert (OOM-Schutz!)
    low_before = SystemResources(cpu_percent=20.0, ram_available_mb=1700.0, ram_total_mb=8192.0, cpu_count=8)
    b_low = compute_scheduling_budget(low_before, llm_loaded=False)
    assert b_low.mode == "low_ram"
    assert b_low.allow_ai is False

    # Wenn Modell schon geladen ist, reichen 1,2 GB frei noch; erst < 850 MB schaltet auf low_ram
    b_still_ok = compute_scheduling_budget(
        SystemResources(cpu_percent=25.0, ram_available_mb=1200.0, ram_total_mb=8192.0, cpu_count=8),
        llm_loaded=True,
    )
    assert b_still_ok.allow_ai is True
    b_crit = compute_scheduling_budget(
        SystemResources(cpu_percent=25.0, ram_available_mb=650.0, ram_total_mb=8192.0, cpu_count=8),
        llm_loaded=True,
    )
    assert b_crit.mode == "low_ram"
    assert b_crit.allow_ai is False


def test_linux_proc_parsers():
    meminfo = (
        "MemTotal:       16384000 kB\n"
        "MemFree:         2048000 kB\n"
        "MemAvailable:    6144000 kB\n"
    )
    avail, total = _parse_linux_meminfo(meminfo)
    assert round(avail) == 6000
    assert round(total) == 16000

    # Fallback ohne MemAvailable
    meminfo_old = "MemTotal: 8192000 kB\nMemFree: 1024000 kB\nBuffers: 512000 kB\nCached: 512000 kB\n"
    avail2, total2 = _parse_linux_meminfo(meminfo_old)
    assert round(avail2) == 2000
    assert round(total2) == 8000

    stat_txt = "cpu  1000 50 500 8000 200 0 50 0 0 0\ncpu0 500 25 250 4000 100 0 25 0 0 0\n"
    ticks = _parse_linux_stat_cpu(stat_txt)
    assert ticks == (8200, 9800)


def test_local_llm_idle_unload_respects_in_flight_guard():
    class _DummyProc:
        def __init__(self) -> None:
            self.terminated = False

        def poll(self):
            return 0 if self.terminated else None

        def terminate(self) -> None:
            self.terminated = True

        def wait(self, timeout: float = 1.0) -> int:
            return 0

    proc = _DummyProc()
    with LocalTitleLLM._lock:
        LocalTitleLLM._proc = proc  # type: ignore[assignment]
        LocalTitleLLM._in_flight = 1
        LocalTitleLLM._last_used_monotonic = time.monotonic() - 120.0

    # Darf bei laufendem Request NICHT entladen!
    assert LocalTitleLLM.unload_if_idle(60.0) is False
    assert proc.terminated is False

    # Sobald kein Request mehr läuft -> sauber entladen (auch bei frisch gebooteter VM mit time.monotonic() < 120s)!
    with LocalTitleLLM._lock:
        LocalTitleLLM._in_flight = 0
        LocalTitleLLM._last_used_monotonic = -70.0
    assert LocalTitleLLM.unload_if_idle(60.0) is True
    assert proc.terminated is True
    assert LocalTitleLLM.is_loaded() is False


def test_recursive_folder_scanner_separates_top_and_subfolders_and_skips_hidden(tmp_path: Path):
    root = tmp_path / "library"
    sub1 = root / "DLVO"
    sub2 = root / "Books" / "Physics"
    hidden = root / ".git"
    venv = root / ".venv"
    for d in (sub1, sub2, hidden, venv):
        d.mkdir(parents=True)

    (root / "top1.pdf").write_bytes(b"%PDF-1.4")
    (sub1 / "s1.pdf").write_bytes(b"%PDF-1.4")
    (sub1 / "s2.pdf").write_bytes(b"%PDF-1.4")
    (sub2 / "book1.pdf").write_bytes(b"%PDF-1.4")
    (hidden / "ignore.pdf").write_bytes(b"%PDF-1.4")
    (venv / "ignore2.pdf").write_bytes(b"%PDF-1.4")

    assert _may_contain_pdf([str(root)]) is True
    assert _may_contain_pdf([str(hidden)]) is False
    top_pdfs, sub_pdfs, sub_dirs = _scan_dropped_paths([str(root)])
    assert [p.name for p in top_pdfs] == ["top1.pdf"]
    assert sorted(p.name for p in sub_pdfs) == ["book1.pdf", "s1.pdf", "s2.pdf"]
    assert sub_dirs == 2

    # Leerer Ordner: wird erst nach dem Ablegen durchsucht
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert _scan_dropped_paths([str(empty_dir)]) == ([], [], 0)


def test_scheduler_low_ram_falls_back_gracefully_without_starting_llm(tmp_path: Path, monkeypatch):
    _ensure_qapp()
    store = ConfigStore(config_dir=tmp_path / "cfg")

    llm_called = {"count": 0}
    monkeypatch.setattr("renamepaper.extractor.is_runtime_ready", lambda: True)
    monkeypatch.setattr("renamepaper.extractor.is_model_ready", lambda _p="": True)

    def _boom(*_args, **_kwargs):
        llm_called["count"] += 1
        raise AssertionError("LLM darf bei wenig RAM nicht gestartet werden!")

    monkeypatch.setattr(LocalTitleLLM, "summarize_title", classmethod(_boom))
    monkeypatch.setattr(LocalTitleLLM, "extract_metadata_from_text", classmethod(_boom))
    monkeypatch.setattr(LocalTitleLLM, "is_loaded", classmethod(lambda cls: False))

    low_ram_monitor = _FakeMonitor(
        SystemResources(cpu_percent=25.0, ram_available_mb=1400.0, ram_total_mb=8192.0, cpu_count=8)
    )
    sched = AnalysisScheduler(store, resource_monitor=low_ram_monitor, low_ram_wait_seconds=0.0)

    finished_events: list[tuple[str, PaperMetadata, str, bool]] = []
    sched.item_finished.connect(lambda iid, m, t, fb: finished_events.append((iid, m, t, fb)))

    long_title = (
        "Do carbon dioxide, volatile organic compounds and atmospheric pressure affect "
        "cognitive performance in indoor environments? Results of a large-scale study"
    )
    pdfs = [_make_sample_pdf(tmp_path / f"long_{i}.pdf", long_title) for i in range(6)]
    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=True, max_title_length=70)
    sched.enqueue_many([(f"id-{i}", p) for i, p in enumerate(pdfs)], settings, {})

    assert _spin_until(lambda: len(finished_events) == 6 and not sched.is_busy, timeout_sec=10.0)
    assert llm_called["count"] == 0
    assert all(fb is True for _, _, _, fb in finished_events)
    assert all(len(m.title) <= 70 for _, m, _, _ in finished_events)
    sched.shutdown()


def test_waiting_ai_jobs_continue_after_short_ram_shortage(tmp_path: Path, monkeypatch):
    _ensure_qapp()
    monkeypatch.setattr("renamepaper.extractor.is_runtime_ready", lambda: True)
    monkeypatch.setattr("renamepaper.extractor.is_model_ready", lambda _p="": True)
    monkeypatch.setattr(LocalTitleLLM, "summarize_title", classmethod(lambda cls, title, **_kw: "Compact AI title"))
    monkeypatch.setattr(LocalTitleLLM, "is_loaded", classmethod(lambda cls: False))
    monitor = _FakeMonitor(
        SystemResources(cpu_percent=25.0, ram_available_mb=1400.0, ram_total_mb=8192.0, cpu_count=8)
    )
    sched = AnalysisScheduler(ConfigStore(config_dir=tmp_path / "cfg"), resource_monitor=monitor)
    finished: list[tuple[str, bool]] = []
    sched.item_finished.connect(lambda _iid, m, _t, fallback: finished.append((m.title, fallback)))
    long_title = (
        "Do carbon dioxide, volatile organic compounds and atmospheric pressure affect "
        "cognitive performance in indoor environments? Results of a large-scale study"
    )
    pdfs = [_make_sample_pdf(tmp_path / f"long_{i}.pdf", long_title) for i in range(3)]
    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=True, max_title_length=70)
    sched.enqueue_many([(f"id-{i}", p) for i, p in enumerate(pdfs)], settings, {})

    assert _spin_until(lambda: sched.ai_pending_count == 3, timeout_sec=10.0)
    _spin_until(lambda: False, timeout_sec=1.2)  # mindestens ein weiterer Prüftakt
    assert finished == []
    monitor.res = SystemResources(cpu_percent=25.0, ram_available_mb=6000.0, ram_total_mb=8192.0, cpu_count=8)
    assert _spin_until(lambda: len(finished) == 3 and not sched.is_busy, timeout_sec=10.0)
    assert finished == [("Compact AI title", False)] * 3
    sched.shutdown()


def test_ram_requirement_follows_model_file(tmp_path: Path):
    for spec in MODEL_CATALOG.values():
        # Unter hartem Speicherlimit gemessen: Gemma braucht 2,4 GB, Qwen 3,4 GB, dazu 400 MB Reserve
        measured = {"gemma-4-e2b": 2400.0, "qwen3.5-4b": 3400.0}[spec.key]
        assert required_free_ram_mb("", spec.key) >= measured + 400.0

    big = tmp_path / "Qwen3.5-4B-custom.gguf"
    with big.open("wb") as fh:
        fh.truncate(6 * 1024**3)  # belegt als Lochdatei keinen Platz
    needed = required_free_ram_mb(str(big), "gemma-4-e2b")
    assert needed > 6 * 1024
    budget = compute_scheduling_budget(
        SystemResources(cpu_percent=10.0, ram_available_mb=4096.0, ram_total_mb=16384.0, cpu_count=8),
        min_free_ram_before_llm_mb=needed,
    )
    assert budget.mode == "low_ram" and not budget.allow_ai


def test_scheduler_two_stage_fast_and_ai_lanes_with_pause_and_cancel(tmp_path: Path, monkeypatch):
    _ensure_qapp()
    store = ConfigStore(config_dir=tmp_path / "cfg")

    monkeypatch.setattr("renamepaper.extractor.is_runtime_ready", lambda: True)
    monkeypatch.setattr("renamepaper.extractor.is_model_ready", lambda _p="": True)

    def _fake_summarize(cls, title: str, **_kwargs):
        time.sleep(0.05)
        return "Compact AI summary title"

    monkeypatch.setattr(LocalTitleLLM, "summarize_title", classmethod(_fake_summarize))

    fast_monitor = _FakeMonitor(
        SystemResources(cpu_percent=15.0, ram_available_mb=8192.0, ram_total_mb=32000.0, cpu_count=12)
    )
    sched = AnalysisScheduler(store, resource_monitor=fast_monitor)

    previews: list[str] = []
    finished: dict[str, PaperMetadata] = {}
    sched.item_fast_preview.connect(lambda iid, _m, _t: previews.append(iid))
    sched.item_finished.connect(lambda iid, m, _t, _fb: finished.__setitem__(iid, m))

    short_pdf = _make_sample_pdf(tmp_path / "short.pdf", "Short magnetic paper")
    long_pdf = _make_sample_pdf(
        tmp_path / "long.pdf",
        "Very long scientific investigation of colloidal interactions under alternating magnetic fields in microchannels",
    )

    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=True, local_llm_extract_metadata=False, max_title_length=60)
    sched.enqueue_many([("short", short_pdf), ("long", long_pdf)], settings, {})

    assert _spin_until(lambda: len(finished) == 2 and not sched.is_busy, timeout_sec=10.0)
    assert "long" in previews
    assert "short" not in previews
    assert finished["short"].title == "Short magnetic paper"
    assert finished["long"].title == "Compact AI summary title"

    # Pause & Cancel testen
    sched.pause()
    assert sched.is_paused is True
    extra_pdf = _make_sample_pdf(tmp_path / "paused.pdf", "Paused paper")
    sched.enqueue("paused-1", extra_pdf, settings, {})
    QCoreApplication.processEvents()
    assert "paused-1" not in finished
    unstarted, settled = sched.cancel_all()
    assert "paused-1" in unstarted
    assert settled == []
    assert not sched.is_busy
    sched.shutdown()


def test_main_window_stress_batch_40_pdfs_completes_cleanly(tmp_path: Path):
    _ensure_qapp()
    store = ConfigStore(config_dir=tmp_path / "cfg")
    store.save_settings(AppSettings(online_doi_lookup=False, local_llm_enabled=False))

    win = MainWindow(config_store=store)
    pdfs = [
        _make_sample_pdf(tmp_path / f"batch_{i:02d}.pdf", f"Magnetic study number {i}", year=str(2000 + (i % 25)))
        for i in range(40)
    ]

    win.add_pdf_files(pdfs)
    assert len(win.items) == 40
    assert win.table.rowCount() == 40

    assert _spin_until(
        lambda: not win.scheduler.is_busy and all(it.status != RenameStatus.ANALYZING for it in win.items),
        timeout_sec=15.0,
    )
    assert all(it.status == RenameStatus.READY for it in win.items)
    assert win.sched_bar.isHidden()
    assert win.accept_all_btn.isEnabled()
    win.close()


def test_shutdown_waits_for_running_workers_and_blocks_server_restart(tmp_path: Path, monkeypatch):
    """Regression: Fenster-/Scheduler-Abbau bei laufendem Worker führte zu einem Segfault in Qt/shiboken."""
    import threading
    import time

    from renamepaper.gui import workers
    from renamepaper.local_llm import LocalTitleLLM

    _ensure_qapp()
    started = threading.Event()
    log: list[object] = []

    def slow_stage(*_args, **_kwargs):
        started.set()
        time.sleep(0.4)
        # Während des Herunterfahrens darf kein Worker den KI-Server neu starten
        log.append(LocalTitleLLM._acquire_server(tmp_path / "model.gguf"))
        raise RuntimeError("fertig")

    monkeypatch.setattr(workers, "extract_fast_stage", slow_stage)
    monkeypatch.setattr(LocalTitleLLM, "_ensure_server_running", classmethod(lambda cls, _p: "http://neu-gestartet"))

    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    sched = AnalysisScheduler(ConfigStore(config_dir=tmp_path / "cfg"))
    sched.enqueue("a", pdf, AppSettings(), {})
    assert started.wait(5)
    sched.shutdown()

    assert log == [None]
    assert not LocalTitleLLM._closing.is_set()
