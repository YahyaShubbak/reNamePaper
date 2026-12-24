"""Störungen von außen: Im normalen Lauf, nach „Abbrechen“ und beim Schließen bleibt die App in fester Zeit bedienbar.

Jede Störung trifft mehrere Dateien zugleich, denn die Analyse läuft mit bis zu vier Workern.
"""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pymupdf
import pytest

from renamepaper import extractor, pdf_reader
from renamepaper.cancellation import cancellable
from renamepaper.config import ConfigStore
from renamepaper.errors import PdfReadError
from renamepaper.gui import main_window as mw
from renamepaper.gui import scheduler as sched_mod
from renamepaper.models import AppSettings, RenameStatus
from renamepaper.resources import SystemResources

# Höchstdauer je Aktion. Zeitlimits und Wartezeiten der Störungen sind deutlich länger.
MAX_SEC = 12.0
HANG = f"""
import sys, time
sys.path.insert(0, {str(Path(pdf_reader.__file__).parent)!r})
import pdf_reader_child as child
def slow(real):
    def read(path):
        if "haengt" in path:
            open(path + "." + str(time.time_ns()) + ".gelesen", "w").close()
            time.sleep(120)
        return real(path)
    return read
child._READERS = {{name: slow(real) for name, real in child._READERS.items()}}
child.main()
"""


def _pdf(path: Path, *lines: str) -> Path:
    with pymupdf.open() as doc:
        page = doc.new_page()
        for i, line in enumerate(lines or ("Hallo Welt",)):
            page.insert_text((50, 60 + 30 * i), line)
        doc.save(path)
    return path


class Env:
    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.app = QApplication.instance() or QApplication([])
        self.folder = folder
        self.monkeypatch = monkeypatch
        self.reads = lambda: len(list(folder.glob("*.gelesen")))
        self.requests: list[float] = []
        self.forced: list[bool] = []
        self.online = False

    def window(self) -> mw.MainWindow:
        store = ConfigStore(config_dir=self.folder / "cfg")
        store.save_settings(AppSettings(online_doi_lookup=self.online, local_llm_enabled=False, language="de"))
        win = mw.MainWindow(config_store=store)
        win.show()
        return win

    def wait(self, condition: Callable[[], object], seconds: float = MAX_SEC) -> bool:
        end = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > end:
                return False
            self.app.processEvents()
            time.sleep(0.01)
        return True


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    monkeypatch.setattr(mw, "_force_exit", lambda: e.forced.append(True))
    # Immer vier Worker, auch auf kleinen CI-Rechnern
    monkeypatch.setattr(
        sched_mod.ResourceMonitor, "sample", lambda _self: SystemResources(5.0, 48000.0, 64000.0, 16)
    )
    pdf_reader.abort()
    pdf_reader._timed_out.clear()
    yield e
    pdf_reader.abort()
    pdf_reader._timed_out.clear()


def _hanging_pdf(env: Env) -> Callable[[], bool]:
    script = env.folder / "leser.py"
    script.write_text(HANG, encoding="utf-8")
    env.monkeypatch.setattr(pdf_reader, "_CHILD_SCRIPT", script)
    return lambda: env.reads() > 0


def _dead_drive(env: Env) -> Callable[[], bool]:
    """Wie eine hängende PDF, nur lässt sich der Leseprozess nicht beenden."""
    started = _hanging_pdf(env)
    env.monkeypatch.setattr(pdf_reader._ReaderProcess, "_kill", lambda _self: None)
    return started


def _online_rejects(env: Env) -> Callable[[], bool]:
    class Rejection:
        status_code = 503
        headers = {"Retry-After": "25"}

        def iter_content(self, _size):
            return iter(())

    def get(_url, **_kwargs):
        env.requests.append(time.monotonic())
        return Rejection()

    env.monkeypatch.setattr(extractor.requests, "get", get)
    env.monkeypatch.setattr(extractor, "_CROSSREF_LIMITER", extractor._RateLimiter(0.01, slot_timeout=2.0))
    env.online = True
    return lambda: bool(env.requests)


