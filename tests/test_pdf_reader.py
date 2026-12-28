"""Eine PDF, die MuPDF aufhängt oder abstürzen lässt, darf weder die App noch die übrigen Dateien treffen."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pymupdf
import pytest

from renamepaper import file_lock, pdf_reader
from renamepaper.config import ConfigStore
from renamepaper.errors import PdfReadError
from renamepaper.gui.scheduler import AnalysisScheduler
from renamepaper.models import AppSettings

# Der echte Leseprozess, der bei bestimmten Dateinamen hängt oder hart abstürzt
TROUBLE = f"""
import os, sys, time
sys.path.insert(0, {str(Path(pdf_reader.__file__).parent)!r})
import pdf_reader_child as child
real = child._READERS["front"]
def front(path):
    if "haengt" in path:
        open(path + ".gestartet", "w").close()
        time.sleep(60)
    if "absturz" in path:
        os._exit(139)
    os.write(1, b"MuPDF error: Warnung mitten in der Antwort\\n")
    return real(path)
child._READERS["front"] = front
child.main()
"""


def test_the_reader_cannot_load_onnxruntime() -> None:
    """PyMuPDF bringt es mit, und es meldet seine Nutzung an Microsoft, sobald es geladen ist."""
    script = (
        f"import sys; sys.path.insert(0, {str(Path(pdf_reader.__file__).parent)!r})\n"
        "import pdf_reader_child\n"
        "import onnxruntime"
    )
    done = subprocess.run([sys.executable, "-P", "-c", script], capture_output=True, text=True, timeout=60)
    assert "ModuleNotFoundError: import of onnxruntime halted" in done.stderr


def _pdf(path: Path, text: str = "Hallo") -> Path:
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 50), text)
        doc.save(path)
    return path


@pytest.fixture
def trouble(tmp_path, monkeypatch):
    script = tmp_path / "leser.py"
    script.write_text(TROUBLE, encoding="utf-8")

    def reset() -> None:
        pdf_reader.abort()

    reset()
    monkeypatch.setattr(pdf_reader, "_CHILD_SCRIPT", script)
    yield tmp_path
    reset()


def test_hanging_pdf_is_reported_after_the_time_limit(trouble, monkeypatch):
    monkeypatch.setattr(pdf_reader, "READ_TIMEOUT_SEC", 5.0)
    assert pdf_reader.read_pdf(_pdf(trouble / "erste.pdf", "Erste"), "front")["texts"][0].strip() == "Erste"
    monkeypatch.setattr(pdf_reader, "READ_TIMEOUT_SEC", 0.5)
    begin = time.monotonic()
    with pytest.raises(PdfReadError, match="too long"):
        pdf_reader.read_pdf(_pdf(trouble / "haengt.pdf"), "front")
    assert time.monotonic() - begin < 3
    monkeypatch.setattr(pdf_reader, "READ_TIMEOUT_SEC", 20.0)
    assert pdf_reader.read_pdf(_pdf(trouble / "danach.pdf", "Danach"), "front")["texts"][0].strip() == "Danach"


def test_crash_in_the_pdf_library_does_not_hit_the_app(trouble):
    with pytest.raises(PdfReadError, match="crashed"):
        pdf_reader.read_pdf(_pdf(trouble / "absturz.pdf"), "front")
    assert pdf_reader.read_pdf(_pdf(trouble / "danach.pdf", "Danach"), "front")["page_count"] == 1


def test_batch_continues_after_a_broken_pdf(trouble):
    app = QApplication.instance() or QApplication([])
    sched = AnalysisScheduler(ConfigStore(config_dir=trouble / "cfg"))
    done: list[str] = []
    failed: list[tuple[str, str]] = []
    sched.item_finished.connect(lambda item_id, *_a: done.append(item_id))
    sched.item_failed.connect(lambda item_id, msg: failed.append((item_id, msg)))
    files = [("a", _pdf(trouble / "a.pdf")), ("x", _pdf(trouble / "absturz.pdf")), ("b", _pdf(trouble / "b.pdf"))]
    sched.enqueue_many(files, AppSettings(online_doi_lookup=False, local_llm_enabled=False, language="de"), {})
    end = time.monotonic() + 20
    while sched.is_busy and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    assert sorted(done) == ["a", "b"]
    assert [item_id for item_id, _ in failed] == ["x"] and "abgestürzt" in failed[0][1]
    sched.shutdown()


@pytest.mark.parametrize("action", ["cancel", "shutdown"])
def test_cancel_and_close_do_not_wait_for_a_hanging_pdf(trouble, action):
    app = QApplication.instance() or QApplication([])
    sched = AnalysisScheduler(ConfigStore(config_dir=trouble / "cfg"))
    settings = AppSettings(online_doi_lookup=False, local_llm_enabled=False)
    pdf = _pdf(trouble / "haengt.pdf")
    sched.enqueue_many([("h", pdf)], settings, {})
    end = time.monotonic() + 20
    while not Path(f"{pdf}.gestartet").exists():
        assert time.monotonic() < end
        app.processEvents()
        time.sleep(0.01)
    begin = time.monotonic()
    if action == "cancel":
        sched.cancel_all()
        done: list[str] = []
        sched.item_finished.connect(lambda item_id, *_a: done.append(item_id))
        sched.enqueue_many([("neu", _pdf(trouble / "neu.pdf"))], settings, {})
        while not done and time.monotonic() - begin < 15:
            app.processEvents()
            time.sleep(0.01)
        assert done == ["neu"]
    sched.shutdown()
    assert time.monotonic() - begin < 15


def test_reader_is_reused_and_not_reported_as_foreign_program(tmp_path):
    pdf = _pdf(tmp_path / "x.pdf")
    pdf_reader.read_pdf(pdf, "front")
    first = pdf_reader._reader.proc.pid
    results: list[int] = []
    threads = [
        threading.Thread(target=lambda: results.append(pdf_reader.read_pdf(pdf, "first_page")["page_count"]))
        for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert results == [1] * 4
    assert pdf_reader._reader.proc.pid == first
    assert first in file_lock.OWN_HELPER_PIDS
    output = f"p{first}\ncpython3\np1234\ncPreview\n"
    assert file_lock._parse_macos_lsof_output(output) == ["Preview"]