@pytest.fixture(params=[_hanging_pdf, _dead_drive, _online_rejects])
def disturbed(request, env):
    """Fenster mit vier Dateien, deren Analyse gerade gestört wird."""
    procs: list = []
    original = pdf_reader._ReaderProcess.__init__

    def tracked(self) -> None:
        original(self)
        procs.append(self.proc)

    env.monkeypatch.setattr(pdf_reader._ReaderProcess, "__init__", tracked)
    env.started = request.param(env)
    win = env.window()
    win.add_pdf_files(
        [_pdf(env.folder / f"haengt{i}.pdf", "Ein Titel", f"https://doi.org/10.1000/abc{i}") for i in range(4)]
    )
    assert env.wait(env.started)
    yield env, win
    for proc in procs:
        proc.kill()
    win.close()


def test_cancel_frees_the_app_for_the_next_file(disturbed):
    env, win = disturbed
    begin = time.monotonic()
    win._on_cancel_analysis_clicked()
    good = _pdf(env.folder / "gut.pdf")
    win.settings.online_doi_lookup = False
    win.add_pdf_files([good])
    asked, read = len(env.requests), env.reads()
    assert env.wait(lambda: any(i.current_path == good and i.status != RenameStatus.ANALYZING for i in win.items))
    assert time.monotonic() - begin < MAX_SEC
    # Abgebrochene Dateien werden weder gelesen noch online abgefragt
    env.wait(lambda: False, 0.5)
    assert (len(env.requests), env.reads()) == (asked, read)


def test_closing_does_not_wait(disturbed):
    env, win = disturbed
    begin = time.monotonic()
    win.close()
    assert time.monotonic() - begin < MAX_SEC
    assert env.forced == []


@pytest.mark.parametrize("disturb", [_hanging_pdf, _dead_drive])
def test_other_files_are_still_analysed(env, disturb):
    disturb(env)
    win = env.window()
    good = [_pdf(env.folder / f"gut{i}.pdf") for i in range(3)]
    files = [good[0], _pdf(env.folder / "haengt.pdf"), *good[1:]]
    env.monkeypatch.setattr(pdf_reader, "READ_TIMEOUT_SEC", 3.0)
    win.add_pdf_files(files)
    assert env.wait(lambda: not win.scheduler.is_busy, 30)
    status = {i.current_path.name: i.status for i in win.items}
    assert status.pop("haengt.pdf") == RenameStatus.ERROR
    assert RenameStatus.ERROR not in status.values() and len(status) == 3
    win.close()


def test_rejecting_service_is_given_up_for_all_running_files_together(env):
    _online_rejects(env)
    limiter = extractor._CROSSREF_LIMITER
    env.monkeypatch.setattr(extractor, "_retry_after", lambda _resp, _attempt: 1.0)
    win = env.window()
    win.add_pdf_files(
        [_pdf(env.folder / f"p{i}.pdf", "Ein Titel", f"https://doi.org/10.1000/abc{i}") for i in range(12)]
    )
    begin = time.monotonic()
    assert env.wait(lambda: not win.scheduler.is_busy, 30)
    assert limiter.is_blocked
    # Höchstens drei Versuche für alle zusammen, dazwischen liegt je eine Pause von 1 s. Anfragen, die schon
    # unterwegs sind, wenn die Ablehnung eintrifft, gehören zum selben Versuch.
    rounds = 1 + sum(b - a > 0.5 for a, b in zip(env.requests, env.requests[1:]))
    assert rounds <= 3 and len(env.requests) <= 3 * 4
    assert time.monotonic() - begin < MAX_SEC
    assert all(i.metadata.online_failed for i in win.items)
    win.close()


def test_supplements_wait_only_once_for_a_hanging_neighbour(env):
    _hanging_pdf(env)
    env.monkeypatch.setattr(pdf_reader, "READ_TIMEOUT_SEC", 1.0)
    hanging = _pdf(env.folder / "haengt.pdf")
    for _ in range(3):
        with pytest.raises(PdfReadError):
            pdf_reader.read_pdf(hanging, "first_page")
    assert env.reads() == 1
    # Auf ausdrücklichen Wunsch wird die Datei selbst wieder gelesen
    with pytest.raises(PdfReadError):
        pdf_reader.read_pdf(hanging, "front")
    assert env.reads() == 2


def test_cancel_while_the_reader_is_starting(env):
    """Zu diesem Zeitpunkt gibt es noch keinen Prozess, den der Abbruch beenden könnte."""
    _hanging_pdf(env)
    signal = threading.Event()
    original = pdf_reader._ReaderProcess.__init__

    def cancelled_meanwhile(self) -> None:
        signal.set()
        pdf_reader.abort(signal)
        original(self)

    env.monkeypatch.setattr(pdf_reader._ReaderProcess, "__init__", cancelled_meanwhile)
    begin = time.monotonic()
    with cancellable(signal), pytest.raises(PdfReadError, match="cancelled"):
        pdf_reader.read_pdf(_pdf(env.folder / "haengt.pdf"), "front")
    assert time.monotonic() - begin < MAX_SEC and env.reads() == 0


def test_slow_or_failing_reader_start_is_not_blamed_on_the_file(env):
    script = env.folder / "leser.py"
    script.write_text("import time; time.sleep(1.5)\n" + HANG, encoding="utf-8")
    env.monkeypatch.setattr(pdf_reader, "_CHILD_SCRIPT", script)
    env.monkeypatch.setattr(pdf_reader, "READ_TIMEOUT_SEC", 1.0)
    good = _pdf(env.folder / "gut.pdf")
    assert pdf_reader.read_pdf(good, "front")["page_count"] == 1
    pdf_reader.abort()
    script.write_text("raise SystemExit(3)\n", encoding="utf-8")
    with pytest.raises(PdfReadError, match="could not be started"):
        pdf_reader.read_pdf(good, "front")


def test_cancelling_a_batch_leaves_other_readers_alone(env):
    _hanging_pdf(env)
    batch, other = threading.Event(), threading.Event()
    result: list[str] = []

    def read() -> None:
        with cancellable(other):
            try:
                pdf_reader.read_pdf(_pdf(env.folder / "haengt.pdf"), "front")
            except PdfReadError as exc:
                result.append(str(exc))

    thread = threading.Thread(target=read)
    thread.start()
    assert env.wait(lambda: env.reads() == 1)
    batch.set()
    pdf_reader.abort(batch)
    thread.join(0.5)
    assert thread.is_alive() and not result
    other.set()
    pdf_reader.abort(other)
    thread.join(MAX_SEC)
    assert len(result) == 1


def test_app_ends_even_if_a_thread_never_returns(env):
    env.monkeypatch.setattr(mw, "_CLOSE_TIMEOUT_SEC", 0.5)
    release = threading.Event()
    env.monkeypatch.setattr("renamepaper.gui.workers.extract_fast_stage", lambda *_a, **_k: release.wait(60))
    win = env.window()
    win.add_pdf_files([_pdf(env.folder / "a.pdf")])
    env.wait(lambda: False, 0.2)
    begin = time.monotonic()
    win.close()
    assert env.forced == [True] and time.monotonic() - begin < 5
    release.set()
    win.scheduler.shutdown()


def test_slow_ai_check_does_not_block_the_window(env):
    release = threading.Event()
    env.monkeypatch.setattr(mw, "runtime_ready_if_known", lambda: None)
    env.monkeypatch.setattr(mw, "is_model_ready", lambda *_a: True)
    env.monkeypatch.setattr(mw, "is_runtime_ready", lambda: release.wait(20))
    begin = time.monotonic()
    store = ConfigStore(config_dir=env.folder / "cfg")
    store.save_settings(AppSettings(local_llm_enabled=True, language="de"))
    win = mw.MainWindow(config_store=store)
    assert time.monotonic() - begin < 10 and "geprüft" in win.llm_badge_btn.text()
    release.set()
    assert env.wait(lambda: "●" in win.llm_badge_btn.text())
    win.close()
